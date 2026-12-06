from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.evidence_presentation import EvidencePresentationService
from verified_rag.ids import new_id
from verified_rag.policy import stage_policy_fingerprint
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
                raise ActivationIntegrityFailure("I6 requires a staged extraction")
            parser_grounded = extraction["extraction_mode"] == "parser_grounded"
            evidence_state_rows = connection.execute(
                """
                SELECT verification_state, count(*) AS count
                FROM current_evidence_objects
                WHERE extraction_id = ?
                GROUP BY verification_state
                """,
                (extraction["extraction_id"],),
            ).fetchall()
            evidence_state_counts = {
                str(row["verification_state"]): int(row["count"])
                for row in evidence_state_rows
            }
            if parser_grounded and (
                evidence_state_counts.get("accepted", 0) == 0
                or evidence_state_counts.get("admitted", 0) > 0
            ):
                raise ActivationIntegrityFailure(
                    "Parser-grounded activation requires at least one accepted "
                    "evidence object and no unverified admitted objects."
                )
            with connection:
                EvidencePresentationService().sync_extraction(
                    connection, str(extraction["extraction_id"])
                )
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
            if (
                invalid
                or invalid_attributes
                or unsupported
                or (not parser_grounded and active_claim_count == 0)
            ):
                raise ActivationIntegrityFailure(
                    "Semantic activation requires at least one verified claim; all "
                    "activation modes require no unresolved fields and any verified "
                    "claim must have supporting evidence from the immutable parse."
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
            references = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT reference_id, raw_text, title, doi, authors_json, year,
                           bbox_json, reference_metadata_json
                    FROM parsed_references
                    WHERE parse_id = ? ORDER BY ordinal
                    """,
                    (extraction["parse_id"],),
                )
            ]
            source_candidates = [
                {
                    **dict(row),
                    "structured": json.loads(row["structured_json"]),
                    "authoritative_evidence": False,
                }
                for row in connection.execute(
                    """
                    SELECT sr.source_region_id, sr.region_kind, sr.page_start,
                           sr.page_end, sr.bbox_json, re.structured_json,
                           re.display_text, re.extraction_status,
                           pc.parser_name, pc.parser_version
                    FROM source_regions sr
                    JOIN region_extractions re
                      ON re.source_region_id = sr.source_region_id
                    JOIN parser_components pc
                      ON pc.parser_component_id = re.parser_component_id
                    WHERE sr.parse_id = ? AND re.extraction_status <> 'failed'
                    ORDER BY sr.page_start, sr.region_kind, sr.ordinal,
                             pc.parser_name
                    """,
                    (extraction["parse_id"],),
                )
            ]
            notes = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT note_id, note_kind, text_content, normalized_text,
                           page_start, page_end, bbox_json, structure_json
                    FROM document_notes WHERE parse_id = ? ORDER BY ordinal
                    """,
                    (extraction["parse_id"],),
                )
            ]
            algorithms = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT chunk_id, section, text_content, page_start, page_end,
                           bbox_json, structure_json
                    FROM document_chunks
                    WHERE parse_id = ?
                      AND (
                        lower(coalesce(section, '')) LIKE '%algorithm%'
                        OR lower(text_content) GLOB 'algorithm [0-9]*'
                      )
                    ORDER BY ordinal
                    """,
                    (extraction["parse_id"],),
                )
            ]
            evidence_objects = [
                {
                    **dict(row),
                    "canonical_payload": json.loads(
                        row["canonical_payload_json"]
                    ),
                    "bbox": json.loads(row["bbox_json"]),
                }
                for row in connection.execute(
                    """
                    SELECT evidence_object_id, object_kind,
                           source_locator_kind, source_locator_id,
                           source_region_id, display_text,
                           canonical_payload_json, content_sha256,
                           page_start, page_end, bbox_json,
                           source_authority, verification_state,
                           verification_reason_code, verified_at
                    FROM current_evidence_objects
                    WHERE extraction_id = ?
                    ORDER BY object_kind, page_start, evidence_object_id
                    """,
                    (extraction["extraction_id"],),
                )
            ]
            pending_parser_review_count = connection.execute(
                """
                SELECT count(*) FROM parser_review_items
                WHERE parse_id = ? AND status = 'pending'
                """,
                (extraction["parse_id"],),
            ).fetchone()[0]
            paper_candidates = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT paper_id, title, doi
                    FROM papers
                    WHERE status <> 'tombstoned' AND paper_id <> ?
                    ORDER BY paper_id
                    """,
                    (claim.paper_id,),
                )
            ]

        def normalized_title(value: str | None) -> str:
            return " ".join(
                re.findall(r"\w+", (value or "").casefold(), flags=re.UNICODE)
            )

        retrieval_records: list[dict[str, object]] = []
        seen_claims: set[str] = set()
        for item in claims:
            claim_id = str(item["claim_id"])
            if claim_id not in seen_claims:
                seen_claims.add(claim_id)
                status = str(item["verification_status"])
                retrieval_records.append(
                    {
                        "retrieval_record_id": new_id("retrieval_record"),
                        "record_kind": "verified_claim",
                        "source_id": claim_id,
                        "span_id": item["span_id"],
                        "verification_status": status,
                        "text_content": item["claim_text"],
                        "metadata": {
                            "claim_kind": item["claim_kind"],
                            "evidence_role": "supports",
                            "page_start": item["page_start"],
                            "page_end": item["page_end"],
                        },
                        "rank_weight": 1.0 if status == "verified" else 0.85,
                    }
                )
            if item["source_kind"] == "table" and item["table_cell_json"]:
                cell = json.loads(item["table_cell_json"])
                cell_key = (
                    f"{item['source_locator_id']}:"
                    f"{cell.get('row', 'x')}:{cell.get('column', 'x')}"
                )
                if not any(
                    record["record_kind"] == "table_cell"
                    and record["source_id"] == cell_key
                    for record in retrieval_records
                ):
                    headers = cell.get("headers") or {}
                    if isinstance(headers, dict):
                        header_text = " | ".join(
                            str(value)
                            for values in (
                                headers.get("column_headers", []),
                                headers.get("row_headers", []),
                            )
                            for value in values
                        )
                        caption = str(headers.get("caption") or "")
                    else:
                        header_text = " | ".join(
                            str(value) for value in headers
                        )
                        caption = ""
                    text = " | ".join(
                        value
                        for value in (
                            caption,
                            header_text,
                            str(item["quote_text"]),
                        )
                        if value
                    )
                    retrieval_records.append(
                        {
                            "retrieval_record_id": new_id("retrieval_record"),
                            "record_kind": "table_cell",
                            "source_id": cell_key,
                            "span_id": item["span_id"],
                            "verification_status": item["verification_status"],
                            "text_content": text,
                            "metadata": {
                                "headers": headers,
                                "row": cell.get("row"),
                                "column": cell.get("column"),
                                "page_start": item["page_start"],
                            },
                            "rank_weight": (
                                1.0
                                if item["verification_status"] == "verified"
                                else 0.85
                            ),
                        }
                    )
        for item in attributes:
            status = str(item["verification_status"])
            retrieval_records.append(
                {
                    "retrieval_record_id": new_id("retrieval_record"),
                    "record_kind": "study_attribute",
                    "source_id": item["attribute_id"],
                    "span_id": item["span_id"],
                    "verification_status": status,
                    "text_content": f"{item['name']}: {item['value_json']}",
                    "metadata": {
                        "name": item["name"],
                        "page_start": item["page_start"],
                        "page_end": item["page_end"],
                    },
                    "rank_weight": 1.0 if status == "verified" else 0.85,
                }
            )
        verified_summary = "\n".join(
            f"[{record['verification_status']}] {record['text_content']}"
            for record in retrieval_records
            if record["record_kind"] in {"verified_claim", "study_attribute"}
        )
        if verified_summary:
            retrieval_records.append(
                {
                    "retrieval_record_id": new_id("retrieval_record"),
                    "record_kind": "verified_summary",
                    "source_id": f"verified-summary:{extraction['extraction_id']}",
                    "span_id": None,
                    "verification_status": "verified",
                    "text_content": verified_summary,
                    "metadata": {
                        "deterministic": True,
                        "policy_version": "verified-summary-v1",
                    },
                    "rank_weight": 1.0,
                }
            )
        if extraction["navigation_summary"]:
            retrieval_records.append(
                {
                    "retrieval_record_id": new_id("retrieval_record"),
                    "record_kind": "navigation_summary",
                    "source_id": f"navigation-summary:{extraction['extraction_id']}",
                    "span_id": None,
                    "verification_status": "unverified",
                    "text_content": extraction["navigation_summary"],
                    "metadata": {
                        "deterministic": False,
                        "policy_version": "model-navigation-v1",
                    },
                    "rank_weight": 0.4,
                }
            )

        citation_candidates: list[dict[str, object]] = []
        for reference in references:
            matched = None
            match_reason = None
            for candidate in paper_candidates:
                if (
                    reference["doi"]
                    and candidate["doi"]
                    and str(reference["doi"]).casefold()
                    == str(candidate["doi"]).casefold()
                ):
                    matched = candidate["paper_id"]
                    match_reason = "doi"
                    break
                if (
                    reference["title"]
                    and normalized_title(reference["title"])
                    == normalized_title(candidate["title"])
                ):
                    matched = candidate["paper_id"]
                    match_reason = "title"
                    break
            citation_candidates.append(
                {
                    **reference,
                    "matched_paper_id": matched,
                    "match_reason": match_reason,
                    "status": "matched" if matched else "unresolved",
                }
            )
        manifest = {
            "format": "verified-rag-run-index-v1",
            "run_id": claim.run_id,
            "paper_id": claim.paper_id,
            "document_version_id": claim.document_version_id,
            "extraction_id": extraction["extraction_id"],
            "extraction_mode": extraction["extraction_mode"],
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
            "deterministic_verified_summary": verified_summary or None,
            "retrieval_records": retrieval_records,
            "references": references,
            "typed_source_candidates": source_candidates,
            "evidence_objects": evidence_objects,
            "evidence_object_state_counts": evidence_state_counts,
            "typed_handoffs": {
                "algorithms": algorithms,
                "footnotes_and_notes": notes,
                "references": references,
                "region_candidates": source_candidates,
                "formula_claim_eligible": False,
            },
            "citation_candidates": citation_candidates,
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
        with self.database.connection() as connection:
            activation_policy_fingerprint = stage_policy_fingerprint(
                connection,
                self.settings,
                config_version=claim.config_version,
                stage_name="I6_activate",
                policy_versions={
                    "activation": "atomic-activation-v2",
                    "citation_candidates": "citation-candidate-v1",
                    "retrieval_records": "verified-retrieval-records-v1",
                    "verified_summary": "verified-summary-v1",
                },
            )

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
                "UPDATE retrieval_records SET status = 'inactive' WHERE paper_id = ? AND status = 'active'",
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
                            "extraction_mode": extraction["extraction_mode"],
                            "accepted_evidence_object_count": (
                                evidence_state_counts.get("accepted", 0)
                            ),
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
            skipped_steps = ["I4_link", "I5_adjudicate"]
            for step_name in skipped_steps:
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
            for record in retrieval_records:
                connection.execute(
                    """
                    INSERT INTO retrieval_records (
                      retrieval_record_id, run_id, paper_id, document_version_id,
                      extraction_id, record_kind, source_id, span_id,
                      verification_status, text_content, metadata_json,
                      rank_weight, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                    """,
                    (
                        record["retrieval_record_id"],
                        claim.run_id,
                        claim.paper_id,
                        claim.document_version_id,
                        extraction["extraction_id"],
                        record["record_kind"],
                        record["source_id"],
                        record["span_id"],
                        record["verification_status"],
                        record["text_content"],
                        canonical_json(record["metadata"]),
                        record["rank_weight"],
                        activated_at,
                    ),
                )
            for candidate in citation_candidates:
                connection.execute(
                    """
                    INSERT INTO citation_candidates (
                      citation_candidate_id, run_id, from_paper_id, reference_id,
                      matched_paper_id, raw_text, doi, title, match_reason,
                      status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("citation_candidate"),
                        claim.run_id,
                        claim.paper_id,
                        candidate["reference_id"],
                        candidate["matched_paper_id"],
                        candidate["raw_text"],
                        candidate["doi"],
                        candidate["title"],
                        candidate["match_reason"],
                        candidate["status"],
                        activated_at,
                    ),
                )
            connection.execute(
                """
                INSERT INTO retrieval_refresh_queue (
                  refresh_id, run_id, reason, status, created_at, updated_at
                ) VALUES (?, ?, 'paper_activation', 'pending', ?, ?)
                """,
                (
                    new_id("retrieval_refresh"),
                    claim.run_id,
                    activated_at,
                    activated_at,
                ),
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
                "retrieval_record_count": len(retrieval_records),
                "citation_candidate_count": len(citation_candidates),
                "corpus_refresh_scheduled": True,
                "index_bytes": len(encoded),
                "policy_fingerprint": activation_policy_fingerprint,
                "activation_policy": (
                    "parser-grounded-source-index-v1"
                    if parser_grounded
                    else "verified-subset-with-review-quarantine-v1"
                ),
                "extraction_mode": extraction["extraction_mode"],
                "semantic_enrichment_deferred": parser_grounded,
                "pending_parser_review_count": pending_parser_review_count,
                "evidence_object_state_counts": evidence_state_counts,
            },
            persist=persist,
        )
