from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

from verified_rag.config import (
    DEFAULT_CONFIG,
    Settings,
    canonical_json,
    default_config_version,
)
from verified_rag.providers import provider_provenance


class MigrationError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def configure_connection(connection: sqlite3.Connection, busy_timeout_ms: int) -> None:
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")


class Database:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.path = settings.database_path

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path, timeout=self.settings.sqlite_busy_timeout_ms / 1000
        )
        configure_connection(connection, self.settings.sqlite_busy_timeout_ms)
        return connection

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.settings.ensure_storage_layout()
        with self.connection() as connection:
            apply_migrations(connection)
            ensure_default_config(connection, self.settings)


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def apply_migrations(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
          version INTEGER PRIMARY KEY,
          name TEXT NOT NULL UNIQUE,
          checksum TEXT NOT NULL,
          applied_at TEXT NOT NULL
        )
        """
    )
    connection.commit()

    migration_root = files("verified_rag").joinpath("migrations")
    migration_files = sorted(
        item for item in migration_root.iterdir() if item.name.endswith(".sql")
    )
    for migration_file in migration_files:
        prefix, _, remainder = migration_file.name.partition("_")
        if not prefix.isdigit() or not remainder:
            raise MigrationError(f"Invalid migration filename: {migration_file.name}")
        version = int(prefix)
        sql = migration_file.read_text(encoding="utf-8")
        checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        existing = connection.execute(
            "SELECT name, checksum FROM schema_migrations WHERE version = ?", (version,)
        ).fetchone()
        if existing:
            if (
                existing["name"] != migration_file.name
                or existing["checksum"] != checksum
            ):
                raise MigrationError(
                    f"Applied migration {version} differs from {migration_file.name}; "
                    "never edit an applied migration"
                )
            continue

        script = (
            "BEGIN IMMEDIATE;\n"
            + sql
            + "\nINSERT INTO schema_migrations(version, name, checksum, applied_at) VALUES ("
            + f"{version}, {_sql_literal(migration_file.name)}, {_sql_literal(checksum)}, "
            + f"{_sql_literal(utc_now())});\nCOMMIT;"
        )
        try:
            connection.executescript(script)
        except sqlite3.Error as exc:
            if connection.in_transaction:
                connection.rollback()
            raise MigrationError(
                f"Migration {migration_file.name} failed: {exc}"
            ) from exc


def ensure_default_config(connection: sqlite3.Connection, settings: Settings) -> str:
    config = dict(DEFAULT_CONFIG)
    config["extraction_model"] = dict(config["extraction_model"])
    config["extraction_model"]["endpoint"] = settings.llm_base_url
    config["extraction_model"]["model"] = settings.extraction_model
    config["extraction_model"]["verification_model"] = settings.verification_model
    config["extraction_model"]["answer_model"] = settings.answer_model
    config["extraction_model"]["providers"] = provider_provenance(settings)
    config["embedding"] = dict(config["embedding"])
    config["embedding"]["model"] = settings.embedding_model
    config["reviewer_model"] = dict(config["reviewer_model"])
    config["reviewer_model"]["policy"] = settings.reviewer_policy
    version = default_config_version(config)
    now = utc_now()
    with connection:
        connection.execute(
            """
            INSERT OR IGNORE INTO config_versions (
              config_version, parser_json, extraction_model_json,
              reviewer_model_json, prompt_versions_json, embedding_json,
              retrieval_json, chunking_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version,
                canonical_json(config["parser"]),
                canonical_json(config["extraction_model"]),
                canonical_json(config["reviewer_model"]),
                canonical_json(config["prompt_versions"]),
                canonical_json(config["embedding"]),
                canonical_json(config["retrieval"]),
                canonical_json(config["chunking"]),
                now,
            ),
        )
        connection.execute(
            """
            INSERT INTO configuration_state(singleton, active_config_version, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(singleton) DO UPDATE SET
              active_config_version = excluded.active_config_version,
              updated_at = excluded.updated_at
            """,
            (version, now),
        )
    return version


def database_path_from(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()
