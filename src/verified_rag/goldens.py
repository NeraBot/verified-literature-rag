from __future__ import annotations

import json

from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
from verified_rag.lookup import LookupService, PaperNotFound


class Phase1GoldenHarness:
    """Component smoke harness for fact, table-fact, and qualifier trust checks."""

    KINDS = ("fact", "table_fact", "qualifier")

    def __init__(self, database: Database):
        self.database = database
        self.lookup = LookupService(database)

    def run(self, *, code_version: str | None = None) -> dict[str, object]:
        with self.database.connection() as connection:
            questions = connection.execute(
                """
                SELECT * FROM golden_questions
                WHERE active = 1 AND kind IN ('fact','table_fact','qualifier')
                ORDER BY question_id
                """
            ).fetchall()
            config_version = connection.execute(
                "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
            ).fetchone()[0]
            corpus = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT paper_id, active_run_id FROM papers
                    WHERE status = 'active' ORDER BY paper_id
                    """
                )
            ]
            accepted_feedback = [
                {
                    "fixture_candidate_id": row["fixture_candidate_id"],
                    "source_kind": row["source_kind"],
                    "source_id": row["source_id"],
                    "labels_version": row["labels_version"],
                }
                for row in connection.execute(
                    """
                    SELECT fixture_candidate_id, source_kind, source_id,
                           labels_version
                    FROM evaluation_fixture_candidates
                    WHERE status = 'accepted'
                    ORDER BY labels_version, fixture_candidate_id
                    """
                )
            ]
        results: list[dict[str, object]] = []
        for row in questions:
            expected = json.loads(row["expected_json"])
            result = self._evaluate(expected)
            results.append(
                {
                    "question_id": row["question_id"],
                    "kind": row["kind"],
                    **result,
                }
            )
        passed = sum(item["status"] == "passed" for item in results)
        failed = sum(item["status"] == "failed" for item in results)
        total = len(results)
        metrics = {
            "total": total,
            "passed": passed,
            "failed": failed,
            "pass_rate": passed / total if total else None,
            "kinds": list(self.KINDS),
        }
        now = utc_now()
        run_id = new_id("run")
        evaluation_run_id = new_id("evaluation")
        labels_version = (
            questions[0]["labels_version"] if questions else "phase1-unlabelled"
        )
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, run_kind, status, current_step, config_version,
                  started_at, updated_at, finished_at
                ) VALUES (?, 'evaluation', 'completed', 'phase1_goldens', ?, ?, ?, ?)
                """,
                (run_id, config_version, now, now, now),
            )
            connection.execute(
                """
                INSERT INTO pipeline_steps (
                  run_id, step_name, status, attempt, progress_current, progress_total,
                  artifact_manifest_json, started_at, finished_at
                ) VALUES (?, 'phase1_goldens', 'completed', 1, ?, ?, ?, ?, ?)
                """,
                (run_id, total, total, canonical_json(metrics), now, now),
            )
            connection.execute(
                """
                INSERT INTO evaluation_runs (
                  evaluation_run_id, pipeline_run_id, labels_version,
                  corpus_snapshot_json, config_version, code_version,
                  metrics_json, created_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evaluation_run_id,
                    run_id,
                    labels_version,
                    canonical_json(
                        {
                            "active_papers": corpus,
                            "accepted_feedback_fixtures": accepted_feedback,
                            "feedback_runtime_authority": False,
                        }
                    ),
                    config_version,
                    code_version,
                    canonical_json(metrics),
                    now,
                    now,
                ),
            )
            for item in results:
                connection.execute(
                    """
                    INSERT INTO evaluation_results (
                      evaluation_run_id, question_id, status, result_json
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        evaluation_run_id,
                        item["question_id"],
                        item["status"],
                        canonical_json(item),
                    ),
                )
        return {
            "evaluation_run_id": evaluation_run_id,
            "pipeline_run_id": run_id,
            "metrics": metrics,
            "results": results,
        }

    def _evaluate(self, expected: dict[str, object]) -> dict[str, object]:
        identifier = str(expected.get("paper", ""))
        try:
            lookup = self.lookup.lookup(identifier)
        except PaperNotFound:
            return {"status": "failed", "reason": f"Active paper {identifier!r} was not found"}
        matching = list(lookup["claims"])
        claim_contains = expected.get("claim_contains")
        if claim_contains:
            needle = str(claim_contains).casefold()
            matching = [
                claim for claim in matching if needle in str(claim["claim_text"]).casefold()
            ]
        source_kind = expected.get("source_kind")
        if source_kind:
            matching = [
                claim
                for claim in matching
                if any(span["source_kind"] == source_kind for span in claim["evidence"])
            ]
        hedge_contains = expected.get("hedge_contains")
        if hedge_contains:
            needle = str(hedge_contains).casefold()
            matching = [
                claim for claim in matching if needle in str(claim["hedges"]).casefold()
            ]
        if not matching:
            return {
                "status": "failed",
                "reason": "No active verified claim satisfied the expected evidence constraints",
            }
        return {
            "status": "passed",
            "claim_ids": [claim["claim_id"] for claim in matching],
        }
