from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id
from verified_rag.worker import PermanentStepFailure, RunClaim, StepOutcome


class ActivationIntegrityFailure(PermanentStepFailure):
    code = "activation_integrity_failure"


class I6ActivationHandler:
    """Build a derived run snapshot, verify it, then cross the SQLite visibility boundary."""

    def __init__(self, database: Database, settings: Settings):
        self.database = database
        self.settings = settings

    def __call__(self, claim: RunClaim) -> StepOutcome:
        with self.database.connection() as connection:
            extraction = connection.execute(
                """
                SELECT e.*, p.title, p.authors_json, p.doi, p.abstract_text,
                       dp.parser_name, dp.parser_version, dp.page_map_json
                FROM extractions e
                JOIN papers p ON p.paper_id = e.paper_id
                JOIN document_parses dp ON dp.parse_id = e.parse_id
                WHERE e.run_id = ? AND e.paper_id = ? AND e.document_version_id = ?
                """,
                (claim.run_id, claim.paper_id, claim.document_version_id),
            ).fetchone()
            if extraction is None:
                raise ActivationIntegrityFailure("I6 requires a verified staged extraction")
            invalid = connection.execute(
                """
                SELECT count(*) FROM claims
                WHERE extraction_id = ? AND verification_status NOT IN ('verified','qualified','excluded')
                """,
                (extraction["extraction_id"],),
            ).fetchone()[0]
            invalid_attributes = connection.execute(
                """
                SELECT count(*) FROM study_attributes
                WHERE extraction_id = ? AND verification_status NOT IN ('verified','qualified','excluded')
                """,
                (extraction["extraction_id"],),
            ).fetchone()[0]
            active_claim_count = connection.execute(
                """
                SELECT count(*) FROM claims
                WHERE extraction_id = ? AND verification_status IN ('verified','qualified')
                """,
                (extraction["extraction_id"],),
            ).fetchone()[0]
            unsupported = connection.execute(
                """
                SELECT count(*) FROM claims c
                WHERE c.extraction_id = ? AND c.verification_status IN ('verified','qualified')
                  AND NOT EXISTS (
                    SELECT 1 FROM claim_evidence ce
                    JOIN evidence_spans s ON s.span_id = ce.span_id
                    WHERE ce.claim_id = c.claim_id
                      AND ce.evidence_role IN ('supports','qualifies')
                      AND s.parse_id = ?
                  )
                """,
                (extraction["extraction_id"], extraction["parse_id"]),
            ).fetchone()[0]
            if invalid or invalid_attributes or unsupported or active_claim_count == 0:
                raise ActivationIntegrityFailure(
                    "Activation requires at least one verified claim, no unresolved fields, "
                    "and supporting evidence from the extraction's immutable parse."
                )
            chunks = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT chunk_id, section, text_content, page_start, page_end, bbox_json
                    FROM document_chunks WHERE parse_id = ? ORDER BY ordinal
                    """,
                    (extraction["parse_id"],),
                )
            ]
            claims = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT c.claim_id, c.lineage_id, c.claim_kind, c.claim_text,
                           c.population, c.intervention_or_system, c.outcome, c.metric,
                           c.value_json, c.unit, c.conditions_json, c.hedges,
                           c.verification_status, s.span_id, s.quote_text, s.page_start,
                           s.page_end, s.bbox_json, s.source_kind, s.table_cell_json,
                           s.source_locator_kind, s.source_locator_id
                    FROM claims c
                    JOIN claim_evidence ce ON ce.claim_id = c.claim_id
                    JOIN evidence_spans s ON s.span_id = ce.span_id
                    WHERE c.extraction_id = ?
                      AND c.verification_status IN ('verified','qualified')
                    ORDER BY c.claim_id, s.span_id
                    """,
                    (extraction["extraction_id"],),
                )
            ]
            attributes = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT a.attribute_id, a.name, a.value_json, a.verification_status,
                           s.span_id, s.quote_text, s.page_start, s.page_end, s.bbox_json
                    FROM study_attributes a JOIN evidence_spans s ON s.span_id = a.span_id
                    WHERE a.extraction_id = ?
                      AND a.verification_status IN ('verified','qualified')
                    ORDER BY a.name
                    """,
                    (extraction["extraction_id"],),
                )
            ]
        manifest = {
            "format": "verified-rag-run-index-v1",
            "run_id": claim.run_id,
            "paper_id": claim.paper_id,
            "document_version_id": claim.document_version_id,
            "extraction_id": extraction["extraction_id"],
            "parse_id": extraction["parse_id"],
            "config_version": claim.config_version,
            "paper": {
                "title": extraction["title"],
                "authors": json.loads(extraction["authors_json"]),
                "doi": extraction["doi"],
                "abstract": extraction["abstract_text"],
                "navigation_summary": extraction["navigation_summary"],
                "navigation_summary_verified": False,
            },
            "chunks": chunks,
            "claims": claims,
            "study_attributes": attributes,
        }
        encoded = canonical_json(manifest).encode("utf-8")
        checksum = hashlib.sha256(encoded).hexdigest()
        data_root = self.settings.data_dir.resolve()
        index_dir = data_root / "index" / "runs"
        index_dir.mkdir(parents=True, exist_ok=True)
        index_path = index_dir / f"{claim.run_id}.json"
        temporary = index_dir / f".{claim.run_id}.tmp"
        temporary.write_bytes(encoded)
        if hashlib.sha256(temporary.read_bytes()).hexdigest() != checksum:
            temporary.unlink(missing_ok=True)
            raise ActivationIntegrityFailure("The staged derived index failed checksum verification")
        os.replace(temporary, index_path)
        relative_path = index_path.relative_to(data_root).as_posix()
        activated_at = utc_now()
        index_generation_id = new_id("index_generation")

        def persist(connection: sqlite3.Connection) -> None:
            connection.execute(
                "UPDATE extractions SET is_current = 0 WHERE paper_id = ? AND is_current = 1",
                (claim.paper_id,),
            )
            connection.execute(
                "UPDATE index_generations SET status = 'abandoned' WHERE paper_id = ? AND status = 'active'",
                (claim.paper_id,),
            )
            connection.execute(
                "UPDATE document_parses SET status = 'superseded' WHERE paper_id = ? AND status = 'active'",
                (claim.paper_id,),
            )
            connection.execute(
                "UPDATE extractions SET is_current = 1 WHERE extraction_id = ?",
                (extraction["extraction_id"],),
            )
            connection.execute(
                "UPDATE document_parses SET status = 'active' WHERE parse_id = ?",
                (extraction["parse_id"],),
            )
            connection.execute(
                """
                UPDATE document_versions
                SET parse_method = ?, parser_version = ?, page_map_json = ?
                WHERE document_version_id = ?
                """,
                (
                    extraction["parser_name"],
                    extraction["parser_version"],
                    extraction["page_map_json"],
                    claim.document_version_id,
                ),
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
                    claim.run_id,
                    claim.paper_id,
                    claim.document_version_id,
                    extraction["extraction_id"],
                    relative_path,
                    checksum,
                    canonical_json(
                        {
                            "format": manifest["format"],
                            "chunk_count": len(chunks),
                            "claim_evidence_count": len(claims),
                            "attribute_count": len(attributes),
                        }
                    ),
                    activated_at,
                    activated_at,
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
                    claim.run_id,
                    relative_path,
                    checksum,
                    canonical_json({"index_generation_id": index_generation_id}),
                    activated_at,
                ),
            )
            for step_name in ("I4_link", "I5_adjudicate"):
                connection.execute(
                    """
                    INSERT OR IGNORE INTO pipeline_steps (
                      run_id, step_name, status, attempt, progress_current,
                      progress_total, artifact_manifest_json, started_at, finished_at
                    ) VALUES (?, ?, 'skipped', 1, 0, 0, '{}', ?, ?)
                    """,
                    (claim.run_id, step_name, activated_at, activated_at),
                )
            connection.execute(
                """
                UPDATE papers
                SET status = 'active', active_run_id = ?, ingested_at = ?
                WHERE paper_id = ?
                """,
                (claim.run_id, activated_at, claim.paper_id),
            )

        return StepOutcome(
            next_step=None,
            target_status="active",
            artifact_manifest={
                "index_generation_id": index_generation_id,
                "index_path": relative_path,
                "checksum": checksum,
                "claim_count": active_claim_count,
                "chunk_count": len(chunks),
            },
            persist=persist,
        )
