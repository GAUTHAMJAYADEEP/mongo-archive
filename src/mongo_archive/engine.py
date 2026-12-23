"""Archive and restore using MongoDB transactions, never copy-then-delete."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from bson.raw_bson import RawBSONDocument
from pymongo import MongoClient, ReadPreference
from pymongo.errors import BulkWriteError, DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from .config import Policy
from .retention import eligible_filter, subtract_months


class ArchiveError(RuntimeError):
    """Safe failure without printing document contents or connection secrets."""


@dataclass(frozen=True)
class RunResult:
    policy: str
    mode: str
    cutoff: str
    eligible_before: int
    moved: int
    batches: int
    eligible_after: int | None
    past_archive_retention: int | None

    def to_dict(self) -> dict:
        return asdict(self)


class ArchiveEngine:
    def __init__(self, client: MongoClient):
        self.client = client

    def _collections(self, policy: Policy):
        db = self.client.get_database(
            policy.database, read_preference=ReadPreference.PRIMARY
        )
        # Require replica sets, not mongos or standalone for mutating operations.
        # Read-only commands may still work against standalone servers.
        names = (policy.source, policy.archive)
        # Detect views, time-series and capped collections; don't implicitly create.
        metadata = {
            c["name"]: c
            for c in db.list_collections(filter={"name": {"$in": list(names)}})
        }
        for name in names:
            entry = metadata.get(name)
            if entry is None:
                raise ArchiveError("Both collections must already exist")
            options = entry.get("options", {})
            if (
                entry.get("type") != "collection"
                or options.get("capped")
                or options.get("timeseries")
            ):
                raise ArchiveError(
                    "Only ordinary, non-capped collections are supported"
                )
        codec = db.codec_options.with_options(document_class=RawBSONDocument)
        return tuple(db.get_collection(name, codec_options=codec) for name in names)

    @staticmethod
    def _check_destination(destination):
        if any("expireAfterSeconds" in spec for spec in destination.list_indexes()):
            raise ArchiveError(
                "Destination has a TTL index. Review retention before moving data."
            )

    def _require_replica_set(self):
        hello = self.client.admin.command("hello")
        if not hello.get("setName") or hello.get("msg") == "isdbgrid":
            raise ArchiveError(
                "Apply requires a MongoDB replica set; no nontransactional fallback"
            )

    def _transaction(self, callback):
        try:
            with self.client.start_session() as session:
                # PyMongo may retry the callback. No external side effects or
                # counter mutation are allowed inside it.
                return session.with_transaction(
                    callback,
                    read_concern=ReadConcern("snapshot"),
                    write_concern=WriteConcern("majority"),
                    read_preference=ReadPreference.PRIMARY,
                    max_commit_time_ms=15000,
                )
        except BulkWriteError as exc:
            if any(
                error.get("code") == 11000
                for error in exc.details.get("writeErrors", [])
            ):
                raise ArchiveError(
                    "Destination unique-key conflict. Batch rolled back."
                ) from None
            raise
        except DuplicateKeyError:
            raise ArchiveError(
                "Destination unique-key conflict: batch rolled back; investigate before rerunning"
            ) from None

    @staticmethod
    def _check_id(value):
        if isinstance(value, bool) or not isinstance(value, (str, int, ObjectId)):
            raise ArchiveError("Supported IDs are strings, integers and ObjectIds")

    @staticmethod
    def _move_documents(
        source, destination, docs: list[RawBSONDocument], session
    ) -> int:
        if not docs:
            return 0
        expected = {}
        for doc in docs:
            key = doc["_id"]
            ArchiveEngine._check_id(key)
            expected[key] = doc.raw
        if len(expected) != len(docs):
            raise ArchiveError("Ambiguous document IDs. Batch rolled back.")
        query = {"_id": {"$in": list(expected)}}
        destination.insert_many(docs, ordered=True, session=session)
        # Check exact BSON, including numeric types and nested fields. Raw inserts
        # do not populate InsertManyResult.inserted_ids in PyMongo.
        for copied in destination.find(
            query, session=session, collation={"locale": "simple"}
        ):
            if expected.pop(copied["_id"], None) != copied.raw:
                raise ArchiveError("Archive verification failed. Batch rolled back.")
        if expected:
            raise ArchiveError("Missing document after insert. Batch rolled back.")
        deleted = source.delete_many(
            query, session=session, collation={"locale": "simple"}
        )
        if deleted.deleted_count != len(docs):
            raise ArchiveError("Delete count mismatch. Batch rolled back.")
        return len(docs)

    def run(
        self, policy: Policy, *, apply: bool = False, now: datetime | None = None
    ) -> RunResult:
        reference = now if now is not None else datetime.now(timezone.utc)
        cutoff = subtract_months(reference, policy.retention_months)
        criteria = eligible_filter(policy.date_field, cutoff)
        source, archive = self._collections(policy)
        if apply:
            self._require_replica_set()
            self._check_destination(archive)
        eligible_before = source.count_documents(criteria, maxTimeMS=30000)
        moved = 0
        batches = 0
        if apply:
            for _ in range(policy.max_batches):

                def batch(session):
                    docs = []
                    byte_count = 0
                    with (
                        source.find(criteria, session=session)
                        .sort([(policy.date_field, 1), ("_id", 1)])
                        .limit(policy.batch_size)
                        .max_time_ms(30000)
                    ) as cursor:
                        for doc in cursor:
                            byte_count += len(doc.raw)
                            if docs and byte_count > 8 * 1024 * 1024:
                                break
                            docs.append(doc)
                    return self._move_documents(source, archive, docs, session)

                committed = self._transaction(batch)
                if not committed:
                    break
                moved += committed
                batches += 1
        eligible_after = (
            source.count_documents(criteria, maxTimeMS=30000) if apply else None
        )
        past_archive_retention = None
        if policy.archive_retention_months is not None:
            expiry = subtract_months(
                reference, policy.retention_months + policy.archive_retention_months
            )
            past_archive_retention = archive.count_documents(
                eligible_filter(policy.date_field, expiry), maxTimeMS=30000
            )
        return RunResult(
            policy.name,
            "apply" if apply else "dry-run",
            cutoff.isoformat(),
            eligible_before,
            moved,
            batches,
            eligible_after,
            past_archive_retention,
        )

    def restore(self, policy: Policy, document_id: Any, *, apply: bool = False) -> dict:
        source, archive = self._collections(policy)
        self._check_id(document_id)
        query = {"_id": {"$eq": document_id}}
        if not apply:
            exists = (
                archive.find_one(query, {"_id": 1}, collation={"locale": "simple"})
                is not None
            )
            return {
                "policy": policy.name,
                "mode": "dry-run",
                "found": exists,
                "restored": 0,
            }
        self._require_replica_set()

        self._check_destination(source)

        def restore_one(session):
            doc = archive.find_one(
                query, session=session, collation={"locale": "simple"}
            )
            return self._move_documents(
                archive, source, [doc] if doc is not None else [], session
            )

        restored = self._transaction(restore_one)
        return {
            "policy": policy.name,
            "mode": "apply",
            "found": bool(restored),
            "restored": restored,
        }
