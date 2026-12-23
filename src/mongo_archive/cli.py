"""CLI for bounded archive runs and explicit single-document restoration."""

import argparse
import json
import sys
from datetime import datetime, timezone

from bson import json_util
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from .config import ConfigError, load_config
from .engine import ArchiveEngine, ArchiveError


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="mongo-archive", description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    for command in ("run", "status", "restore"):
        cmd = sub.add_parser(command, allow_abbrev=False)
        cmd.add_argument("--config", required=True, help="YAML configuration file")
        cmd.add_argument(
            "--policy", required=(command == "restore"), help="Select one policy"
        )
        if command != "status":
            cmd.add_argument(
                "--apply",
                action="store_true",
                help="Enable transactions and writes; otherwise dry-run",
            )
        if command == "restore":
            cmd.add_argument(
                "--id", required=True, help="Document _id in MongoDB Extended JSON"
            )
    return cli


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        config = load_config(args.config)
        policies = config.select(args.policy)
        apply = getattr(args, "apply", False)
        with MongoClient(
            config.mongo_uri(), tz_aware=True, serverSelectionTimeoutMS=10000
        ) as client:
            engine = ArchiveEngine(client)
            if args.command == "restore":
                try:
                    document_id = json_util.loads(args.id)
                except (TypeError, ValueError):
                    raise ConfigError("Invalid Extended JSON _id") from None
                print(json.dumps(engine.restore(policies[0], document_id, apply=apply)))
            else:
                reference = datetime.now(timezone.utc)
                for policy in policies:
                    print(
                        json.dumps(
                            engine.run(policy, apply=apply, now=reference).to_dict()
                        ),
                        flush=True,
                    )
    except (ConfigError, ArchiveError) as exc:
        print(f"mongo-archive: {exc}", file=sys.stderr)
        return 1
    except (PyMongoError, ValueError, TypeError) as exc:
        # Driver exception text can contain connection details or document values.
        print(
            f"mongo-archive: {type(exc).__name__}; inspect database logs securely. Earlier batches may have committed.",
            file=sys.stderr,
        )
        return 1
    return 0
