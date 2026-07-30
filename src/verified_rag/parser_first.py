from __future__ import annotations

import hashlib
import json
import sqlite3

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.evidence_objects import EvidenceObjectService
from verified_rag.ids import new_id
from verified_rag.worker import PermanentStepFailure, RunClaim, StepHandler, StepOutcome

PARSER_FIRST_EXTRACTION_POLICY = "parser-grounded-source-index-v1"
PARSER_GROUNDED_RECOVERY_POLICY = "parser-grounded-recovery-v1"


class ParserFirstIngestionRejected(PermanentStepFailure):
    code = "parser_first_ingestion_rejected"


class ParserGroundedRecoveryError(ValueError):
    """Raised when a terminal I2 run has no safe immutable parse to reuse."""


class ParserGroundedRecoveryService:
    """Create an idempotent model-free I2 replacement from a completed I1 parse.

    This is intentionally separate from semantic ``re_extraction``. The replacement
    remains a normal ingestion run so :class:`I2ParserFirstHandler` admits immutable
    parser objects without invoking a language model.
    """

    def __init__(self, database: Database) -> None:
        self.database = database

    def recover(self, source_run_id: str) -> dict[str, object]:
        now = utc_now()
        with self.database.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                source = connection.execute(
                    """
                    SELECT paper_id, document_version_id, status, current_step
                    FROM pipeline_runs
                    WHERE run_id = ?
                    """,
                    (source_run_id,),
                ).fetchone()
                if source is None:
                    raise ParserGroundedRecoveryError("Source run not found")
                if (
                    source["status"] not in {"failed", "cancelled"}
                    or source["current_step"] != "I2_extract"
                ):
                    raise ParserGroundedRecoveryError(
                        "Parser-grounded recovery requires a failed or cancelled "
                        "run at I2_extract"
                    )

                parse = connection.execute(
                    """
                    SELECT parse_id
                    FROM document_parses
                    WHERE paper_id = ? AND document_version_id = ?
                      AND status IN ('staged', 'active')
                    ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END,
                             created_at DESC
                    LIMIT 1
                    """,
                    (source["paper_id"], source["document_version_id"]),
                ).fetchone()
                if parse is None:
                    raise ParserGroundedRecoveryError(
                        "No reusable staged or active immutable parse exists"
                    )

                event_details = canonical_json(
                    {
                        "policy_version": PARSER_GROUNDED_RECOVERY_POLICY,
                        "reused_parse_id": parse["parse_id"],
                        "source_run_id": source_run_id,
                    }
                )
                existing = connection.execute(
                    """
                    SELECT r.run_id, r.status, r.current_step, r.config_version
                    FROM pipeline_run_events e
                    JOIN pipeline_runs r ON r.run_id = e.run_id
                    WHERE e.event_type = 'requeued'
                      AND e.details_json = ?
                      AND r.status NOT IN ('failed', 'cancelled')
                    ORDER BY e.created_at DESC
                    LIMIT 1
                    """,
                    (event_details,),
                ).fetchone()
                if existing is not None:
                    connection.commit()
                    return {
                        "run_id": existing["run_id"],
                        "source_run_id": source_run_id,
                        "status": existing["status"],
                        "current_step": existing["current_step"],
                        "config_version": existing["config_version"],
                        "reused_parse_id": parse["parse_id"],
                        "model_request_count": 0,
                        "idempotent_reuse": True,
                    }

                config = connection.execute(
                    """
                    SELECT active_config_version
                    FROM configuration_state
                    WHERE singleton = 1
                    """
                ).fetchone()
                if config is None:
                    raise ParserGroundedRecoveryError(
                        "No active configuration version exists"
                    )
                replacement_run_id = new_id("run")
                connection.execute(
                    """
                    INSERT INTO pipeline_runs (
                      run_id, paper_id, document_version_id, run_kind, status,
                      current_step, config_version, updated_at
                    ) VALUES (?, ?, ?, 'ingestion', 'queued', 'I2_extract', ?, ?)
                    """,
                    (
                        replacement_run_id,
                        source["paper_id"],
                        source["document_version_id"],
                        config["active_config_version"],
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_steps (
                      run_id, step_name, status, attempt, progress_current,
                      progress_total, artifact_manifest_json, started_at, finished_at
                    ) VALUES (?, 'I1_parse', 'skipped', 1, 0, 0, ?, ?, ?)
                    """,
                    (
                        replacement_run_id,
                        json.dumps(
                            {
                                "policy_version": PARSER_GROUNDED_RECOVERY_POLICY,
                                "reused_parse_id": parse["parse_id"],
                                "source_run_id": source_run_id,
                            },
                            sort_keys=True,
                            separators=(",", ":"),
                        ),
                        now,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO pipeline_run_events (
                      event_id, run_id, event_type, from_status, to_status,
                      details_json, created_at
                    ) VALUES (
                      ?, ?, 'requeued', ?, 'queued', ?, ?
                    )
                    """,
                    (
                        new_id("event"),
                        replacement_run_id,
                        source["status"],
                        event_details,
                        now,
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

        return {
            "run_id": replacement_run_id,
            "source_run_id": source_run_id,
            "status": "queued",
            "current_step": "I2_extract",
            "config_version": config["active_config_version"],
            "reused_parse_id": parse["parse_id"],
            "model_request_count": 0,
            "idempotent_reuse": False,
        }


class I2ParserFirstHandler:
    """Promote an immutable I1 parse without re-reading it through a language model.

    Normal ingestion materializes source objects for deterministic I3 fidelity
    checks. Explicit ``re_extraction`` runs retain the legacy semantic path.
    """

    def __init__(
        self,
        database: Database,
        settings: Settings,
        semantic_enrichment: StepHandler,
    ) -> None:
        self.database = database
        self.settings = settings
        self.semantic_enrichment = semantic_enrichment
        self.evidence = EvidenceObjectService(database)

    def __call__(self, claim: RunClaim) -> StepOutcome:
        if claim.run_kind == "re_extraction":
            return self.semantic_enrichment(claim)
        if claim.run_kind != "ingestion":
            raise ParserFirstIngestionRejected(
                f"I2 parser-first ingestion does not support run kind {claim.run_kind!r}."
            )

        with self.database.connection() as connection:
            existing = connection.execute(
                """
                SELECT extraction_id, extraction_mode
                FROM extractions WHERE run_id = ?
                """,
                (claim.run_id,),
            ).fetchone()
            if existing is not None:
                return StepOutcome(
                    next_step="I3_verify",
                    artifact_manifest={
                        "extraction_id": existing["extraction_id"],
                        "extraction_mode": existing["extraction_mode"],
                        "reused": True,
                    },
                )
            parse = connection.execute(
                """
                SELECT parse_id, tei_sha256, page_count
                FROM document_parses
                WHERE paper_id = ? AND document_version_id = ?
                  AND status IN ('staged', 'active')
                ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END,
                         created_at DESC
                LIMIT 1
                """,
                (claim.paper_id, claim.document_version_id),
            ).fetchone()
            if parse is None:
                raise ParserFirstIngestionRejected(
                    "Parser-first I2 requires the run's staged immutable I1 parse."
                )
            counts = connection.execute(
                """
                SELECT
                  (SELECT count(*) FROM document_chunks WHERE parse_id = ?) AS chunks,
                  (SELECT count(*) FROM parsed_tables
                   WHERE parse_id = ? AND extraction_status = 'structured') AS tables,
                  (SELECT count(*) FROM source_regions
                   WHERE parse_id = ? AND region_kind = 'formula') AS formulas,
                  (SELECT count(*) FROM source_regions
                   WHERE parse_id = ? AND region_kind IN ('figure','chart')) AS visuals
                """,
                (
                    parse["parse_id"],
                    parse["parse_id"],
                    parse["parse_id"],
                    parse["parse_id"],
                ),
            ).fetchone()
            if int(counts["chunks"]) == 0:
                raise ParserFirstIngestionRejected(
                    "Parser-first I2 cannot index a parse with no source chunks."
                )
            evidence_candidates = self.evidence.build_candidates(
                connection,
                parse_id=str(parse["parse_id"]),
            )
            if not evidence_candidates:
                raise ParserFirstIngestionRejected(
                    "Parser-first I2 found no indexable immutable source objects."
                )

        extraction_id = new_id("extraction")
        created_at = utc_now()
        source_manifest = {
            "policy_version": PARSER_FIRST_EXTRACTION_POLICY,
            "parse_id": parse["parse_id"],
            "tei_sha256": parse["tei_sha256"],
            "page_count": int(parse["page_count"]),
            "chunk_count": int(counts["chunks"]),
            "table_count": int(counts["tables"]),
            "formula_region_count": int(counts["formulas"]),
            "visual_region_count": int(counts["visuals"]),
            "model_request_count": 0,
            "semantic_enrichment": "deferred",
            "evidence_object_candidate_count": len(evidence_candidates),
        }
        policy_fingerprint = hashlib.sha256(
            canonical_json(source_manifest).encode("utf-8")
        ).hexdigest()

        def persist(connection: sqlite3.Connection) -> None:
            connection.execute(
                """
                INSERT INTO extractions (
                  extraction_id, paper_id, document_version_id, run_id,
                  prompt_version, model_config_version, navigation_summary,
                  is_current, created_at, parse_id, extraction_mode
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, 0, ?, ?, 'parser_grounded')
                """,
                (
                    extraction_id,
                    claim.paper_id,
                    claim.document_version_id,
                    claim.run_id,
                    PARSER_FIRST_EXTRACTION_POLICY,
                    claim.config_version,
                    created_at,
                    parse["parse_id"],
                ),
            )
            self.evidence.admit(
                connection,
                claim=claim,
                extraction_id=extraction_id,
                candidates=evidence_candidates,
                created_at=created_at,
            )

        return StepOutcome(
            next_step="I3_verify",
            target_status="queued",
            artifact_manifest={
                "extraction_id": extraction_id,
                "extraction_mode": "parser_grounded",
                "parse_id": parse["parse_id"],
                "source_manifest": source_manifest,
                "policy_fingerprint": policy_fingerprint,
                "model_request_count": 0,
                "semantic_enrichment_deferred": True,
            },
            persist=persist,
        )
