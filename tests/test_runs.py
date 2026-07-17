from __future__ import annotations

import pytest

from verified_rag.db import Database, utc_now
from verified_rag.runs import InvalidRunTransition, RunRepository, RunStatus


def insert_maintenance_run(database: Database, run_id: str = "r-test") -> None:
    with database.connection() as connection, connection:
        config_version = connection.execute(
            "SELECT active_config_version FROM configuration_state"
        ).fetchone()[0]
        connection.execute(
            """
            INSERT INTO pipeline_runs (
              run_id, run_kind, status, current_step, config_version, updated_at
            ) VALUES (?, 'maintenance', 'queued', 'consistency_check', ?, ?)
            """,
            (run_id, config_version, utc_now()),
        )


def test_guarded_run_happy_path(database: Database) -> None:
    insert_maintenance_run(database)
    with database.connection() as connection:
        repository = RunRepository(connection)
        running = repository.transition("r-test", RunStatus.RUNNING)
        completed = repository.transition("r-test", RunStatus.COMPLETED)

    assert running.status is RunStatus.RUNNING
    assert completed.status is RunStatus.COMPLETED


def test_run_cannot_skip_staging_boundary(database: Database) -> None:
    insert_maintenance_run(database)
    with database.connection() as connection:
        repository = RunRepository(connection)
        with pytest.raises(InvalidRunTransition, match="cannot transition"):
            repository.transition("r-test", RunStatus.ACTIVE)
        assert repository.get("r-test").status is RunStatus.QUEUED


def test_non_ingestion_run_cannot_activate(database: Database) -> None:
    insert_maintenance_run(database)
    with database.connection() as connection, connection:
        connection.execute(
            "UPDATE pipeline_runs SET status = 'staged' WHERE run_id = 'r-test'"
        )
    with database.connection() as connection:
        repository = RunRepository(connection)
        with pytest.raises(InvalidRunTransition, match="cannot become active"):
            repository.transition("r-test", RunStatus.ACTIVE)
        assert repository.get("r-test").status is RunStatus.STAGED

