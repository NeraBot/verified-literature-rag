from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id


class ReviewError(RuntimeError):
    code = "manual_review_failed"
    http_status = 409

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ManualReviewService:
    """Auditable single-user correction of excluded claims over exact stored evidence."""

    def __init__(self, database: Database, settings: Settings):
        self.database = database
        self.settings = settings

    def list_pending(self) -> list[dict[str, object]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                SELECT c.claim_id, c.claim_kind, c.claim_text, c.created_at,
                       p.paper_id, p.title, e.extraction_id, e.run_id,
                       s.span_id, s.quote_text, s.page_start, s.page_end, s.section,
                       s.source_kind, s.table_cell_json, vr.reason AS verifier_reason,
                       vr.faithfulness_status, vr.context_status, vr.hedge_status,
                       fx.reason AS exclusion_reason
                FROM claims c
                JOIN extractions e ON e.extraction_id = c.extraction_id AND e.is_current = 1
                JOIN papers p ON p.paper_id = c.paper_id AND p.status = 'active'
                JOIN claim_evidence ce ON ce.claim_id = c.claim_id
                JOIN evidence_spans s ON s.span_id = ce.span_id
                LEFT JOIN verification_results vr
                  ON vr.target_type = 'claim' AND vr.target_id = c.claim_id
                  AND vr.attempt = (
                    SELECT max(latest.attempt) FROM verification_results latest
                    WHERE latest.target_type = 'claim' AND latest.target_id = c.claim_id
                  )
                LEFT JOIN field_exclusions fx
                  ON fx.target_type = 'claim' AND fx.target_id = c.claim_id
                WHERE c.verification_status = 'excluded'
                  AND NOT EXISTS (
                    SELECT 1 FROM corrections created_revision
                    WHERE json_extract(created_revision.proposed_json, '$.claim_id') = c.claim_id
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM corrections correction
                    JOIN claims reviewed_target ON reviewed_target.claim_id = correction.target_id
                    WHERE correction.target_type = 'claim'
                      AND reviewed_target.lineage_id = c.lineage_id
                      AND correction.status IN ('approved','edited','rejected')
                  )
                ORDER BY p.title, c.claim_kind, c.created_at, s.span_id
                """
            ).fetchall()
        grouped: dict[str, dict[str, object]] = {}
        for row in rows:
            item = grouped.setdefault(
                row["claim_id"],
                {
                    "claim_id": row["claim_id"],
                    "claim_kind": row["claim_kind"],
                    "claim_text": row["claim_text"],
                    "paper_id": row["paper_id"],
                    "title": row["title"],
                    "extraction_id": row["extraction_id"],
                    "run_id": row["run_id"],
                    "verifier_reason": self._concise_verifier_reason(
                        row["verifier_reason"],
                        faithfulness=row["faithfulness_status"],
                        context=row["context_status"],
                        hedge=row["hedge_status"],
                    ),
                    "verifier_reason_full": row["verifier_reason"],
                    "verification": {
                        "faithfulness": row["faithfulness_status"],
                        "context": row["context_status"],
                        "hedge": row["hedge_status"],
                    },
                    "exclusion_reason": row["exclusion_reason"],
                    "evidence": [],
                },
            )
            item["evidence"].append(
                {
                    "span_id": row["span_id"],
                    "quote_text": row["quote_text"],
                    "page_start": row["page_start"],
                    "page_end": row["page_end"],
                    "section": row["section"],
                    "source_kind": row["source_kind"],
                    "table_cell": json.loads(row["table_cell_json"])
                    if row["table_cell_json"]
                    else None,
                }
            )
        return list(grouped.values())

    def list_archive(self) -> list[dict[str, object]]:
        with self.database.connection() as connection:
            rows = connection.execute(
                """
                WITH RECURSIVE claim_roots(claim_id, root_claim_id) AS (
                  SELECT claim_id, claim_id FROM claims WHERE predecessor_claim_id IS NULL
                  UNION ALL
                  SELECT child.claim_id, claim_roots.root_claim_id
                  FROM claims child
                  JOIN claim_roots ON child.predecessor_claim_id = claim_roots.claim_id
                )
                SELECT correction.correction_id, correction.status,
                       correction.created_at, correction.decided_at,
                       correction.original_json, correction.proposed_json,
                       root.claim_id AS source_claim_id,
                       root.lineage_id, root.claim_kind AS source_claim_kind,
                       root.claim_text AS source_claim_text, p.paper_id, p.title,
                       revised.claim_id AS revised_claim_id,
                       revised.claim_kind AS revised_claim_kind,
                       revised.claim_text AS revised_claim_text,
                       revised.verification_status AS revised_claim_status,
                       anchor.page_start AS evidence_page,
                       anchor.section AS evidence_section
                FROM corrections correction
                JOIN claims target ON target.claim_id = correction.target_id
                JOIN claim_roots ON claim_roots.claim_id = target.claim_id
                JOIN claims root ON root.claim_id = claim_roots.root_claim_id
                JOIN papers p ON p.paper_id = root.paper_id
                LEFT JOIN claims revised
                  ON revised.claim_id = json_extract(correction.proposed_json, '$.claim_id')
                LEFT JOIN evidence_spans anchor
                  ON anchor.span_id = correction.evidence_span_id
                WHERE correction.target_type = 'claim'
                  AND correction.status IN (
                    'approved','edited','rejected','reversed','stale'
                  )
                ORDER BY COALESCE(correction.decided_at, correction.created_at) DESC,
                         correction.correction_id DESC
                """
            ).fetchall()
            events = connection.execute(
                """
                SELECT event_id, correction_id, action, reason, created_at
                FROM correction_events
                WHERE correction_id IN (
                  SELECT correction_id FROM corrections WHERE target_type = 'claim'
                )
                ORDER BY created_at, event_id
                """
            ).fetchall()
        events_by_correction: dict[str, list[dict[str, object]]] = {}
        for event in events:
            events_by_correction.setdefault(event["correction_id"], []).append(dict(event))
        by_lineage: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            by_lineage.setdefault(row["lineage_id"], []).append(row)
        archive: list[dict[str, object]] = []
        for lineage_rows in by_lineage.values():
            chosen = next(
                (
                    row
                    for row in lineage_rows
                    if row["status"] in {"approved", "edited", "rejected"}
                ),
                lineage_rows[0],
            )
            correction_ids = [row["correction_id"] for row in lineage_rows]
            lineage_events = [
                event
                for correction_id in correction_ids
                for event in events_by_correction.get(correction_id, [])
            ]
            lineage_events.sort(
                key=lambda event: (str(event["created_at"]), str(event["event_id"]))
            )
            archive.append(
                {
                    **dict(chosen),
                    "original": json.loads(chosen["original_json"]),
                    "proposed": json.loads(chosen["proposed_json"]),
                    "correction_ids": correction_ids,
                    "events": lineage_events,
                }
            )
        archive.sort(
            key=lambda item: (
                str(item.get("decided_at") or item["created_at"]),
                str(item["correction_id"]),
            ),
            reverse=True,
        )
        return archive

    def reject_claim(
        self,
        claim_id: str,
        *,
        reason: str,
        reviewer: str = "local_user",
    ) -> dict[str, object]:
        review_reason = reason.strip()
        if len(review_reason) < 5 or len(review_reason) > 2000:
            raise ReviewError("Record a rejection reason of 5 to 2000 characters.")
        with self.database.connection() as connection:
            source = connection.execute(
                """
                SELECT c.*, e.extraction_id
                FROM claims c
                JOIN extractions e ON e.extraction_id = c.extraction_id AND e.is_current = 1
                JOIN papers p ON p.paper_id = c.paper_id AND p.status = 'active'
                WHERE c.claim_id = ? AND c.verification_status = 'excluded'
                  AND NOT EXISTS (
                    SELECT 1 FROM corrections created_revision
                    WHERE json_extract(created_revision.proposed_json, '$.claim_id') = c.claim_id
                  )
                """,
                (claim_id,),
            ).fetchone()
            if source is None:
                raise ReviewError("This claim is not an excluded claim in the active paper.")
            if connection.execute(
                """
                SELECT 1 FROM corrections
                JOIN claims reviewed_target ON reviewed_target.claim_id = corrections.target_id
                WHERE target_type = 'claim' AND reviewed_target.lineage_id = ?
                  AND status IN ('approved','edited','rejected')
                """,
                (source["lineage_id"],),
            ).fetchone():
                raise ReviewError("This claim lineage already has an active review decision.")
            evidence = connection.execute(
                "SELECT span_id FROM claim_evidence WHERE claim_id = ? ORDER BY span_id LIMIT 1",
                (claim_id,),
            ).fetchone()
        if evidence is None:
            raise ReviewError("This claim has no retained evidence anchor.")
        now = utc_now()
        correction_id = new_id("correction")
        proposed = {
            "action": "reject",
            "source_claim_id": claim_id,
            "verification_status": "excluded",
        }
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            eligible = connection.execute(
                """
                SELECT 1 FROM claims c
                JOIN extractions e ON e.extraction_id = c.extraction_id AND e.is_current = 1
                WHERE c.claim_id = ? AND c.verification_status = 'excluded'
                  AND NOT EXISTS (
                    SELECT 1 FROM corrections created_revision
                    WHERE json_extract(created_revision.proposed_json, '$.claim_id') = c.claim_id
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM corrections active_decision
                    JOIN claims reviewed_target
                      ON reviewed_target.claim_id = active_decision.target_id
                    WHERE active_decision.target_type = 'claim'
                      AND reviewed_target.lineage_id = c.lineage_id
                      AND active_decision.status IN ('approved','edited','rejected')
                  )
                """,
                (claim_id,),
            ).fetchone()
            if eligible is None:
                raise ReviewError("The claim lineage changed; reload the review queue.")
            connection.execute(
                """
                INSERT INTO corrections (
                  correction_id, target_type, target_id, base_extraction_id,
                  original_json, proposed_json, evidence_span_id, source_of_error,
                  flagged_by, reason_tag, status, created_at, decided_at
                ) VALUES (?, 'claim', ?, ?, ?, ?, ?, 'extraction', ?,
                          'garbage_extraction', 'rejected', ?, ?)
                """,
                (
                    correction_id,
                    claim_id,
                    source["extraction_id"],
                    canonical_json(self._claim_json(source)),
                    canonical_json(proposed),
                    evidence["span_id"],
                    reviewer,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO correction_events (
                  event_id, correction_id, action, value_json, reason, created_at
                ) VALUES (?, ?, 'rejected', ?, ?, ?)
                """,
                (
                    new_id("event"),
                    correction_id,
                    canonical_json(proposed),
                    review_reason,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO pattern_log (
                  pattern_event_id, reason_tag, occurred_at, correction_id, notes
                ) VALUES (?, 'garbage_extraction', ?, ?, ?)
                """,
                (new_id("pattern"), now, correction_id, review_reason),
            )
            connection.commit()
        return {
            "status": "rejected",
            "claim_id": claim_id,
            "correction_id": correction_id,
        }

    def approve_claim(
        self,
        claim_id: str,
        *,
        proposed_claim_text: str,
        proposed_claim_kind: str | None = None,
        reason: str,
        reviewer: str = "local_user",
    ) -> dict[str, object]:
        proposed_text = proposed_claim_text.strip()
        review_reason = reason.strip()
        if len(proposed_text) < 10 or len(proposed_text) > 4000:
            raise ReviewError("The reviewed claim must contain 10 to 4000 characters.")
        if len(review_reason) < 5 or len(review_reason) > 2000:
            raise ReviewError("Record a review reason of 5 to 2000 characters.")
        allowed_kinds = {"problem", "method", "dataset", "limitation", "key_result"}

        with self.database.connection() as connection:
            source = connection.execute(
                """
                SELECT c.*, e.document_version_id, e.parse_id,
                       e.model_config_version, e.extraction_id,
                       p.active_run_id, p.paper_id, p.title
                FROM claims c
                JOIN extractions e ON e.extraction_id = c.extraction_id AND e.is_current = 1
                JOIN papers p ON p.paper_id = c.paper_id AND p.status = 'active'
                WHERE c.claim_id = ? AND c.verification_status = 'excluded'
                  AND NOT EXISTS (
                    SELECT 1 FROM corrections created_revision
                    WHERE json_extract(created_revision.proposed_json, '$.claim_id') = c.claim_id
                  )
                """,
                (claim_id,),
            ).fetchone()
            if source is None:
                raise ReviewError("This claim is not an excluded claim in the active paper.")
            if connection.execute(
                """
                SELECT 1 FROM corrections
                JOIN claims reviewed_target ON reviewed_target.claim_id = corrections.target_id
                WHERE target_type = 'claim' AND reviewed_target.lineage_id = ?
                  AND status IN ('approved','edited','rejected')
                """,
                (source["lineage_id"],),
            ).fetchone():
                raise ReviewError("This claim lineage already has an active review decision.")
            spans = connection.execute(
                """
                SELECT s.*, ce.evidence_role, ce.context_span_ids_json,
                       COALESCE(dc.text_content,
                         trim(COALESCE(pt.caption || ' ', '') ||
                              COALESCE(pt.linearized_text, ''))) AS source_text
                FROM claim_evidence ce
                JOIN evidence_spans s ON s.span_id = ce.span_id
                LEFT JOIN document_chunks dc
                  ON s.source_locator_kind = 'chunk' AND dc.chunk_id = s.source_locator_id
                LEFT JOIN parsed_tables pt
                  ON s.source_locator_kind = 'table' AND pt.table_id = s.source_locator_id
                WHERE ce.claim_id = ? ORDER BY s.span_id
                """,
                (claim_id,),
            ).fetchall()
            active_index = connection.execute(
                """
                SELECT * FROM index_generations
                WHERE paper_id = ? AND status = 'active'
                ORDER BY activated_at DESC LIMIT 1
                """,
                (source["paper_id"],),
            ).fetchone()
            config_version = connection.execute(
                "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
            ).fetchone()[0]
        reviewed_kind = (proposed_claim_kind or source["claim_kind"]).strip()
        if reviewed_kind not in allowed_kinds:
            raise ReviewError("Choose a supported claim category.")
        if not spans or active_index is None:
            raise ReviewError("The claim lacks active evidence or an active index snapshot.")
        for span in spans:
            if not span["source_text"] or span["quote_text"] not in span["source_text"]:
                raise ReviewError("Stored evidence no longer resolves exactly to its immutable source.")
            try:
                boxes = json.loads(span["bbox_json"])
            except (TypeError, json.JSONDecodeError):
                boxes = []
            if not boxes:
                raise ReviewError("Stored evidence lacks an original-page anchor.")

        now = utc_now()
        corrected_claim_id = new_id("claim")
        correction_id = new_id("correction")
        maintenance_run_id = new_id("run")
        index_generation_id = new_id("index_generation")
        original = self._claim_json(source)
        proposed = {
            "claim_id": corrected_claim_id,
            "predecessor_claim_id": claim_id,
            "claim_kind": reviewed_kind,
            "claim_text": proposed_text,
            "verification_status": "qualified",
            "reviewer": reviewer,
        }
        index_payload, index_path, checksum = self._build_corrected_index(
            active_index=active_index,
            source=source,
            spans=spans,
            corrected_claim_id=corrected_claim_id,
            corrected_text=proposed_text,
            corrected_kind=reviewed_kind,
            maintenance_run_id=maintenance_run_id,
            correction_id=correction_id,
            config_version=config_version,
        )
        try:
            with self.database.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                still_excluded = connection.execute(
                    """
                    SELECT 1 FROM claims c JOIN extractions e ON e.extraction_id = c.extraction_id
                    WHERE c.claim_id = ? AND c.verification_status = 'excluded'
                      AND e.is_current = 1
                      AND NOT EXISTS (
                        SELECT 1 FROM corrections created_revision
                        WHERE json_extract(created_revision.proposed_json, '$.claim_id') = c.claim_id
                      )
                      AND NOT EXISTS (
                        SELECT 1 FROM corrections active_decision
                        JOIN claims reviewed_target
                          ON reviewed_target.claim_id = active_decision.target_id
                        WHERE active_decision.target_type = 'claim'
                          AND reviewed_target.lineage_id = c.lineage_id
                          AND active_decision.status IN ('approved','edited','rejected')
                      )
                    """,
                    (claim_id,),
                ).fetchone()
                if still_excluded is None:
                    raise ReviewError("The claim changed while it was being reviewed; reload it.")
                connection.execute(
                    """
                    INSERT INTO pipeline_runs (
                      run_id, paper_id, document_version_id, run_kind, status,
                      current_step, config_version, started_at, updated_at, finished_at
                    ) VALUES (?, ?, ?, 'maintenance', 'completed', NULL, ?, ?, ?, ?)
                    """,
                    (
                        maintenance_run_id,
                        source["paper_id"],
                        source["document_version_id"],
                        config_version,
                        now,
                        now,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_steps (
                      run_id, step_name, status, attempt, progress_current,
                      progress_total, artifact_manifest_json, started_at, finished_at
                    ) VALUES (?, 'R_manual_review', 'completed', 1, 1, 1, ?, ?, ?)
                    """,
                    (
                        maintenance_run_id,
                        canonical_json(
                            {
                                "correction_id": correction_id,
                                "source_claim_id": claim_id,
                                "corrected_claim_id": corrected_claim_id,
                            }
                        ),
                        now,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO claims (
                      claim_id, lineage_id, predecessor_claim_id, extraction_id, paper_id,
                      claim_kind, claim_text, population, intervention_or_system, outcome,
                      metric, value_json, unit, conditions_json, hedges,
                      verification_status, verified_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, NULL, NULL,
                              NULL, '', 'qualified', ?, ?)
                    """,
                    (
                        corrected_claim_id,
                        source["lineage_id"],
                        claim_id,
                        source["extraction_id"],
                        source["paper_id"],
                        reviewed_kind,
                        proposed_text,
                        now,
                        now,
                    ),
                )
                for span in spans:
                    connection.execute(
                        """
                        INSERT INTO claim_evidence (
                          claim_id, span_id, evidence_role, context_span_ids_json
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (
                            corrected_claim_id,
                            span["span_id"],
                            span["evidence_role"],
                            span["context_span_ids_json"],
                        ),
                    )
                connection.execute(
                    """
                    INSERT INTO verification_results (
                      verification_id, extraction_id, target_type, target_id, attempt,
                      span_id, existence_ok, anchoring_ok, faithfulness_status,
                      context_status, hedge_status, verdict, reason,
                      model_config_version, details_json, created_at
                    ) VALUES (?, ?, 'claim', ?, 1, ?, 1, 1, 'not_checked',
                              'not_checked', 'not_checked', 'qualified', ?, ?, ?, ?)
                    """,
                    (
                        new_id("verification"),
                        source["extraction_id"],
                        corrected_claim_id,
                        spans[0]["span_id"],
                        f"Manual personal review: {review_reason}",
                        source["model_config_version"],
                        canonical_json(
                            {
                                "review_kind": "manual_personal",
                                "reviewer": reviewer,
                                "source_claim_id": claim_id,
                                "correction_id": correction_id,
                            }
                        ),
                        now,
                    ),
                )
                correction_status = (
                    "approved"
                    if proposed_text == source["claim_text"]
                    and reviewed_kind == source["claim_kind"]
                    else "edited"
                )
                connection.execute(
                    """
                    INSERT INTO corrections (
                      correction_id, target_type, target_id, base_extraction_id,
                      original_json, proposed_json, evidence_span_id, source_of_error,
                      flagged_by, reason_tag, status, created_at, decided_at
                    ) VALUES (?, 'claim', ?, ?, ?, ?, ?, 'user', ?,
                              'manual_evidence_review', ?, ?, ?)
                    """,
                    (
                        correction_id,
                        claim_id,
                        source["extraction_id"],
                        canonical_json(original),
                        canonical_json(proposed),
                        spans[0]["span_id"],
                        reviewer,
                        correction_status,
                        now,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO correction_events (
                      event_id, correction_id, action, value_json, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("event"),
                        correction_id,
                        "approved" if correction_status == "approved" else "edited",
                        canonical_json(proposed),
                        review_reason,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pattern_log (
                      pattern_event_id, reason_tag, occurred_at, correction_id, notes
                    ) VALUES (?, 'manual_evidence_review', ?, ?, ?)
                    """,
                    (new_id("pattern"), now, correction_id, review_reason),
                )
                connection.execute(
                    """
                    UPDATE index_generations SET status = 'abandoned'
                    WHERE paper_id = ? AND status = 'active'
                    """,
                    (source["paper_id"],),
                )
                connection.execute(
                    """
                    INSERT INTO index_generations (
                      index_generation_id, run_id, paper_id, document_version_id,
                      extraction_id, index_path, checksum, manifest_json, status,
                      created_at, activated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                    """,
                    (
                        index_generation_id,
                        maintenance_run_id,
                        source["paper_id"],
                        source["document_version_id"],
                        source["extraction_id"],
                        index_path,
                        checksum,
                        canonical_json(
                            {
                                "format": index_payload["format"],
                                "claim_evidence_count": len(index_payload["claims"]),
                                "manual_correction_id": correction_id,
                            }
                        ),
                        now,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO run_artifacts (
                      artifact_id, run_id, artifact_kind, store_kind, artifact_uri,
                      checksum, status, metadata_json, created_at
                    ) VALUES (?, ?, 'derived_run_index', 'index', ?, ?, 'active', ?, ?)
                    """,
                    (
                        new_id("artifact"),
                        maintenance_run_id,
                        index_path,
                        checksum,
                        canonical_json(
                            {
                                "index_generation_id": index_generation_id,
                                "correction_id": correction_id,
                            }
                        ),
                        now,
                    ),
                )
                connection.commit()
        except Exception:
            (self.settings.data_dir.resolve() / index_path).unlink(missing_ok=True)
            raise
        return {
            "status": "qualified",
            "source_claim_id": claim_id,
            "claim_id": corrected_claim_id,
            "correction_id": correction_id,
            "maintenance_run_id": maintenance_run_id,
            "index_generation_id": index_generation_id,
            "paper_id": source["paper_id"],
        }

    def revoke_decision(
        self,
        correction_id: str,
        *,
        reason: str,
        reviewer: str = "local_user",
    ) -> dict[str, object]:
        review_reason = reason.strip()
        if len(review_reason) < 5 or len(review_reason) > 2000:
            raise ReviewError("Record a revocation reason of 5 to 2000 characters.")
        with self.database.connection() as connection:
            decision = connection.execute(
                """
                SELECT correction.*, c.paper_id, c.extraction_id,
                       e.document_version_id
                FROM corrections correction
                JOIN claims c ON c.claim_id = correction.target_id
                JOIN extractions e ON e.extraction_id = c.extraction_id AND e.is_current = 1
                JOIN papers p ON p.paper_id = c.paper_id AND p.status = 'active'
                WHERE correction.correction_id = ?
                  AND correction.target_type = 'claim'
                """,
                (correction_id,),
            ).fetchone()
            if decision is None:
                raise ReviewError("This review decision is not part of the active paper.")
            if decision["status"] not in {"approved", "edited", "rejected"}:
                raise ReviewError("This review decision is already inactive.")
            proposed = json.loads(decision["proposed_json"])
            revised_claim_id = proposed.get("claim_id")
            revised = None
            active_index = None
            config_version = None
            if decision["status"] in {"approved", "edited"}:
                revised = connection.execute(
                    """
                    SELECT claim_id, verification_status FROM claims
                    WHERE claim_id = ? AND predecessor_claim_id = ?
                    """,
                    (revised_claim_id, decision["target_id"]),
                ).fetchone()
                if revised is None or revised["verification_status"] != "qualified":
                    raise ReviewError("The reviewed claim is no longer active and cannot be revoked.")
                active_index = connection.execute(
                    """
                    SELECT * FROM index_generations
                    WHERE paper_id = ? AND status = 'active'
                    ORDER BY activated_at DESC LIMIT 1
                    """,
                    (decision["paper_id"],),
                ).fetchone()
                config_version = connection.execute(
                    "SELECT active_config_version FROM configuration_state WHERE singleton = 1"
                ).fetchone()[0]
        now = utc_now()
        maintenance_run_id = None
        index_generation_id = None
        index_payload = None
        index_path = None
        checksum = None
        if revised is not None:
            if active_index is None or config_version is None:
                raise ReviewError("The active index required for revocation is unavailable.")
            maintenance_run_id = new_id("run")
            index_generation_id = new_id("index_generation")
            index_payload, index_path, checksum = self._build_index_without_claim(
                active_index=active_index,
                claim_id=str(revised_claim_id),
                maintenance_run_id=maintenance_run_id,
                correction_id=correction_id,
                config_version=config_version,
            )
        try:
            with self.database.connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                current = connection.execute(
                    "SELECT status FROM corrections WHERE correction_id = ?",
                    (correction_id,),
                ).fetchone()
                if current is None or current["status"] != decision["status"]:
                    raise ReviewError("The review decision changed; reload the archive.")
                if revised is not None:
                    connection.execute(
                        """
                        UPDATE claims SET verification_status = 'excluded'
                        WHERE claim_id = ? AND verification_status = 'qualified'
                        """,
                        (revised_claim_id,),
                    )
                    if connection.execute("SELECT changes()").fetchone()[0] != 1:
                        raise ReviewError("The reviewed claim changed; reload the archive.")
                connection.execute(
                    """
                    UPDATE corrections SET status = 'reversed', decided_at = ?
                    WHERE correction_id = ?
                    """,
                    (now, correction_id),
                )
                connection.execute(
                    """
                    INSERT INTO correction_events (
                      event_id, correction_id, action, value_json, reason, created_at
                    ) VALUES (?, ?, 'reversed', ?, ?, ?)
                    """,
                    (
                        new_id("event"),
                        correction_id,
                        canonical_json(
                            {
                                "reviewer": reviewer,
                                "revised_claim_id": revised_claim_id,
                                "restored_to_review_queue": True,
                            }
                        ),
                        review_reason,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pattern_log (
                      pattern_event_id, reason_tag, occurred_at, correction_id, notes
                    ) VALUES (?, 'manual_review_revoked', ?, ?, ?)
                    """,
                    (new_id("pattern"), now, correction_id, review_reason),
                )
                if revised is not None:
                    connection.execute(
                        """
                        INSERT INTO pipeline_runs (
                          run_id, paper_id, document_version_id, run_kind, status,
                          current_step, config_version, started_at, updated_at, finished_at
                        ) VALUES (?, ?, ?, 'maintenance', 'completed', NULL, ?, ?, ?, ?)
                        """,
                        (
                            maintenance_run_id,
                            decision["paper_id"],
                            decision["document_version_id"],
                            config_version,
                            now,
                            now,
                            now,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO pipeline_steps (
                          run_id, step_name, status, attempt, progress_current,
                          progress_total, artifact_manifest_json, started_at, finished_at
                        ) VALUES (?, 'R_manual_review', 'completed', 1, 1, 1, ?, ?, ?)
                        """,
                        (
                            maintenance_run_id,
                            canonical_json(
                                {
                                    "correction_id": correction_id,
                                    "revoked_claim_id": revised_claim_id,
                                    "restored_source_claim_id": decision["target_id"],
                                }
                            ),
                            now,
                            now,
                        ),
                    )
                    connection.execute(
                        """
                        UPDATE index_generations SET status = 'abandoned'
                        WHERE paper_id = ? AND status = 'active'
                        """,
                        (decision["paper_id"],),
                    )
                    connection.execute(
                        """
                        INSERT INTO index_generations (
                          index_generation_id, run_id, paper_id, document_version_id,
                          extraction_id, index_path, checksum, manifest_json, status,
                          created_at, activated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                        """,
                        (
                            index_generation_id,
                            maintenance_run_id,
                            decision["paper_id"],
                            decision["document_version_id"],
                            decision["extraction_id"],
                            index_path,
                            checksum,
                            canonical_json(
                                {
                                    "format": index_payload["format"],
                                    "claim_evidence_count": len(index_payload["claims"]),
                                    "revoked_correction_id": correction_id,
                                }
                            ),
                            now,
                            now,
                        ),
                    )
                    connection.execute(
                        """
                        INSERT INTO run_artifacts (
                          artifact_id, run_id, artifact_kind, store_kind, artifact_uri,
                          checksum, status, metadata_json, created_at
                        ) VALUES (?, ?, 'derived_run_index', 'index', ?, ?, 'active', ?, ?)
                        """,
                        (
                            new_id("artifact"),
                            maintenance_run_id,
                            index_path,
                            checksum,
                            canonical_json(
                                {
                                    "index_generation_id": index_generation_id,
                                    "revoked_correction_id": correction_id,
                                }
                            ),
                            now,
                        ),
                    )
                connection.commit()
        except Exception:
            if index_path is not None:
                (self.settings.data_dir.resolve() / index_path).unlink(missing_ok=True)
            raise
        return {
            "status": "reversed",
            "correction_id": correction_id,
            "source_claim_id": decision["target_id"],
            "revoked_claim_id": revised_claim_id,
            "maintenance_run_id": maintenance_run_id,
            "index_generation_id": index_generation_id,
        }

    @staticmethod
    def _concise_verifier_reason(
        reason: str | None,
        *,
        faithfulness: str | None,
        context: str | None,
        hedge: str | None,
    ) -> str:
        normalized = re.sub(r"\s+", " ", (reason or "").strip())
        sentence_matches = list(re.finditer(r".+?[.!?](?=\s|$)", normalized))
        complete = [item.group(0).strip() for item in sentence_matches]
        incomplete_tail = (
            normalized[sentence_matches[-1].end() :].strip()
            if sentence_matches
            else normalized
        )
        if incomplete_tail and re.search(
            r"\b(not|cannot|can't|does not|do not|did not|unsupported|missing|"
            r"insufficient|contradict|unclear|ambiguous|fails?)\b",
            incomplete_tail.casefold(),
        ):
            if "table" in normalized.casefold():
                return (
                    "Automatic verification could not unambiguously map the table values "
                    "to their headers."
                )
            return "Automatic verification reported an unresolved source-support mismatch."
        if complete:
            decisive = [
                sentence
                for sentence in complete
                if re.search(
                    r"\b(however|not|cannot|can't|does not|do not|did not|"
                    r"unsupported|missing|insufficient|contradict|unclear|ambiguous|fails?)\b",
                    sentence.casefold(),
                )
            ]
            selected: list[str] = []
            for sentence in (decisive or complete):
                if selected and len(" ".join([*selected, sentence])) > 360:
                    break
                selected.append(sentence)
                if len(selected) == 2:
                    break
            if selected:
                return " ".join(selected)
        problems = [
            label
            for label, status in (
                ("claim wording", faithfulness),
                ("source context", context),
                ("qualifiers or hedges", hedge),
            )
            if status in {"contradicted", "insufficient_evidence", "missing"}
        ]
        if problems:
            return "Automatic verification could not confirm " + ", ".join(problems) + "."
        return "Automatic verification could not safely confirm the complete claim."

    @staticmethod
    def _claim_json(row: sqlite3.Row) -> dict[str, object]:
        return {
            "claim_id": row["claim_id"],
            "claim_kind": row["claim_kind"],
            "claim_text": row["claim_text"],
            "population": row["population"],
            "intervention_or_system": row["intervention_or_system"],
            "outcome": row["outcome"],
            "metric": row["metric"],
            "value": json.loads(row["value_json"]) if row["value_json"] else None,
            "unit": row["unit"],
            "conditions": json.loads(row["conditions_json"])
            if row["conditions_json"]
            else None,
            "hedges": row["hedges"],
            "verification_status": row["verification_status"],
        }

    def _build_corrected_index(
        self,
        *,
        active_index: sqlite3.Row,
        source: sqlite3.Row,
        spans: list[sqlite3.Row],
        corrected_claim_id: str,
        corrected_text: str,
        corrected_kind: str,
        maintenance_run_id: str,
        correction_id: str,
        config_version: str,
    ) -> tuple[dict[str, object], str, str]:
        data_root = self.settings.data_dir.resolve()
        active_path = (data_root / active_index["index_path"]).resolve()
        if not active_path.is_relative_to(data_root) or not active_path.is_file():
            raise ReviewError("The active derived index cannot be read safely.")
        try:
            payload = json.loads(active_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ReviewError(f"The active derived index is invalid: {exc}") from exc
        payload["run_id"] = maintenance_run_id
        payload["config_version"] = config_version
        payload["manual_review"] = {
            "correction_id": correction_id,
            "source_claim_id": source["claim_id"],
            "corrected_claim_id": corrected_claim_id,
        }
        for span in spans:
            payload["claims"].append(
                {
                    "claim_id": corrected_claim_id,
                    "lineage_id": source["lineage_id"],
                    "claim_kind": corrected_kind,
                    "claim_text": corrected_text,
                    "population": None,
                    "intervention_or_system": None,
                    "outcome": None,
                    "metric": None,
                    "value_json": None,
                    "unit": None,
                    "conditions_json": None,
                    "hedges": "",
                    "verification_status": "qualified",
                    "span_id": span["span_id"],
                    "quote_text": span["quote_text"],
                    "page_start": span["page_start"],
                    "page_end": span["page_end"],
                    "bbox_json": span["bbox_json"],
                    "source_kind": span["source_kind"],
                    "table_cell_json": span["table_cell_json"],
                    "source_locator_kind": span["source_locator_kind"],
                    "source_locator_id": span["source_locator_id"],
                }
            )
        payload["claims"].sort(
            key=lambda item: (str(item["claim_id"]), str(item["span_id"]))
        )
        encoded = canonical_json(payload).encode("utf-8")
        checksum = hashlib.sha256(encoded).hexdigest()
        relative_path = Path("index") / "runs" / f"{maintenance_run_id}.json"
        destination = data_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.tmp")
        temporary.write_bytes(encoded)
        if hashlib.sha256(temporary.read_bytes()).hexdigest() != checksum:
            temporary.unlink(missing_ok=True)
            raise ReviewError("The corrected index failed its checksum verification.")
        os.replace(temporary, destination)
        return payload, relative_path.as_posix(), checksum

    def _build_index_without_claim(
        self,
        *,
        active_index: sqlite3.Row,
        claim_id: str,
        maintenance_run_id: str,
        correction_id: str,
        config_version: str,
    ) -> tuple[dict[str, object], str, str]:
        data_root = self.settings.data_dir.resolve()
        active_path = (data_root / active_index["index_path"]).resolve()
        if not active_path.is_relative_to(data_root) or not active_path.is_file():
            raise ReviewError("The active derived index cannot be read safely.")
        try:
            payload = json.loads(active_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ReviewError(f"The active derived index is invalid: {exc}") from exc
        before = len(payload.get("claims", []))
        payload["claims"] = [
            item for item in payload.get("claims", []) if item.get("claim_id") != claim_id
        ]
        if len(payload["claims"]) == before:
            raise ReviewError("The reviewed claim is missing from the active index.")
        payload["run_id"] = maintenance_run_id
        payload["config_version"] = config_version
        payload["manual_review"] = {
            "correction_id": correction_id,
            "revoked_claim_id": claim_id,
            "action": "reversed",
        }
        payload["claims"].sort(
            key=lambda item: (str(item["claim_id"]), str(item["span_id"]))
        )
        encoded = canonical_json(payload).encode("utf-8")
        checksum = hashlib.sha256(encoded).hexdigest()
        relative_path = Path("index") / "runs" / f"{maintenance_run_id}.json"
        destination = data_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.tmp")
        temporary.write_bytes(encoded)
        if hashlib.sha256(temporary.read_bytes()).hexdigest() != checksum:
            temporary.unlink(missing_ok=True)
            raise ReviewError("The revoked index failed its checksum verification.")
        os.replace(temporary, destination)
        return payload, relative_path.as_posix(), checksum
