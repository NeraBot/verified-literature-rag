from __future__ import annotations

from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id

PAPER_REMOVAL_CONFIRMATION = "REMOVE PAPER"


class PaperRemovalError(ValueError):
    pass


class PaperRemovalService:
    """Remove one paper from active use while preserving its audit history."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def remove(self, *, paper_id: str, confirmation: str) -> dict[str, object]:
        if confirmation.strip() != PAPER_REMOVAL_CONFIRMATION:
            raise PaperRemovalError(
                f'Type "{PAPER_REMOVAL_CONFIRMATION}" to confirm paper removal.'
            )

        now = utc_now()
        maintenance_run_id = new_id("run")
        refresh_id = new_id("retrieval_refresh")
        with self.database.connection() as connection, connection:
            paper = connection.execute(
                """
                SELECT paper_id, title, status
                FROM papers
                WHERE paper_id = ?
                """,
                (paper_id,),
            ).fetchone()
            if paper is None or paper["status"] == "tombstoned":
                raise PaperRemovalError("The active paper could not be found.")

            unfinished = connection.execute(
                """
                SELECT run_id, status
                FROM pipeline_runs
                WHERE paper_id = ?
                  AND status IN (
                    'queued','running','retrying','paused',
                    'recovery_required','staged'
                  )
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (paper_id,),
            ).fetchone()
            if unfinished is not None:
                raise PaperRemovalError(
                    "This paper still has an unfinished ingestion run. Cancel or "
                    "finish that run before removing the paper."
                )

            config_row = connection.execute(
                """
                SELECT active_config_version
                FROM configuration_state
                WHERE singleton = 1
                """
            ).fetchone()
            if config_row is None:
                raise PaperRemovalError("No active configuration is registered.")

            connection.execute(
                """
                UPDATE papers
                SET status = 'tombstoned',
                    active_run_id = NULL,
                    tombstoned_at = ?,
                    tombstone_reason = 'user_removed'
                WHERE paper_id = ?
                """,
                (now, paper_id),
            )
            connection.execute(
                """
                UPDATE extractions
                SET is_current = 0
                WHERE paper_id = ? AND is_current = 1
                """,
                (paper_id,),
            )
            connection.execute(
                """
                UPDATE query_runs
                SET stale_at = COALESCE(stale_at, ?),
                    stale_reason = COALESCE(stale_reason, 'paper_removed')
                WHERE stale_at IS NULL
                  AND (
                    paper_id = ?
                    OR retrieval_json LIKE ?
                    OR coverage_json LIKE ?
                  )
                """,
                (now, paper_id, f'%"{paper_id}"%', f'%"{paper_id}"%'),
            )
            connection.execute(
                """
                UPDATE corpus_index_generations
                SET status = 'abandoned',
                    error_message = 'Invalidated after a paper was removed.'
                WHERE status IN ('active','staged')
                """
            )
            remaining_active = int(
                connection.execute(
                    "SELECT count(*) FROM papers WHERE status = 'active'"
                ).fetchone()[0]
            )
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, paper_id, document_version_id, run_kind, status,
                  current_step, config_version, started_at, updated_at, finished_at
                ) VALUES (?, NULL, NULL, 'maintenance', 'completed', NULL, ?, ?, ?, ?)
                """,
                (
                    maintenance_run_id,
                    config_row["active_config_version"],
                    now,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO retrieval_refresh_queue (
                  refresh_id, run_id, reason, status, created_at, updated_at
                ) VALUES (?, ?, 'paper_removed', ?, ?, ?)
                """,
                (
                    refresh_id,
                    maintenance_run_id,
                    "pending" if remaining_active else "completed",
                    now,
                    now,
                ),
            )
        return {
            "paper_id": paper_id,
            "title": str(paper["title"]),
            "status": "removed",
            "index_refresh_id": refresh_id,
            "index_refresh_status": "pending" if remaining_active else "completed",
            "audit_history_preserved": True,
        }
