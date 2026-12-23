import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from bson import BSON
from bson.raw_bson import RawBSONDocument
from pymongo.errors import BulkWriteError

from mongo_archive.cli import main
from mongo_archive.config import ConfigError, load_config, parse_config
from mongo_archive.engine import ArchiveEngine, ArchiveError
from mongo_archive.lambda_handler import handler
from mongo_archive.retention import subtract_months

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/config.yaml"
POLICY = {
    "name": "events",
    "database": "app",
    "source": "events",
    "archive": "old_events",
    "date_field": "created_at",
    "retention_months": 2,
}
UTC = timezone.utc


def test_calendar():
    assert subtract_months(datetime(2024, 3, 31, 2, tzinfo=UTC), 1) == datetime(
        2024, 2, 29, 2, tzinfo=UTC
    )
    assert subtract_months(datetime(2025, 3, 31, tzinfo=UTC), 1) == datetime(
        2025, 2, 28, tzinfo=UTC
    )
    assert subtract_months(datetime(2026, 1, 1, tzinfo=UTC), 13) == datetime(
        2024, 12, 1, tzinfo=UTC
    )


def test_utc_conversion_and_precision():
    stamp = datetime(
        2026, 3, 1, 1, 0, 0, 789123, tzinfo=timezone(timedelta(hours=5, minutes=30))
    )
    assert subtract_months(stamp, 2) == datetime(
        2025, 12, 28, 19, 30, 0, 789000, tzinfo=UTC
    )


def test_reject_naive():
    with pytest.raises(ValueError):
        subtract_months(datetime(2026, 1, 25), 1)


@pytest.mark.parametrize(
    "bad",
    [
        {"source": "old_events"},
        {"date_field": "$where"},
        {"date_field": "nested.date"},
        {"database": "local"},
        {"batch_size": True},
        {"batch_size": 1001},
        {"max_batches": 0},
        {"archive_retention_months": -1},
        {"retention_months": 0},
        {"retention_months": 2.5},
        {"apply": True},
        {"date_field": "_id"},
        {"archive": "system.users"},
    ],
)
def test_policy_rejections(bad):
    with pytest.raises(ConfigError):
        parse_config({"policies": [POLICY | bad]})


def test_overlapping_policies():
    with pytest.raises(ConfigError):
        parse_config(
            {"policies": [POLICY, POLICY | {"name": "another", "archive": "different"}]}
        )


def test_example():
    config = load_config(EXAMPLE)
    assert config.select("records")[0].archive_retention_months == 11
    with pytest.raises(ConfigError):
        config.select("unknown")


def test_duplicate_yaml(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("policies: []\npolicies: []\n")
    with pytest.raises(ConfigError, match="unique"):
        load_config(path)


def test_no_secrets_in_error(monkeypatch, capsys):
    monkeypatch.setenv("MONGODB_URI", "unusable-secret")
    assert main(["run", "--config", str(EXAMPLE)]) == 1
    assert "unusable-secret" not in capsys.readouterr().err


@pytest.mark.parametrize("value", [True, {"$gt": 1}, [1], 0.25, None])
def test_ambiguous_id(value):
    with pytest.raises(ArchiveError):
        ArchiveEngine._check_id(value)


def raw(value):
    return RawBSONDocument(BSON.encode({"_id": 1, "value": value}))


@pytest.mark.parametrize("readback", [[], [raw(2)]])
def test_verification_before_delete(readback):
    source, dest = MagicMock(), MagicMock()
    dest.find.return_value = readback
    with pytest.raises(ArchiveError):
        ArchiveEngine._move_documents(source, dest, [raw(1)], MagicMock())
    source.delete_many.assert_not_called()


def test_short_delete_is_error():
    source, dest = MagicMock(), MagicMock()
    dest.find.return_value = [raw(1)]
    source.delete_many.return_value.deleted_count = 0
    with pytest.raises(ArchiveError, match="Delete count"):
        ArchiveEngine._move_documents(source, dest, [raw(1)], MagicMock())


def test_standalone_refused():
    client = MagicMock()
    client.admin.command.return_value = {"isWritablePrimary": True}
    with pytest.raises(ArchiveError, match="replica set"):
        ArchiveEngine(client)._require_replica_set()


def test_duplicate_is_sanitized():
    client = MagicMock()
    session = client.start_session.return_value.__enter__.return_value
    session.with_transaction.side_effect = BulkWriteError(
        {"writeErrors": [{"code": 11000, "errmsg": "private content"}]}
    )
    with pytest.raises(ArchiveError) as error:
        ArchiveEngine(client)._transaction(lambda _: None)
    assert "private content" not in str(error.value)


def test_lambda_ignores_apply_event():
    with (
        patch.dict(
            os.environ,
            {
                "MONGO_ARCHIVE_CONFIG": str(EXAMPLE),
                "MONGODB_URI": "mongodb://localhost",
            },
            clear=True,
        ),
        patch("mongo_archive.lambda_handler.MongoClient"),
        patch("mongo_archive.lambda_handler.ArchiveEngine") as engine,
    ):
        engine.return_value.run.return_value.to_dict.return_value = {"mode": "dry-run"}
        handler({"apply": True}, None)
        assert engine.return_value.run.call_args.kwargs["apply"] is False


def test_apply_requires_full_flag():
    with pytest.raises(SystemExit) as error:
        main(["run", "--config", str(EXAMPLE), "--a"])
    assert error.value.code == 2
