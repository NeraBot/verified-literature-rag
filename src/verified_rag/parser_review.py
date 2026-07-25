from __future__ import annotations

import json
import sqlite3
from typing import Literal

from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id


ReviewDecision = Literal["accepted", "edited", "rejected", "resolved"]


class ParserReviewError(RuntimeError):
    code = "parser_review_failed"
    http_status = 409


def insert_parser_review_item(
    connection: sqlite3.Connection,
    *,
    run_id: str,
    parse_id: str,
    document_version_id: str,
    object_kind: str,
    object_key: str,
    reason_code: str,
    severity: str,
    recommended_action: str,
    evidence: dict[str, object],
    source_region_id: str | None = None,
    created_at: str | None = None,
) -> str:
    review_item_id = new_id("parser_review")
    timestamp = created_at or utc_now()
    connection.execute(
        """
        INSERT INTO parser_review_items (
          review_item_id, run_id, parse_id, document_version_id,
          source_region_id, object_kind, object_key, reason_code, severity,
          status, recommended_action, evidence_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
        ON CONFLICT(run_id, object_kind, object_key, reason_code) DO NOTHING
        """,
        (
            review_item_id,
            run_id,
            parse_id,
            document_version_id,
            source_region_id,
            object_kind,
            object_key,
            reason_code,
            severity,
            recommended_action,
            canonical_json(evidence),
            timestamp,
        ),
    )
    inserted = connection.execute(
        "SELECT changes()"
    ).fetchone()[0]
    if inserted:
        connection.execute(
            """
            INSERT INTO parser_review_events (
              review_event_id, review_item_id, action, value_json,
              reviewer, created_at
            ) VALUES (?, ?, 'created', ?, NULL, ?)
            """,
            (
                new_id("event"),
                review_item_id,
                canonical_json(
                    {
                        "reason_code": reason_code,
                        "severity": severity,
                        "recommended_action": recommended_action,
                    }
                ),
                timestamp,
            ),
        )
        return review_item_id
    row = connection.execute(
        """
        SELECT review_item_id FROM parser_review_items
        WHERE run_id = ? AND object_kind = ? AND object_key = ?
          AND reason_code = ?
        """,
        (run_id, object_kind, object_key, reason_code),
    ).fetchone()
    return str(row["review_item_id"])


class ParserReviewService:
    """Audit-only review decisions for uncertain parser objects."""

    def __init__(self, database: Database):
        self.database = database

    def list_items(
        self, *, status: str = "pending", limit: int = 200
    ) -> list[dict[str, object]]:
        if status not in {
            "pending",
            "accepted",
            "edited",
            "rejected",
            "resolved",
            "all",
        }:
            raise ParserReviewError("Unsupported parser review status.")
        if limit < 1 or limit > 1000:
            raise ParserReviewError("Parser review limit must be 1 to 1000.")
        where = "" if status == "all" else "WHERE pri.status = ?"
        parameters: tuple[object, ...] = (
            (limit,) if status == "all" else (status, limit)
        )
        with self.database.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT pri.*, p.title
                FROM parser_review_items pri
                JOIN pipeline_runs pr ON pr.run_id = pri.run_id
                JOIN papers p ON p.paper_id = pr.paper_id
                {where}
                ORDER BY
                  CASE pri.severity
                    WHEN 'critical' THEN 0 WHEN 'high' THEN 1
                    WHEN 'medium' THEN 2 ELSE 3
                  END,
                  pri.created_at, pri.review_item_id
                LIMIT ?
                """,
                parameters,
            ).fetchall()
        return [self._item(row) for row in rows]

    def decide(
        self,
        review_item_id: str,
        *,
        decision: ReviewDecision,
        reviewer: str,
        value: dict[str, object] | None = None,
    ) -> dict[str, object]:
        reviewer_name = reviewer.strip()
        if not reviewer_name:
            raise ParserReviewError("A reviewer identifier is required.")
        timestamp = utc_now()
        payload = value or {}
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                item = connection.execute(
                    """
                    SELECT * FROM parser_review_items
                    WHERE review_item_id = ?
                    """,
                    (review_item_id,),
                ).fetchone()
                if item is None:
                    raise ParserReviewError("Parser review item not found.")
                if item["status"] != "pending":
                    raise ParserReviewError(
                        "This parser review item already has a decision."
                    )
                connection.execute(
                    """
                    UPDATE parser_review_items
                    SET status = ?, decision_json = ?, reviewer = ?,
                        decided_at = ?
                    WHERE review_item_id = ? AND status = 'pending'
                    """,
                    (
                        decision,
                        canonical_json(payload),
                        reviewer_name,
                        timestamp,
                        review_item_id,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO parser_review_events (
                      review_event_id, review_item_id, action, value_json,
                      reviewer, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("event"),
                        review_item_id,
                        decision,
                        canonical_json(payload),
                        reviewer_name,
                        timestamp,
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {
            "review_item_id": review_item_id,
            "status": decision,
            "reviewer": reviewer_name,
            "decided_at": timestamp,
        }

    def summary(self, *, run_id: str | None = None) -> dict[str, object]:
        where = "WHERE run_id = ?" if run_id else ""
        parameters = (run_id,) if run_id else ()
        with self.database.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT status, severity, count(*) AS count
                FROM parser_review_items
                {where}
                GROUP BY status, severity
                """,
                parameters,
            ).fetchall()
        counts = {
            f"{row['status']}:{row['severity']}": row["count"] for row in rows
        }
        return {
            "run_id": run_id,
            "total": sum(counts.values()),
            "pending": sum(
                count
                for key, count in counts.items()
                if key.startswith("pending:")
            ),
            "counts": counts,
        }

    @staticmethod
    def _item(row: sqlite3.Row) -> dict[str, object]:
        item = dict(row)
        item["evidence"] = json.loads(item.pop("evidence_json"))
        decision_json = item.pop("decision_json")
        item["decision"] = (
            json.loads(decision_json) if decision_json is not None else None
        )
        return item
