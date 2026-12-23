"""Validated configuration; secrets are read from an environment variable."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


class ConfigError(ValueError):
    """Configuration is missing, ambiguous or unsafe."""


@dataclass(frozen=True)
class Policy:
    name: str
    database: str
    source: str
    archive: str
    date_field: str
    retention_months: int
    archive_retention_months: int | None = None
    batch_size: int = 100
    max_batches: int = 10


@dataclass(frozen=True)
class Config:
    uri_env: str
    policies: tuple[Policy, ...]

    def mongo_uri(self) -> str:
        uri = os.environ.get(self.uri_env, "")
        if not uri.startswith(("mongodb://", "mongodb+srv://")):
            raise ConfigError(f"Set {self.uri_env} to a MongoDB connection URI")
        return uri

    def select(self, name: str | None) -> tuple[Policy, ...]:
        match = tuple(p for p in self.policies if name is None or p.name == name)
        if not match:
            raise ConfigError("Unknown policy name")
        return match


class UniqueKeyLoader(yaml.SafeLoader):
    """Reject duplicate YAML mapping keys rather than silently overwriting them."""


def _unique_mapping(loader: UniqueKeyLoader, node: yaml.MappingNode) -> dict:
    pairs = loader.construct_pairs(node, deep=True)
    result: dict = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ConfigError("YAML keys must be unique strings")
        result[key] = value
    return result


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping
)


def _mapping(obj: Any, allowed: set[str], required: set[str], label: str) -> dict:
    if not isinstance(obj, dict) or not all(isinstance(k, str) for k in obj):
        raise ConfigError(f"{label} must be a mapping")
    if obj.keys() - allowed or required - obj.keys():
        raise ConfigError(f"{label}: unexpected or missing keys")
    return obj


def _name(obj: Any, field: str) -> str:
    if not isinstance(obj, str) or not re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_-]{0,62}", obj
    ):
        raise ConfigError(
            f"{field} must be a simple name (letters, digits, underscore, hyphen)"
        )
    return obj


def _integer(obj: Any, field: str, maximum: int) -> int:
    if type(obj) is not int or not 1 <= obj <= maximum:
        raise ConfigError(f"{field} must be an integer from 1 to {maximum}")
    return obj


def parse_config(data: Any) -> Config:
    root = _mapping(data, {"uri_env", "policies"}, {"policies"}, "configuration")
    uri_env = root.get("uri_env", "MONGODB_URI")
    if not isinstance(uri_env, str) or not re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_]*", uri_env
    ):
        raise ConfigError("uri_env must name an environment variable")
    if not isinstance(root["policies"], list) or not root["policies"]:
        raise ConfigError("policies must be a nonempty list")
    required = {
        "name",
        "database",
        "source",
        "archive",
        "date_field",
        "retention_months",
    }
    allowed = required | {"archive_retention_months", "batch_size", "max_batches"}
    seen_names: set[str] = set()
    used_collections: set[tuple[str, str]] = set()
    policies = []
    for raw in root["policies"]:
        values = _mapping(raw, allowed, required, "policy")
        names = {
            key: _name(values[key], key) for key in required - {"retention_months"}
        }
        if names["name"] in seen_names:
            raise ConfigError("Duplicate policy name")
        seen_names.add(names["name"])
        if names["database"] in {"admin", "local", "config"}:
            raise ConfigError("System databases are not supported")
        for key in ("source", "archive"):
            namespace = (names["database"], names[key])
            if namespace in used_collections:
                raise ConfigError(
                    "Source and archive must be distinct and cannot overlap policies"
                )
            used_collections.add(namespace)
        if names["date_field"] == "_id":
            raise ConfigError("date_field must be a top-level BSON date field, not _id")
        archive_months = values.get("archive_retention_months")
        if archive_months is not None:
            archive_months = _integer(archive_months, "archive_retention_months", 1200)
        policies.append(
            Policy(
                **names,
                retention_months=_integer(
                    values["retention_months"], "retention_months", 1200
                ),
                archive_retention_months=archive_months,
                batch_size=_integer(values.get("batch_size", 100), "batch_size", 1000),
                max_batches=_integer(
                    values.get("max_batches", 10), "max_batches", 1000
                ),
            )
        )
    return Config(uri_env, tuple(policies))


def load_config(path: str | Path) -> Config:
    try:
        with Path(path).open(encoding="utf-8") as handle:
            data = yaml.load(handle, Loader=UniqueKeyLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        # Do not echo YAML content or embedded connection strings.
        raise ConfigError(
            f"Unable to read configuration ({type(exc).__name__})"
        ) from None
    return parse_config(data)
