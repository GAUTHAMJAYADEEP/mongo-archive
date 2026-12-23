"""Optional AWS Lambda entry point; EventBridge input cannot enable writes."""

import json
import os
from datetime import datetime, timezone

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from .config import load_config
from .engine import ArchiveEngine


def handler(event, context):
    # A deployment setting, rather than event input, is required for writes.
    apply = os.environ.get("MONGO_ARCHIVE_APPLY", "false") == "true"
    config = load_config(os.environ.get("MONGO_ARCHIVE_CONFIG", "config.yaml"))
    reference = datetime.now(timezone.utc)
    try:
        return _execute(config, apply, reference)
    except (PyMongoError, ValueError, TypeError) as exc:
        raise RuntimeError(
            f"MongoArchive failed ({type(exc).__name__}). Check previous batches."
        ) from None


def _execute(config, apply, reference):
    with MongoClient(
        config.mongo_uri(), tz_aware=True, serverSelectionTimeoutMS=10000
    ) as client:
        engine = ArchiveEngine(client)
        results = []
        for policy in config.policies:
            result = engine.run(policy, apply=apply, now=reference).to_dict()
            print(json.dumps(result))
            results.append(result)
        return results
