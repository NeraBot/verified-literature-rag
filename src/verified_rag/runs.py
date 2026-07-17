from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import StrEnum

from verified_rag.db import utc_now


class RunKind(StrEnum):
    INGESTION = "ingestion"
    RE_EXTRACTION = "re_extraction"
    QUERY = "query"
    EVALUATION = "evaluation"
    MAINTENANCE = "maintenance"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    PAUSED = "paused"
    RECOVERY_REQUIRED = "recovery_required"
    STAGED = "staged"
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


ALLOWED_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.QUEUED: frozenset({RunStatus.RUNNING, RunStatus.PAUSED, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.RETRYING,
            RunStatus.PAUSED,
            RunStatus.RECOVERY_REQUIRED,
            RunStatus.STAGED,
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.RETRYING: frozenset(
        {RunStatus.RUNNING, RunStatus.PAUSED, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.PAUSED: frozenset({RunStatus.QUEUED, RunStatus.CANCELLED}),
    RunStatus.RECOVERY_REQUIRED: frozenset(
        {RunStatus.QUEUED, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.STAGED: frozenset({RunStatus.ACTIVE, RunStatus.FAILED, RunStatus.CANCELLED}),
    RunStatus.ACTIVE: frozenset(),
    RunStatus.COMPLETED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


class InvalidRunTransition(ValueError):
    pass


@dataclass(frozen=True)
class RunSnapshot:
    run_id: str
    run_kind: RunKind
    status: RunStatus
    current_step: str | None
    retry_count: int


class RunRepository:
    """Durable state transitions shared by the worker and application services."""

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def get(self, run_id: str) -> RunSnapshot:
        row = self.connection.execute(
            """
            SELECT run_id, run_kind, status, current_step, retry_count
            FROM pipeline_runs WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown run: {run_id}")
        return RunSnapshot(
            run_id=row["run_id"],
            run_kind=RunKind(row["run_kind"]),
            status=RunStatus(row["status"]),
            current_step=row["current_step"],
            retry_count=row["retry_count"],
        )

    def transition(
        self,
        run_id: str,
        target: RunStatus,
        *,
        current_step: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> RunSnapshot:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            current = self.get(run_id)
            if target not in ALLOWED_TRANSITIONS[current.status]:
                raise InvalidRunTransition(
                    f"Run {run_id} cannot transition {current.status.value} → {target.value}"
                )
            self._validate_terminal(current.run_kind, target)
            now = utc_now()
            started_at = now if current.status == RunStatus.QUEUED and target == RunStatus.RUNNING else None
            finished_at = (
                now
                if target in {RunStatus.ACTIVE, RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
                else None
            )
            self.connection.execute(
                """
                UPDATE pipeline_runs
                SET status = ?,
                    current_step = COALESCE(?, current_step),
                    started_at = COALESCE(started_at, ?),
                    updated_at = ?,
                    finished_at = ?,
                    error_code = ?,
                    error_message = ?,
                    retry_count = retry_count + CASE WHEN ? = 'retrying' THEN 1 ELSE 0 END,
                    lease_owner = CASE WHEN ? IN ('paused','recovery_required','active','completed','failed','cancelled')
                                       THEN NULL ELSE lease_owner END,
                    lease_expires_at = CASE WHEN ? IN ('paused','recovery_required','active','completed','failed','cancelled')
                                           THEN NULL ELSE lease_expires_at END
                WHERE run_id = ? AND status = ?
                """,
                (
                    target.value,
                    current_step,
                    started_at,
                    now,
                    finished_at,
                    error_code,
                    error_message,
                    target.value,
                    target.value,
                    target.value,
                    run_id,
                    current.status.value,
                ),
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return self.get(run_id)

    @staticmethod
    def _validate_terminal(run_kind: RunKind, target: RunStatus) -> None:
        activation_kinds = {RunKind.INGESTION, RunKind.RE_EXTRACTION}
        if target == RunStatus.ACTIVE and run_kind not in activation_kinds:
            raise InvalidRunTransition(f"{run_kind.value} runs cannot become active")
        if target == RunStatus.COMPLETED and run_kind in activation_kinds:
            raise InvalidRunTransition(f"{run_kind.value} runs must activate, not complete")

