from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from typing import Literal

from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.evidence_presentation import EvidencePresentationService
from verified_rag.evidence_objects import EvidenceObjectService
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
        self,
        *,
        status: str = "pending",
        limit: int = 200,
        active_only: bool = False,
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
        clauses: list[str] = []
        parameters: list[object] = []
        if status != "all":
            clauses.append("pri.status = ?")
            parameters.append(status)
        if active_only:
            clauses.extend(
                (
                    "p.status = 'active'",
                    "p.active_run_id = pri.run_id",
                )
            )
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        parameters.append(limit)
        with self.database.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT pri.*, p.paper_id, p.title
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
                tuple(parameters),
            ).fetchall()
            linked = self._linked_evidence(
                connection,
                [str(row["review_item_id"]) for row in rows],
            )
        return [
            self._item(
                row,
                linked_evidence=linked.get(str(row["review_item_id"]), []),
            )
            for row in rows
        ]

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
        payload = dict(value or {})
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
                if decision == "edited":
                    payload = self._validated_edit_payload(
                        connection,
                        review_item_id=review_item_id,
                        value=payload,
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
                EvidenceObjectService(self.database).apply_review_decision(
                    connection,
                    review_item_id=review_item_id,
                    decision=decision,
                    reviewer=reviewer_name,
                    value=payload,
                    created_at=timestamp,
                )
                EvidencePresentationService().sync_active(connection)
                active = connection.execute(
                    """
                    SELECT 1 FROM papers
                    WHERE active_run_id = ? AND status = 'active'
                    """,
                    (item["run_id"],),
                ).fetchone()
                if active is not None:
                    connection.execute(
                        """
                        INSERT INTO retrieval_refresh_queue (
                          refresh_id, run_id, reason, status,
                          error_message, created_at, updated_at
                        ) VALUES (?, ?, 'evidence_review_decision', 'pending',
                                  NULL, ?, ?)
                        ON CONFLICT(run_id) DO UPDATE SET
                          reason = excluded.reason,
                          status = 'pending',
                          error_message = NULL,
                          updated_at = excluded.updated_at
                        """,
                        (
                            new_id("retrieval_refresh"),
                            item["run_id"],
                            timestamp,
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

    def list_batches(
        self,
        *,
        status: str = "pending",
        limit: int = 200,
        active_only: bool = False,
    ) -> list[dict[str, object]]:
        """Return reviewer-facing work units without hiding source signals."""
        if limit < 1 or limit > 1000:
            raise ParserReviewError("Parser review limit must be 1 to 1000.")
        items = self.list_items(
            status=status,
            limit=1000,
            active_only=active_only,
        )
        return _batch_review_items(items)[:limit]

    def summary(
        self,
        *,
        run_id: str | None = None,
        active_only: bool = False,
    ) -> dict[str, object]:
        clauses: list[str] = []
        parameters: list[object] = []
        if run_id:
            clauses.append("pri.run_id = ?")
            parameters.append(run_id)
        if active_only:
            clauses.extend(
                (
                    "p.status = 'active'",
                    "p.active_run_id = pri.run_id",
                )
            )
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        with self.database.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT pri.status, pri.severity, count(*) AS count
                FROM parser_review_items pri
                JOIN pipeline_runs pr ON pr.run_id = pri.run_id
                JOIN papers p ON p.paper_id = pr.paper_id
                {where}
                GROUP BY pri.status, pri.severity
                """,
                tuple(parameters),
            ).fetchall()
            pending_linked = connection.execute(
                f"""
                SELECT count(DISTINCT pri.review_item_id)
                FROM parser_review_items pri
                JOIN pipeline_runs pr ON pr.run_id = pri.run_id
                JOIN papers p ON p.paper_id = pr.paper_id
                JOIN evidence_object_review_links link
                  ON link.review_item_id = pri.review_item_id
                JOIN current_evidence_objects current
                  ON current.evidence_object_id = link.evidence_object_id
                {where + (" AND " if where else "WHERE ")}
                  pri.status = 'pending'
                  AND current.paper_id = p.paper_id
                  AND current.run_id = pri.run_id
                """,
                tuple(parameters),
            ).fetchone()[0]
            evidence_active = (
                """
                AND p.status = 'active'
                AND p.active_run_id = current.run_id
                """
                if active_only
                else ""
            )
            evidence_run = "AND current.run_id = ?" if run_id else ""
            evidence_parameters = (run_id,) if run_id else ()
            needs_review_objects = connection.execute(
                f"""
                SELECT count(*)
                FROM current_evidence_objects current
                JOIN papers p ON p.paper_id = current.paper_id
                WHERE current.verification_state = 'needs_review'
                {evidence_active}
                {evidence_run}
                """,
                evidence_parameters,
            ).fetchone()[0]
        counts = {
            f"{row['status']}:{row['severity']}": row["count"] for row in rows
        }
        pending = sum(
            count
            for key, count in counts.items()
            if key.startswith("pending:")
        )
        return {
            "run_id": run_id,
            "active_only": active_only,
            "total": sum(counts.values()),
            "pending": pending,
            "needs_review_evidence_objects": int(needs_review_objects),
            "linked_pending_tasks": int(pending_linked),
            "unmaterialized_pending_risks": max(
                0,
                pending - int(pending_linked),
            ),
            "counts": counts,
        }

    @staticmethod
    def _linked_evidence(
        connection: sqlite3.Connection,
        review_item_ids: list[str],
    ) -> dict[str, list[dict[str, object]]]:
        if not review_item_ids:
            return {}
        placeholders = ", ".join("?" for _ in review_item_ids)
        rows = connection.execute(
            f"""
            SELECT link.review_item_id, current.evidence_object_id,
                   current.paper_id, current.object_kind,
                   current.display_text, current.canonical_payload_json,
                   current.page_start, current.page_end, current.bbox_json,
                   current.verification_state, navigation.card_title,
                   navigation.answer_eligibility
            FROM evidence_object_review_links link
            JOIN current_evidence_objects current
              ON current.evidence_object_id = link.evidence_object_id
            LEFT JOIN evidence_navigation_metadata navigation
              ON navigation.evidence_object_id = current.evidence_object_id
            WHERE link.review_item_id IN ({placeholders})
            ORDER BY link.review_item_id, current.page_start,
                     current.evidence_object_id
            """,
            tuple(review_item_ids),
        ).fetchall()
        grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
        for row in rows:
            item = dict(row)
            item["canonical_payload"] = json.loads(
                item.pop("canonical_payload_json")
            )
            item["bbox"] = json.loads(item.pop("bbox_json"))
            grouped[str(item.pop("review_item_id"))].append(item)
        return grouped

    @staticmethod
    def _validated_edit_payload(
        connection: sqlite3.Connection,
        *,
        review_item_id: str,
        value: dict[str, object],
    ) -> dict[str, object]:
        linked = connection.execute(
            """
            SELECT current.evidence_object_id
            FROM evidence_object_review_links link
            JOIN current_evidence_objects current
              ON current.evidence_object_id = link.evidence_object_id
            WHERE link.review_item_id = ?
            ORDER BY current.evidence_object_id
            """,
            (review_item_id,),
        ).fetchall()
        linked_ids = [str(row["evidence_object_id"]) for row in linked]
        if not linked_ids:
            raise ParserReviewError(
                "This parser review item has no current evidence object to edit."
            )
        selected = str(value.get("evidence_object_id") or "").strip()
        if not selected and len(linked_ids) == 1:
            selected = linked_ids[0]
        if not selected:
            raise ParserReviewError(
                "Choose which linked evidence object you checked and edited."
            )
        if selected not in linked_ids:
            raise ParserReviewError(
                "The selected evidence object is not linked to this review item."
            )
        display_text = str(value.get("display_text") or "").strip()
        if not display_text:
            raise ParserReviewError("Edited source text cannot be empty.")
        canonical_payload = value.get("canonical_payload")
        if not isinstance(canonical_payload, dict):
            raise ParserReviewError(
                "Edited structured content must be a JSON object."
            )
        return {
            **value,
            "evidence_object_id": selected,
            "display_text": display_text,
            "canonical_payload": canonical_payload,
        }

    @staticmethod
    def _item(
        row: sqlite3.Row,
        *,
        linked_evidence: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        item = dict(row)
        item["evidence"] = json.loads(item.pop("evidence_json"))
        decision_json = item.pop("decision_json")
        item["decision"] = (
            json.loads(decision_json) if decision_json is not None else None
        )
        item["linked_evidence_objects"] = linked_evidence or []
        return item


def _batch_review_items(
    items: list[dict[str, object]],
) -> list[dict[str, object]]:
    grouped: dict[
        tuple[str, str], list[dict[str, object]]
    ] = defaultdict(list)
    for item in items:
        evidence = item.get("evidence")
        evidence_map = evidence if isinstance(evidence, dict) else {}
        batch_key = str(
            evidence_map.get("review_batch_key")
            or f"review-item:{item['review_item_id']}"
        )
        grouped[
            (str(item["document_version_id"]), batch_key)
        ].append(item)

    severity_rank = {
        "critical": 0,
        "high": 1,
        "medium": 2,
        "low": 3,
    }
    batches: list[dict[str, object]] = []
    for (document_version_id, batch_key), batch_items in grouped.items():
        ordered_items = sorted(
            batch_items,
            key=lambda item: (
                severity_rank.get(str(item.get("severity")), 4),
                str(item.get("created_at") or ""),
                str(item["review_item_id"]),
            ),
        )
        first = ordered_items[0]
        pages = sorted(
            {
                page
                for item in ordered_items
                for page in _review_item_pages(item)
            }
        )
        identity = (
            f"{document_version_id}:{batch_key}".encode()
        )
        batches.append(
            {
                "review_batch_id": (
                    "rb_" + hashlib.sha256(identity).hexdigest()[:24]
                ),
                "review_batch_key": batch_key,
                "document_version_id": document_version_id,
                "run_id": first["run_id"],
                "parse_id": first["parse_id"],
                "paper_id": first.get("paper_id"),
                "title": first["title"],
                "status": first["status"],
                "highest_severity": ordered_items[0]["severity"],
                "pages": pages,
                "item_count": len(ordered_items),
                "reason_codes": sorted(
                    {
                        str(item["reason_code"])
                        for item in ordered_items
                    }
                ),
                "items": ordered_items,
            }
        )
    return sorted(
        batches,
        key=lambda batch: (
            severity_rank.get(str(batch["highest_severity"]), 4),
            str(batch["title"]),
            list(batch["pages"]),
            str(batch["review_batch_id"]),
        ),
    )


def _review_item_pages(item: dict[str, object]) -> list[int]:
    evidence = item.get("evidence")
    if not isinstance(evidence, dict):
        return []
    pages = evidence.get("pages")
    if isinstance(pages, list):
        return sorted(
            {
                page
                for page in pages
                if isinstance(page, int) and not isinstance(page, bool)
            }
        )
    boxes = evidence.get("boxes")
    if not isinstance(boxes, list):
        return []
    return sorted(
        {
            int(box["page"])
            for box in boxes
            if isinstance(box, dict)
            and isinstance(box.get("page"), int)
        }
    )
