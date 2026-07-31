from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from urllib.parse import quote

ERROR_GUIDES: dict[str, dict[str, object]] = {
    "verification_blocked": {
        "title": "Extracted claims did not pass source verification",
        "summary": (
            "The PDF parsed and the extraction model produced claims, but the verifier "
            "found that one or more claims were not safely supported by their cited text. "
            "The paper was deliberately not activated."
        ),
        "steps": [
            "Review the failed items and verifier reasons below.",
            "Retry extraction with adjusted model or prompt settings when the claims are wrong.",
            "Exclude a field only after confirming it is extraction noise and not useful evidence.",
        ],
    },
    "worker_lease_expired": {
        "title": "A processing step outlasted its worker lease",
        "summary": (
            "The worker could not save a completed checkpoint because its ownership lease "
            "expired. The durable run can be retried without corrupting active evidence."
        ),
        "steps": [
            "Confirm the worker is running.",
            "Retry the run; completed earlier checkpoints are reused where safe.",
            "Check the worker log if the lease expires repeatedly.",
        ],
    },
    "grobid_unavailable": {
        "title": "The PDF parser is unavailable",
        "summary": (
            "The local GROBID service disconnected or did not respond while "
            "loading its models or parsing the PDF. The run was not partially "
            "committed and is safe to retry."
        ),
        "steps": [
            "Open Setup and wait until the full-text parser readiness check passes, not only the basic liveness check.",
            "Retry the same parse from Upload; this reuses the registered PDF and does not create a duplicate paper.",
            "If it disconnects again, inspect Docker for a container restart or memory limit failure.",
        ],
    },
    "grobid_rejected": {
        "title": "The PDF parser rejected the document",
        "summary": "GROBID responded, but it could not produce an acceptable parse.",
        "steps": [
            "Confirm the PDF opens normally and is not encrypted.",
            "Try a text-based copy of the paper rather than a damaged or scan-only PDF.",
        ],
    },
    "docling_unavailable": {
        "title": "The local table and formula parser is unavailable",
        "summary": (
            "Docling did not complete inside its isolated local process. The run was "
            "not partially committed and can be retried from its durable checkpoint."
        ),
        "steps": [
            "Confirm the project layout extra is installed in the worker environment.",
            "Check available memory and the Docling timeout, then retry the run.",
            "Disable Docling to use the GROBID-only fallback if specialist extraction is not required.",
        ],
    },
    "docling_rejected": {
        "title": "The table and formula output failed validation",
        "summary": (
            "Docling completed, but its structured output or page coordinates did not "
            "meet the immutable evidence contract. Nothing from that parse was activated."
        ),
        "steps": [
            "Confirm Docling 2.114.0 is installed through the pinned layout extra.",
            "Try a clean text-based copy of the PDF.",
            "Do not bypass the coordinate or structured-output validation.",
        ],
    },
    "specialist_routing_rejected": {
        "title": "Too many pages require specialist layout processing",
        "summary": (
            "The conservative table, formula, and figure router selected more pages "
            "than the configured local safety limit. The PDF was not partially parsed."
        ),
        "steps": [
            "Inspect whether the PDF is primarily figures, scans, or unusually sparse text.",
            "Raise VRAG_DOCLING_MAX_ROUTED_PAGES only when the laptop has sufficient time and memory.",
            "Disable Docling to use the GROBID-only path when specialist content is not needed.",
        ],
    },
    "source_anchor_failure": {
        "title": "Parsed text could not be anchored to the source pages",
        "summary": "The parser output did not retain enough page-location evidence for verification.",
        "steps": [
            "Try a cleaner text-based PDF.",
            "Inspect the parser output before relaxing any evidence-location requirement.",
        ],
    },
    "extraction_model_unavailable": {
        "title": "The extraction model is unavailable",
        "summary": "The configured local extraction model did not answer successfully.",
        "steps": [
            "Confirm Ollama is running and the configured model is installed.",
            "Check available memory and retry after the model endpoint is responsive.",
        ],
    },
    "extraction_output_rejected": {
        "title": "The extraction response failed its data contract",
        "summary": "The model answered, but its JSON or evidence references were not safe to store.",
        "steps": [
            "Retry once to rule out a malformed generation.",
            "Use a stronger structured-output model or revise the extraction prompt.",
        ],
    },
    "extraction_output_invalid": {
        "title": "One extraction section returned invalid structured output",
        "summary": (
            "The model response for one bounded section could not be validated. Completed "
            "sections were checkpointed and will not be repeated on the automatic retry."
        ),
        "steps": [
            "Allow the automatic section retry to finish.",
            "If the same section repeats, use a stronger extraction model or a smaller section budget.",
            "Do not relax the exact evidence-selection checks.",
        ],
    },
    "verification_model_unavailable": {
        "title": "The verification model is unavailable",
        "summary": "The configured local verification model did not answer successfully.",
        "steps": [
            "Confirm Ollama and the verification model are available.",
            "Check available memory, then retry verification.",
        ],
    },
    "verification_output_rejected": {
        "title": "The verification response failed its data contract",
        "summary": "The verifier answered, but its structured decision was invalid.",
        "steps": [
            "Retry once to rule out a malformed generation.",
            "Use a stronger structured-output verification model if it repeats.",
        ],
    },
    "activation_integrity_failure": {
        "title": "Final evidence integrity checks failed",
        "summary": "The staged paper was not activated because a required provenance invariant failed.",
        "steps": [
            "Inspect the run details and worker log.",
            "Do not bypass the integrity check; repair or re-extract the affected evidence.",
        ],
    },
}

UNKNOWN_ERROR_GUIDE: dict[str, object] = {
    "title": "The run failed with an unrecognized error",
    "summary": "The detailed run record and worker log are the authoritative troubleshooting sources.",
    "steps": [
        "Open the run details and note the stage, error code, and message.",
        "Check the worker log for the matching run identifier.",
    ],
}


def guide_for(error_code: str | None) -> dict[str, object]:
    return dict(ERROR_GUIDES.get(error_code or "", UNKNOWN_ERROR_GUIDE))


def run_diagnostics(
    connection: sqlite3.Connection, run: Mapping[str, object]
) -> dict[str, object]:
    error_code = str(run.get("error_code") or "unknown")
    result = {
        **guide_for(error_code),
        "error_code": error_code,
        "help_url": f"/help?code={quote(error_code)}&run={quote(str(run['run_id']))}",
        "failed_items": [],
    }
    if error_code != "verification_blocked":
        return result
    rows = connection.execute(
        """
        SELECT vr.target_type, vr.target_id, vr.span_id, vr.reason,
               COALESCE(c.claim_text, a.name || ': ' || a.value_json, vr.target_id) AS statement
        FROM verification_results vr
        JOIN extractions e ON e.extraction_id = vr.extraction_id
        LEFT JOIN claims c ON vr.target_type = 'claim' AND c.claim_id = vr.target_id
        LEFT JOIN study_attributes a
          ON vr.target_type = 'study_attribute' AND a.attribute_id = vr.target_id
        WHERE e.run_id = ? AND vr.verdict = 'failed'
          AND vr.attempt = (
            SELECT max(latest.attempt) FROM verification_results latest
            WHERE latest.target_type = vr.target_type AND latest.target_id = vr.target_id
          )
        ORDER BY vr.target_type, vr.target_id
        """,
        (run["run_id"],),
    ).fetchall()
    result["failed_items"] = [dict(row) for row in rows]
    return result
