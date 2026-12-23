"""A self-contained tour against a disposable replica set, using synthetic data."""

import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pymongo import MongoClient

from mongo_archive.config import Policy
from mongo_archive.engine import ArchiveEngine


def main():
    uri = os.environ["MONGO_ARCHIVE_TEST_URI"]
    database = "archive_demo_" + uuid4().hex
    policy = Policy("demo", database, "active", "archive", "created_at", 2, 11)
    now = datetime(2026, 12, 23, tzinfo=timezone.utc)
    rows = [
        "## MongoArchive sample run",
        "",
        "The sample uses a fixed clock of 23 December 2026 UTC and a two-month active window.",
        "",
        "| Step | Active | Archived | Result |",
        "| --- | ---: | ---: | --- |",
    ]
    with MongoClient(uri, tz_aware=True, serverSelectionTimeoutMS=10000) as client:
        engine = ArchiveEngine(client)
        db = client[database]

        def record(step, result):
            active = db.active.count_documents({})
            archived = db.archive.count_documents({})
            rows.append(f"| {step} | {active} | {archived} | {result} |")
            return active, archived

        try:
            db.create_collection("archive")
            db.active.insert_many(
                [
                    {
                        "_id": "older",
                        "created_at": datetime(2025, 1, 1, tzinfo=timezone.utc),
                    },
                    {
                        "_id": "recent",
                        "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
                    },
                    {
                        "_id": "boundary",
                        "created_at": datetime(2026, 10, 23, tzinfo=timezone.utc),
                    },
                    {
                        "_id": "eligible",
                        "created_at": datetime(2026, 9, 1, tzinfo=timezone.utc),
                    },
                ]
            )
            preview = engine.run(policy, now=now)
            assert record("Preview", f"{preview.eligible_before} eligible") == (4, 0)
            run = engine.run(policy, now=now, apply=True)
            assert record(
                "Archive",
                f"{run.moved} moved, {run.past_archive_retention} over 13 months old",
            ) == (2, 2)
            repeat = engine.run(policy, now=now, apply=True)
            assert record("Run again", f"{repeat.moved} moved") == (2, 2)
            restore = engine.restore(policy, "eligible", apply=True)
            assert record("Restore", f"{restore['restored']} restored") == (3, 1)
            assert set(db.active.distinct("_id")) == {"recent", "boundary", "eligible"}
        finally:
            client.drop_database(database)
    summary = "\n".join(rows) + "\n"
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open(
            "a", encoding="utf-8"
        ) as output:
            output.write(summary)


if __name__ == "__main__":
    main()
