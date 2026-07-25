from __future__ import annotations

import json
import sqlite3
from typing import Literal

from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id


FeedbackVerdict = Literal["supported", "partially_supported", "unsupported"]


class FeedbackError(ValueError):
    pass


class HumanFeedbackService:
    """Persist feedback as versioned evaluation input, never as runtime authority."""

    def __init__(self, database: Database):
        self.database = database

    def submit_answer_claim(
        self,
        *,
        query_run_id: str,
        answer_claim_key: str,
        verdict: FeedbackVerdict,
        reason: str | None,
        labels_version: str,
        submitted_by: str = "user",
    ) -> dict[str, object]:
        if not labels_version.strip():
            raise FeedbackError("A labels version is required")
        now = utc_now()
        feedback_id = new_id("answer_feedback")
        with self.database.connection() as connection, connection:
            rows = connection.execute(
                """
                SELECT ac.statement_text, ac.claim_id, ac.span_id, qr.question
                FROM answer_claims ac
                JOIN query_runs qr ON qr.query_run_id = ac.query_run_id
                WHERE ac.query_run_id = ? AND ac.answer_claim_key = ?
                ORDER BY ac.claim_id, ac.span_id
                """,
                (query_run_id, answer_claim_key),
            ).fetchall()
            if not rows:
                raise FeedbackError("The answer claim does not exist")
            connection.execute(
                """
                INSERT INTO answer_claim_feedback (
                  feedback_id, query_run_id, answer_claim_key, verdict, reason,
                  submitted_by, labels_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    feedback_id,
                    query_run_id,
                    answer_claim_key,
                    verdict,
                    reason,
                    submitted_by,
                    labels_version,
                    now,
                ),
            )
            connection.execute(
                """
                UPDATE answer_claims SET reviewer_verdict = ?
                WHERE query_run_id = ? AND answer_claim_key = ?
                """,
                (verdict, query_run_id, answer_claim_key),
            )
            fixture = {
                "schema": "answer-claim-feedback-v1",
                "question": rows[0]["question"],
                "answer_claim_key": answer_claim_key,
                "statement": rows[0]["statement_text"],
                "claim_ids": sorted({row["claim_id"] for row in rows}),
                "span_ids": sorted({row["span_id"] for row in rows}),
                "expected_verdict": verdict,
                "reason": reason,
                "source_feedback_id": feedback_id,
            }
            fixture_id = self._insert_candidate(
                connection,
                source_kind="answer_feedback",
                source_id=feedback_id,
                labels_version=labels_version,
                fixture=fixture,
                created_at=now,
            )
        return {
            "feedback_id": feedback_id,
            "fixture_candidate_id": fixture_id,
            "query_run_id": query_run_id,
            "answer_claim_key": answer_claim_key,
            "verdict": verdict,
            "labels_version": labels_version,
            "runtime_policy_changed": False,
        }

    def materialize_candidates(self, *, labels_version: str) -> dict[str, int]:
        if not labels_version.strip():
            raise FeedbackError("A labels version is required")
        now = utc_now()
        counts = {"correction": 0, "pattern_log": 0, "answer_feedback": 0}
        with self.database.connection() as connection, connection:
            corrections = connection.execute(
                """
                SELECT correction_id, target_type, target_id, original_json,
                       proposed_json, evidence_span_id, source_of_error,
                       reason_tag, status
                FROM corrections WHERE status IN ('approved','edited')
                ORDER BY correction_id
                """
            ).fetchall()
            for row in corrections:
                fixture = {
                    "schema": "correction-regression-v1",
                    **dict(row),
                    "original": json.loads(row["original_json"]),
                    "expected": json.loads(row["proposed_json"]),
                }
                fixture.pop("original_json")
                fixture.pop("proposed_json")
                if self._insert_candidate(
                    connection,
                    source_kind="correction",
                    source_id=row["correction_id"],
                    labels_version=labels_version,
                    fixture=fixture,
                    created_at=now,
                ):
                    counts["correction"] += 1
            patterns = connection.execute(
                """
                SELECT pattern_event_id, reason_tag, correction_id, notes,
                       occurred_at
                FROM pattern_log ORDER BY pattern_event_id
                """
            ).fetchall()
            for row in patterns:
                if self._insert_candidate(
                    connection,
                    source_kind="pattern_log",
                    source_id=row["pattern_event_id"],
                    labels_version=labels_version,
                    fixture={"schema": "pattern-regression-v1", **dict(row)},
                    created_at=now,
                ):
                    counts["pattern_log"] += 1
        return counts

    def list_candidates(self, *, status: str = "candidate") -> list[dict[str, object]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM evaluation_fixture_candidates
                WHERE status = ? ORDER BY created_at, fixture_candidate_id
                """,
                (status,),
            ).fetchall()
        return [
            {**dict(row), "fixture": json.loads(row["fixture_json"])}
            for row in rows
        ]

    def decide_candidate(
        self, fixture_candidate_id: str, *, status: Literal["accepted", "rejected"]
    ) -> dict[str, object]:
        with self.database.connection() as connection, connection:
            cursor = connection.execute(
                """
                UPDATE evaluation_fixture_candidates SET status = ?
                WHERE fixture_candidate_id = ? AND status = 'candidate'
                """,
                (status, fixture_candidate_id),
            )
            if cursor.rowcount != 1:
                raise FeedbackError(
                    "The fixture candidate does not exist or was already decided"
                )
            row = connection.execute(
                """
                SELECT labels_version FROM evaluation_fixture_candidates
                WHERE fixture_candidate_id = ?
                """,
                (fixture_candidate_id,),
            ).fetchone()
        return {
            "fixture_candidate_id": fixture_candidate_id,
            "status": status,
            "labels_version": row["labels_version"],
            "runtime_policy_changed": False,
        }

    @staticmethod
    def _insert_candidate(
        connection: sqlite3.Connection,
        *,
        source_kind: str,
        source_id: str,
        labels_version: str,
        fixture: dict[str, object],
        created_at: str,
    ) -> str | None:
        fixture_id = new_id("fixture_candidate")
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO evaluation_fixture_candidates (
              fixture_candidate_id, source_kind, source_id, labels_version,
              fixture_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'candidate', ?)
            """,
            (
                fixture_id,
                source_kind,
                source_id,
                labels_version,
                canonical_json(fixture),
                created_at,
            ),
        )
        return fixture_id if cursor.rowcount == 1 else None
