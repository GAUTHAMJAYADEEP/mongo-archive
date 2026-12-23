"""Run only against a disposable replica set. Each test owns a fresh database."""

import json
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from bson import Binary, Decimal128, Int64, ObjectId
from pymongo import MongoClient
from pymongo.errors import BulkWriteError

from mongo_archive.cli import main
from mongo_archive.config import Policy
from mongo_archive.engine import ArchiveEngine, ArchiveError
from mongo_archive.lambda_handler import handler

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
OLD = datetime(2026, 9, 1, tzinfo=timezone.utc)
CUTOFF = datetime(2026, 10, 23, 12, tzinfo=timezone.utc)


@pytest.fixture
def case():
    uri = os.environ.get("MONGO_ARCHIVE_TEST_URI")
    if not uri:
        pytest.skip("Set MONGO_ARCHIVE_TEST_URI for disposable replica set tests")
    name = "archive_test_" + uuid4().hex
    with MongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=6000) as client:
        db = client[name]
        try:
            db.create_collection("records")
            db.create_collection("history")
            policy = Policy(
                "demo", name, "records", "history", "created_at", 2, 11, 2, 2
            )
            yield db, ArchiveEngine(client), policy
        finally:
            client.drop_database(name)


def test_boundaries_and_types(case):
    db, engine, policy = case
    dates = [
        OLD,
        CUTOFF,
        CUTOFF - timedelta(milliseconds=1),
        NOW,
        [OLD],
        None,
        "1999-01-01",
        0,
    ]
    db.records.insert_many(
        [{"_id": i, "created_at": date} for i, date in enumerate(dates)] + [{"_id": 99}]
    )
    preview = engine.run(policy, now=NOW)
    assert preview.eligible_before == 2 and preview.moved == 0
    assert db.history.count_documents({}) == 0
    result = engine.run(policy, apply=True, now=NOW)
    assert result.moved == 2 and result.eligible_after == 0
    assert set(db.history.distinct("_id")) == {0, 2}
    assert db.records.count_documents({}) == 7


def test_resume_and_bounds(case):
    db, engine, policy = case
    db.records.insert_many([{"_id": i, "created_at": OLD} for i in range(7)])
    first = engine.run(policy, apply=True, now=NOW)
    assert (first.batches, first.moved, first.eligible_after) == (2, 4, 3)
    assert set(db.history.distinct("_id")) == set(range(4))
    assert engine.run(policy, apply=True, now=NOW).moved == 3
    assert engine.run(policy, apply=True, now=NOW).moved == 0
    assert db.history.count_documents({}) == 7


def test_conflict_rolls_back_only_current_batch(case):
    db, engine, policy = case
    db.records.insert_many([{"_id": i, "created_at": OLD} for i in range(4)])
    db.history.insert_one({"_id": 3, "other": "preserve"})
    with pytest.raises(ArchiveError, match="conflict"):
        engine.run(policy, apply=True, now=NOW)
    assert set(db.records.distinct("_id")) == {2, 3}
    assert set(db.history.distinct("_id")) == {0, 1, 3}
    assert db.history.find_one({"_id": 3})["other"] == "preserve"


def test_restore_and_expiry(case):
    db, engine, policy = case
    key = ObjectId()
    doc = {
        "_id": key,
        "created_at": datetime(2023, 1, 1, tzinfo=timezone.utc),
        "nested": {
            "amount": Decimal128("1.00"),
            "int": Int64(10),
            "bytes": Binary(b"xyz", 128),
        },
    }
    db.records.insert_one(doc)
    result = engine.run(policy, apply=True, now=NOW)
    assert result.past_archive_retention == 1
    assert engine.restore(policy, key)["restored"] == 0
    assert db.history.find_one() == doc
    assert engine.restore(policy, key, apply=True)["restored"] == 1
    assert db.records.find_one() == doc
    assert engine.restore(policy, key, apply=True)["found"] is False


def test_restore_does_not_overwrite(case):
    db, engine, policy = case
    db.records.insert_one({"_id": "a", "version": 2})
    db.history.insert_one({"_id": "a", "version": 1})
    with pytest.raises(ArchiveError):
        engine.restore(policy, "a", apply=True)
    assert db.records.find_one()["version"] == 2
    assert db.history.find_one()["version"] == 1


def test_validation_failure_stops_move(case):
    db, engine, policy = case
    db.command("collMod", "history", validator={"approved": {"$eq": True}})
    db.records.insert_many(
        [{"_id": 1, "created_at": OLD, "approved": True}, {"_id": 2, "created_at": OLD}]
    )
    with pytest.raises(BulkWriteError):
        engine.run(policy, apply=True, now=NOW)
    assert db.records.count_documents({}) == 2
    assert db.history.count_documents({}) == 0


def test_ttl_guard(case):
    db, engine, policy = case
    db.history.create_index("created_at", expireAfterSeconds=1)
    db.records.insert_one({"created_at": OLD})
    with pytest.raises(ArchiveError, match="TTL"):
        engine.run(policy, apply=True, now=NOW)
    assert db.records.count_documents({}) == 1


def test_missing_collection(case):
    db, engine, policy = case
    db.history.drop()
    with pytest.raises(ArchiveError, match="already exist"):
        engine.run(policy, apply=True, now=NOW)
    assert "history" not in db.list_collection_names()


def test_cli_and_lambda(case, tmp_path, monkeypatch, capsys):
    db, _engine, policy = case
    path = tmp_path / "settings.yaml"
    path.write_text(json.dumps({"policies": [vars(policy)]}))
    monkeypatch.setenv("MONGODB_URI", os.environ["MONGO_ARCHIVE_TEST_URI"])
    monkeypatch.setenv("MONGO_ARCHIVE_CONFIG", str(path))
    monkeypatch.delenv("MONGO_ARCHIVE_APPLY", raising=False)
    db.records.insert_one(
        {"_id": "sample", "created_at": datetime(2001, 1, 1, tzinfo=timezone.utc)}
    )
    args = ["--config", str(path)]
    assert main(["status", *args]) == 0
    assert json.loads(capsys.readouterr().out)["eligible_before"] == 1
    assert handler({"apply": True}, None)[0]["moved"] == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "dry-run"
    assert main(["run", *args, "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["moved"] == 1
    assert (
        main(["restore", *args, "--policy", "demo", "--id", '"sample"', "--apply"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["restored"] == 1
    assert db.records.find_one()["_id"] == "sample"


def test_failure_after_delete_rolls_back_both_writes(case, monkeypatch):
    db, engine, policy = case
    db.records.insert_one({"_id": "original", "created_at": OLD})
    move = engine._move_documents

    def fail_after_delete(*args):
        assert move(*args) == 1
        raise ArchiveError("Injected failure before commit")

    monkeypatch.setattr(engine, "_move_documents", fail_after_delete)
    with pytest.raises(ArchiveError, match="Injected"):
        engine.run(policy, apply=True, now=NOW)
    assert db.records.find_one()["_id"] == "original"
    assert db.history.count_documents({}) == 0


def test_byte_budget(case):
    db, engine, policy = case
    db.records.insert_many(
        [
            {"_id": i, "created_at": OLD, "data": b"x" * (5 * 1024 * 1024)}
            for i in range(2)
        ]
    )
    result = engine.run(policy, apply=True, now=NOW)
    assert (result.batches, result.moved) == (2, 2)
