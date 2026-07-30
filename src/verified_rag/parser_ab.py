from __future__ import annotations

import copy
import hashlib
import json
import os
import platform
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from verified_rag.config import Settings, canonical_json
from verified_rag.docling import (
    FORMULA_RECONCILIATION_POLICY,
    RECONCILIATION_POLICY,
    ConditionalHybridSelection,
    DoclingClient,
    DoclingParse,
    apply_specialist_region_routing,
    formula_tokens,
    parse_docling_envelope,
    reconcile_formulas,
    reconcile_tables,
    select_conditional_hybrid,
)
from verified_rag.ids import new_id
from verified_rag.isolated_process import IsolationError, run_isolated_python
from verified_rag.parsing import (
    GrobidClient,
    ParsedDocument,
    SpecialistPageSelection,
    parse_grobid_tei,
    select_specialist_pages,
    validate_source_anchors,
)
from verified_rag.review_routing import (
    grobid_coordinate_review_candidates,
    review_identity_manifest,
)
from verified_rag.worker import StepFailure

PARSER_AB_PROTOCOL = "parser_ab_v2"
PARSER_AB_REPLAY_PROTOCOL = "parser_ab_replay_v1"


class StructureClient(Protocol):
    def parse_pdf(self, pdf_path: Path) -> ParsedDocument: ...


class LayoutClient(Protocol):
    def parse_pdf(
        self,
        pdf_path: Path,
        pages: list[Any],
        selected_pages: list[int],
    ) -> DoclingParse: ...


Probe = Callable[[Path, Settings], int | tuple[int, dict[str, object]]]


def run_parser_ab(
    settings: Settings,
    pdf_paths: Sequence[Path],
    *,
    output_root: Path,
    repetitions: int = 1,
    structure_client: StructureClient | None = None,
    layout_client: LayoutClient | None = None,
    probe: Probe | None = None,
) -> dict[str, object]:
    """Compare one immutable GROBID parse with and without selective Docling.

    The benchmark never opens the application database. Both arms receive the
    exact same GROBID object, so any structural delta is attributable to the
    specialist path rather than a second structure-parser request.
    """
    if not pdf_paths:
        raise ValueError("At least one PDF is required")
    if not 1 <= repetitions <= 10:
        raise ValueError("repetitions must be between 1 and 10")

    structure = structure_client or GrobidClient(settings)
    layout = layout_client or DoclingClient(settings)
    inspect = probe or _probe_pdf
    evaluation_id = new_id("evaluation")
    run_directory = output_root.resolve() / evaluation_id
    run_directory.mkdir(parents=True, exist_ok=False)
    started_at = _utc_now()
    cases: list[dict[str, object]] = []

    for ordinal, supplied_path in enumerate(pdf_paths, start=1):
        source = supplied_path.resolve()
        case = _prepare_case(source, ordinal, settings, inspect)
        cases.append(case)
        if case["status"] != "ready":
            continue
        case_directory = run_directory / str(case["case_id"])
        case_directory.mkdir(parents=True)
        attempts: list[dict[str, object]] = []
        case["attempts"] = attempts
        for repetition in range(1, repetitions + 1):
            attempt_directory = case_directory / f"repeat-{repetition}"
            attempt_directory.mkdir()
            attempt = _run_pair(
                source,
                expected_page_count=int(case["source"]["page_count"]),
                pdf_profile=case["source"].get("pdf_profile", {}),
                settings=settings,
                structure_client=structure,
                layout_client=layout,
                attempt_directory=attempt_directory,
                repetition=repetition,
            )
            attempts.append(attempt)

    metrics = _aggregate(cases)
    compute_metrics = _aggregate_compute(cases)
    report: dict[str, object] = {
        "evaluation_id": evaluation_id,
        "evaluation_kind": PARSER_AB_PROTOCOL,
        "status": (
            "completed"
            if metrics["failed_pairs"] == 0
            and metrics["preflight_failures"] == 0
            and metrics["degraded_pairs"] == 0
            else (
                "completed_with_degradation"
                if metrics["failed_pairs"] == 0
                and metrics["preflight_failures"] == 0
                else "completed_with_failures"
            )
        ),
        "started_at": started_at,
        "completed_at": _utc_now(),
        "report_path": str((run_directory / "report.json").resolve()),
        "protocol": {
            "baseline": "one whole-document GROBID parse",
            "specialist": "the same GROBID parse plus selectively routed Docling",
            "authority": "the raw PDF remains the scoring authority",
            "scope": "parser-level structural comparison; counts are not accuracy scores",
            "formula_verification": (
                "spatially aligned GROBID and Docling formulas are compared with "
                "formatting-insensitive symbol, operator, number, and script metrics"
            ),
            "database_isolation": "no application SQLite or LanceDB access",
            "repetitions": repetitions,
        },
        "config": _public_config(settings),
        "environment": _runtime_environment(),
        "metrics": metrics,
        "compute_metrics": compute_metrics,
        "cases": cases,
    }
    (run_directory / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return report


def replay_parser_ab(
    settings: Settings,
    source_report_path: Path,
    *,
    output_root: Path,
) -> dict[str, object]:
    """Replay immutable parser acquisitions through the current adapters.

    Replay is for deterministic development isolation. It never replaces the
    clean end-to-end acquisition required by a promotion decision.
    """
    source_report_path = source_report_path.resolve()
    source_report = json.loads(source_report_path.read_text(encoding="utf-8"))
    evaluation_id = new_id("evaluation")
    run_directory = output_root.resolve() / evaluation_id
    run_directory.mkdir(parents=True, exist_ok=False)
    started_at = _utc_now()
    cases: list[dict[str, object]] = []
    for source_case in source_report.get("cases", []):
        case = {
            "case_id": source_case["case_id"],
            "status": source_case["status"],
            "source": copy.deepcopy(source_case["source"]),
            "attempts": [],
        }
        cases.append(case)
        source_attempts = source_case.get("attempts", [])
        if case["status"] != "ready" or not source_attempts:
            case["status"] = "replay_source_unavailable"
            continue
        case_directory = run_directory / str(case["case_id"])
        case_directory.mkdir(parents=True)
        attempt_directory = case_directory / "repeat-1"
        attempt_directory.mkdir()
        case["attempts"].append(
            _replay_pair(
                source_attempts[0],
                expected_page_count=int(case["source"]["page_count"]),
                pdf_profile=case["source"].get("pdf_profile", {}),
                settings=settings,
                attempt_directory=attempt_directory,
            )
        )

    metrics = _aggregate(cases)
    compute_metrics = _aggregate_compute(cases)
    report: dict[str, object] = {
        "evaluation_id": evaluation_id,
        "evaluation_kind": PARSER_AB_REPLAY_PROTOCOL,
        "status": (
            "completed"
            if metrics["failed_pairs"] == 0 and metrics["preflight_failures"] == 0
            else "completed_with_failures"
        ),
        "started_at": started_at,
        "completed_at": _utc_now(),
        "report_path": str((run_directory / "report.json").resolve()),
        "source_report": {
            "path": str(source_report_path),
            "sha256": _sha256(source_report_path),
            "evaluation_id": source_report.get("evaluation_id"),
        },
        "protocol": {
            "acquisition": "checksum-verified immutable artifact replay",
            "structure_adapter": "current parse_grobid_tei",
            "specialist_adapter": "current parse_docling_envelope",
            "authority": "the raw PDF remains the scoring authority",
            "promotion_limit": (
                "replay isolates deterministic adapter and fusion changes; "
                "a clean acquisition is still required before promotion"
            ),
            "database_isolation": "no application SQLite or LanceDB access",
            "repetitions": 1,
        },
        "config": _public_config(settings),
        "environment": _runtime_environment(),
        "metrics": metrics,
        "compute_metrics": {
            **compute_metrics,
            "scope": "adapter_and_fusion_replay_only",
            "parser_inference_reused": True,
        },
        "cases": cases,
    }
    (run_directory / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return report


def _replay_pair(
    source_attempt: dict[str, object],
    *,
    expected_page_count: int,
    pdf_profile: dict[str, object],
    settings: Settings,
    attempt_directory: Path,
) -> dict[str, object]:
    started = time.perf_counter()
    try:
        baseline_source = source_attempt["baseline"]
        specialist_source = source_attempt["specialist"]
        tei_source = Path(baseline_source["artifacts"]["tei_path"]).resolve()
        json_source = Path(specialist_source["artifacts"]["json_path"]).resolve()
        _verify_replay_artifact(
            tei_source,
            str(baseline_source["artifacts"]["tei_sha256"]),
        )
        _verify_replay_artifact(
            json_source,
            str(specialist_source["artifacts"]["json_sha256"]),
        )

        structure_started = time.perf_counter()
        parsed = parse_grobid_tei(
            tei_source.read_bytes(),
            parser_version=str(baseline_source["parser_version"]),
            max_bytes=settings.parser_max_output_bytes,
        )
        structure_seconds = time.perf_counter() - structure_started
        validate_source_anchors(parsed, expected_page_count=expected_page_count)
        routing = select_specialist_pages(
            parsed,
            page_count=expected_page_count,
            short_document_full_scan_pages=(
                settings.docling_short_document_full_scan_pages
            ),
            neighbor_pages=settings.docling_neighbor_pages,
            max_routed_pages=settings.docling_max_routed_pages,
            policy_version=settings.docling_routing_policy,
            pdf_profile=pdf_profile,
        )
        tei_path = attempt_directory / "document.grobid.tei.xml"
        tei_path.write_bytes(parsed.tei_xml)
        baseline = _baseline_summary(
            parsed,
            structure_seconds,
            routing,
            tei_path,
        )

        layout_started = time.perf_counter()
        raw_json = json_source.read_bytes()
        specialist = parse_docling_envelope(raw_json, parsed.pages)
        if not set(routing.pages).issubset(specialist.routed_pages):
            raise ValueError(
                "Replay acquisition does not cover every page selected by the "
                "current routing policy"
            )
        specialist = apply_specialist_region_routing(specialist, routing)
        specialist = replace(specialist, routed_pages=routing.pages)
        layout_seconds = time.perf_counter() - layout_started
        specialist_json = attempt_directory / "document.docling.json"
        specialist_markdown = attempt_directory / "document.machine.md"
        specialist_json.write_bytes(raw_json)
        specialist_markdown.write_text(specialist.markdown, encoding="utf-8")
        reconciliations = reconcile_tables(parsed.tables, specialist.tables)
        formula_reconciliations = reconcile_formulas(
            parsed.formulas,
            specialist.formulas,
        )
        selection = select_conditional_hybrid(
            structure_tables=parsed.tables,
            specialist_tables=specialist.tables,
            table_reconciliations=reconciliations,
            structure_formulas=parsed.formulas,
            specialist_formulas=specialist.formulas,
            formula_reconciliations=formula_reconciliations,
            structure_figures=parsed.figures,
            specialist_figures=specialist.figures,
        )
        selection_payload = _conditional_selection_summary(
            parsed,
            specialist,
            selection,
            reconciliations,
            formula_reconciliations,
            routing,
        )
        selection_path = attempt_directory / "document.hybrid-selection.json"
        selection_path.write_text(
            json.dumps(selection_payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        specialist_summary = _specialist_summary(
            specialist,
            layout_seconds,
            structure_seconds,
            specialist_json,
            specialist_markdown,
            reconciliations,
            formula_reconciliations,
        )
        specialist_summary["effective_selection"] = selection_payload
        specialist_summary["artifacts"]["hybrid_selection_path"] = str(
            selection_path.resolve()
        )
        specialist_summary["artifacts"]["hybrid_selection_sha256"] = _sha256(
            selection_path
        )
        comparison = _comparison(
            parsed,
            specialist,
            reconciliations,
            formula_reconciliations,
            selection,
            structure_seconds=structure_seconds,
            layout_seconds=layout_seconds,
        )
        comparison["replay_only"] = True
        acquisition_key = _acquisition_key(
            tei_sha256=_sha256(tei_source),
            docling_sha256=_sha256(json_source),
            parser_version=str(baseline_source["parser_version"]),
            specialist_version=str(
                specialist_source.get("parser_version") or "unknown"
            ),
            routed_pages=routing.pages,
            config=_public_config(settings),
        )
        return {
            "repetition": 1,
            "status": "completed",
            "duration_seconds": round(time.perf_counter() - started, 6),
            "replay": {
                "source_attempt_repetition": source_attempt.get("repetition"),
                "tei_source_sha256": _sha256(tei_source),
                "docling_source_sha256": _sha256(json_source),
                "acquisition_key": acquisition_key,
            },
            "acquisition": {
                "acquisition_key": acquisition_key,
                "tei_sha256": _sha256(tei_source),
                "docling_sha256": _sha256(json_source),
                "canonical_selection_sha256": hashlib.sha256(
                    canonical_json(selection_payload).encode("utf-8")
                ).hexdigest(),
            },
            "baseline": baseline,
            "specialist": specialist_summary,
            "comparison": comparison,
        }
    except Exception as exc:  # noqa: BLE001 - replay must emit an auditable failure
        return {
            "repetition": 1,
            "status": "failed",
            "duration_seconds": round(time.perf_counter() - started, 6),
            "baseline": _failure(exc),
            "specialist": {"status": "not_run", "reason": "replay_failed"},
            "comparison": {"pair_valid": False, "reason": "replay_failed"},
        }


def _verify_replay_artifact(path: Path, expected_sha256: str) -> None:
    if not path.is_file():
        raise ValueError(f"Replay artifact is missing: {path}")
    actual = _sha256(path)
    if actual.casefold() != expected_sha256.casefold():
        raise ValueError(f"Replay artifact checksum mismatch: {path}")


def _prepare_case(
    source: Path,
    ordinal: int,
    settings: Settings,
    probe: Probe,
) -> dict[str, object]:
    source_details: dict[str, object] = {
        "path": str(source),
        "filename": source.name,
    }
    try:
        if not source.is_file():
            raise ValueError("PDF path does not exist or is not a file")
        byte_count = source.stat().st_size
        if byte_count > settings.max_upload_bytes:
            raise ValueError(
                f"PDF exceeds the configured {settings.max_upload_bytes}-byte limit"
            )
        with source.open("rb") as stream:
            header = stream.read(1024)
        if header.find(b"%PDF-") < 0:
            raise ValueError("File does not contain a PDF signature in its header")
        probe_result = probe(source, settings)
        if isinstance(probe_result, tuple):
            page_count, pdf_profile = probe_result
        else:
            page_count, pdf_profile = probe_result, {}
        source_details.update(
            {
                "sha256": _sha256(source),
                "byte_count": byte_count,
                "page_count": page_count,
                "pdf_profile": pdf_profile,
            }
        )
    except (OSError, ValueError, IsolationError) as exc:
        return {
            "case_id": f"case-{ordinal:02d}-{_slug(source.stem)}",
            "status": "preflight_failed",
            "source": source_details,
            "error": {"code": "pdf_preflight_failed", "message": str(exc)},
            "attempts": [],
        }
    digest = str(source_details["sha256"])
    return {
        "case_id": f"case-{ordinal:02d}-{_slug(source.stem)}-{digest[:12]}",
        "status": "ready",
        "source": source_details,
        "attempts": [],
    }


def _run_pair(
    source: Path,
    *,
    expected_page_count: int,
    pdf_profile: dict[str, object],
    settings: Settings,
    structure_client: StructureClient,
    layout_client: LayoutClient,
    attempt_directory: Path,
    repetition: int,
) -> dict[str, object]:
    started = time.perf_counter()
    try:
        structure_started = time.perf_counter()
        parsed = structure_client.parse_pdf(source)
        structure_seconds = time.perf_counter() - structure_started
        validate_source_anchors(parsed, expected_page_count=expected_page_count)
        routing = select_specialist_pages(
            parsed,
            page_count=expected_page_count,
            short_document_full_scan_pages=settings.docling_short_document_full_scan_pages,
            neighbor_pages=settings.docling_neighbor_pages,
            max_routed_pages=settings.docling_max_routed_pages,
            policy_version=settings.docling_routing_policy,
            pdf_profile=pdf_profile,
        )
        tei_path = attempt_directory / "document.grobid.tei.xml"
        tei_path.write_bytes(parsed.tei_xml)
        baseline = _baseline_summary(parsed, structure_seconds, routing, tei_path)
    except Exception as exc:  # noqa: BLE001 - preserve an auditable failed arm
        return {
            "repetition": repetition,
            "status": "failed",
            "duration_seconds": round(time.perf_counter() - started, 6),
            "baseline": _failure(exc),
            "specialist": {"status": "not_run", "reason": "baseline_failed"},
            "comparison": {"pair_valid": False, "reason": "baseline_failed"},
        }

    if not routing.pages:
        return {
            "repetition": repetition,
            "status": "completed",
            "duration_seconds": round(time.perf_counter() - started, 6),
            "baseline": baseline,
            "specialist": {
                "status": "not_needed",
                "reason": "router_selected_no_pages",
                "routed_pages": [],
            },
            "comparison": {
                "pair_valid": True,
                "specialist_invoked": False,
                "requires_pdf_review": False,
            },
        }

    try:
        layout_started = time.perf_counter()
        if isinstance(layout_client, DoclingClient):
            specialist = layout_client.parse_pdf(
                source,
                parsed.pages,
                routing.pages,
                artifact_directory=attempt_directory / "docling-segments",
            )
        else:
            specialist = layout_client.parse_pdf(
                source, parsed.pages, routing.pages
            )
        layout_seconds = time.perf_counter() - layout_started
        if specialist.routed_pages != routing.pages:
            raise ValueError("Docling output pages differ from the routing decision")
        specialist = apply_specialist_region_routing(specialist, routing)
        specialist_json = attempt_directory / "document.docling.json"
        specialist_markdown = attempt_directory / "document.machine.md"
        specialist_json.write_bytes(specialist.raw_json)
        specialist_markdown.write_text(specialist.markdown, encoding="utf-8")
        reconciliations = reconcile_tables(parsed.tables, specialist.tables)
        formula_reconciliations = reconcile_formulas(
            parsed.formulas, specialist.formulas
        )
        selection = select_conditional_hybrid(
            structure_tables=parsed.tables,
            specialist_tables=specialist.tables,
            table_reconciliations=reconciliations,
            structure_formulas=parsed.formulas,
            specialist_formulas=specialist.formulas,
            formula_reconciliations=formula_reconciliations,
            structure_figures=parsed.figures,
            specialist_figures=specialist.figures,
        )
        selection_path = attempt_directory / "document.hybrid-selection.json"
        selection_payload = _conditional_selection_summary(
            parsed,
            specialist,
            selection,
            reconciliations,
            formula_reconciliations,
            routing,
        )
        selection_path.write_text(
            json.dumps(selection_payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        specialist_summary = _specialist_summary(
            specialist,
            layout_seconds,
            structure_seconds,
            specialist_json,
            specialist_markdown,
            reconciliations,
            formula_reconciliations,
        )
        specialist_summary["effective_selection"] = selection_payload
        specialist_summary["artifacts"]["hybrid_selection_path"] = str(
            selection_path.resolve()
        )
        specialist_summary["artifacts"]["hybrid_selection_sha256"] = _sha256(
            selection_path
        )
        comparison = _comparison(
            parsed,
            specialist,
            reconciliations,
            formula_reconciliations,
            selection,
            structure_seconds=structure_seconds,
            layout_seconds=layout_seconds,
        )
        status = "completed"
    except Exception as exc:  # noqa: BLE001 - retain a successful baseline
        selection = ConditionalHybridSelection(
            policy_version="grobid-degraded-fallback-v1",
            grobid_table_ordinals=[table.ordinal for table in parsed.tables],
            specialist_table_ordinals=[],
            grobid_formula_ordinals=[
                formula.ordinal for formula in parsed.formulas
            ],
            specialist_formula_ordinals=[],
            grobid_figure_ordinals=[figure.ordinal for figure in parsed.figures],
            specialist_figure_ordinals=[],
        )
        empty_specialist = DoclingParse(
            parser_name="docling",
            parser_version="unavailable",
            raw_json=b"",
            markdown="",
            tables=[],
            formulas=[],
            figures=[],
            routed_pages=routing.pages,
            item_diagnostics=[
                {
                    "kind": "document",
                    "status": "quarantined",
                    "reason_code": "specialist_degraded_to_grobid",
                    "message": str(exc)[:2000],
                    "pages": routing.pages,
                    "requires_review": True,
                }
            ],
        )
        selection_payload = _conditional_selection_summary(
            parsed,
            empty_specialist,
            selection,
            [],
            [],
            routing,
        )
        selection_payload["degradation"] = {
            "status": "degraded_to_grobid",
            "reason": _failure(exc)["error"],
            "requires_pdf_review": True,
            "routed_pages": routing.pages,
        }
        selection_path = attempt_directory / "document.hybrid-selection.json"
        selection_path.write_text(
            json.dumps(selection_payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        specialist_summary = {
            **_failure(exc),
            "status": "degraded_to_grobid",
            "arm": "grobid_plus_selective_docling",
            "routed_pages": routing.pages,
            "item_diagnostics": empty_specialist.item_diagnostics,
            "effective_selection": selection_payload,
            "artifacts": {
                "hybrid_selection_path": str(selection_path.resolve()),
                "hybrid_selection_sha256": _sha256(selection_path),
            },
        }
        comparison = {
            "pair_valid": True,
            "degraded": True,
            "reason": "specialist_degraded_to_grobid",
            "requires_pdf_review": True,
            "effective_selection_policy": selection.policy_version,
            "effective_counts": {
                "tables": len(selection.grobid_table_ordinals),
                "formulas": len(selection.grobid_formula_ordinals),
                "figures_and_charts": len(selection.grobid_figure_ordinals),
            },
        }
        status = "completed_degraded"

    acquisition = None
    if status == "completed":
        acquisition = {
            "acquisition_key": _acquisition_key(
                tei_sha256=baseline["artifacts"]["tei_sha256"],
                docling_sha256=specialist_summary["artifacts"]["json_sha256"],
                parser_version=parsed.parser_version,
                specialist_version=specialist.parser_version,
                routed_pages=routing.pages,
                config=_public_config(settings),
            ),
            "tei_sha256": baseline["artifacts"]["tei_sha256"],
            "docling_sha256": specialist_summary["artifacts"]["json_sha256"],
            "canonical_selection_sha256": hashlib.sha256(
                canonical_json(selection_payload).encode("utf-8")
            ).hexdigest(),
        }
    return {
        "repetition": repetition,
        "status": status,
        "duration_seconds": round(time.perf_counter() - started, 6),
        "baseline": baseline,
        "specialist": specialist_summary,
        "comparison": comparison,
        "acquisition": acquisition,
    }


def _baseline_summary(
    parsed: ParsedDocument,
    seconds: float,
    routing: SpecialistPageSelection,
    tei_path: Path,
) -> dict[str, object]:
    return {
        "status": "completed",
        "arm": "grobid_only",
        "parser_version": parsed.parser_version,
        "duration_seconds": round(seconds, 6),
        "compute": {
            "wall_seconds": round(seconds, 6),
            "resource_scope": "client_request_wall_time",
            "note": "GROBID container CPU and memory require external service sampling.",
        },
        "counts": {
            "pages": len(parsed.pages),
            "chunks": len(parsed.chunks),
            "tables": len(parsed.tables),
            "table_cells": sum(len(table.cells) for table in parsed.tables),
            "formulas": len(parsed.formulas),
            "figures": sum(figure.kind == "figure" for figure in parsed.figures),
            "charts": sum(figure.kind == "chart" for figure in parsed.figures),
            "references": len(parsed.references),
            "notes": len(parsed.notes),
            "figure_labels": sum(
                len(figure.labels) for figure in parsed.figures
            ),
        },
        "tei_feature_audit": parsed.tei_feature_audit,
        "metadata": parsed.metadata.model_dump(),
        "candidate_specialist_pages": routing.pages,
        "specialist_routing_policy": routing.policy_version,
        "routing_reasons": routing.reasons,
        "routing_allowed_kinds": routing.allowed_kinds,
        "artifacts": {
            "tei_path": str(tei_path.resolve()),
            "tei_sha256": _sha256(tei_path),
            "tei_bytes": tei_path.stat().st_size,
        },
    }


def _specialist_summary(
    specialist: DoclingParse,
    layout_seconds: float,
    structure_seconds: float,
    json_path: Path,
    markdown_path: Path,
    reconciliations: Sequence[Any],
    formula_reconciliations: Sequence[Any],
) -> dict[str, object]:
    verdicts = Counter(item.verdict for item in reconciliations)
    formula_verdicts = Counter(item.verdict for item in formula_reconciliations)
    return {
        "status": "completed",
        "arm": "grobid_plus_selective_docling",
        "parser_version": specialist.parser_version,
        "incremental_duration_seconds": round(layout_seconds, 6),
        "total_duration_seconds": round(structure_seconds + layout_seconds, 6),
        "compute": {
            "incremental_wall_seconds": round(layout_seconds, 6),
            "combined_wall_seconds": round(structure_seconds + layout_seconds, 6),
            "isolated_process": dict(specialist.resource_usage),
        },
        "routed_pages": specialist.routed_pages,
        "routing_filter": specialist.routing_filter,
        "item_diagnostics": specialist.item_diagnostics,
        "formula_relationships": [
            relationship.model_dump()
            for relationship in specialist.formula_relationships
        ],
        "item_diagnostic_counts": dict(
            sorted(
                Counter(
                    str(item.get("status") or "unknown")
                    for item in specialist.item_diagnostics
                ).items()
            )
        ),
        "counts": {
            "tables": len(specialist.tables),
            "table_cells": sum(len(table.cells) for table in specialist.tables),
            "formulas": len(specialist.formulas),
            "figures": sum(figure.kind == "figure" for figure in specialist.figures),
            "charts": sum(figure.kind == "chart" for figure in specialist.figures),
            "figure_labels": sum(
                len(figure.labels) for figure in specialist.figures
            ),
        },
        "table_reconciliation_verdicts": dict(sorted(verdicts.items())),
        "table_reconciliation": _table_reconciliation_summary(
            reconciliations
        ),
        "formula_reconciliation": _formula_reconciliation_summary(
            formula_reconciliations
        ),
        "formula_reconciliation_verdicts": dict(sorted(formula_verdicts.items())),
        "artifacts": {
            "json_path": str(json_path.resolve()),
            "json_sha256": _sha256(json_path),
            "json_bytes": json_path.stat().st_size,
            "markdown_path": str(markdown_path.resolve()),
            "markdown_sha256": _sha256(markdown_path),
            "markdown_bytes": markdown_path.stat().st_size,
        },
    }


def _comparison(
    parsed: ParsedDocument,
    specialist: DoclingParse,
    reconciliations: Sequence[Any],
    formula_reconciliations: Sequence[Any],
    selection: ConditionalHybridSelection,
    *,
    structure_seconds: float,
    layout_seconds: float,
) -> dict[str, object]:
    verdicts = Counter(item.verdict for item in reconciliations)
    formula_verdicts = Counter(item.verdict for item in formula_reconciliations)
    return {
        "pair_valid": True,
        "specialist_invoked": True,
        "requires_pdf_review": True,
        "warning": "Positive count deltas are discoveries, not proof of accuracy.",
        "compute_deltas": {
            "incremental_seconds": round(layout_seconds, 6),
            "combined_seconds": round(structure_seconds + layout_seconds, 6),
            "time_multiplier": round(
                (structure_seconds + layout_seconds) / structure_seconds, 6
            )
            if structure_seconds > 0
            else None,
        },
        "count_deltas": {
            "tables": len(specialist.tables) - len(parsed.tables),
            "table_cells": sum(len(table.cells) for table in specialist.tables)
            - sum(len(table.cells) for table in parsed.tables),
            "formulas": len(specialist.formulas) - len(parsed.formulas),
            "figures": sum(figure.kind == "figure" for figure in specialist.figures)
            - sum(figure.kind == "figure" for figure in parsed.figures),
            "charts": sum(figure.kind == "chart" for figure in specialist.figures)
            - sum(figure.kind == "chart" for figure in parsed.figures),
        },
        "material_table_conflicts": verdicts["material_conflict"],
        "cell_validated_specialist_table_conflicts": sum(
            item.verdict == "material_conflict"
            and item.details.get("recommended_payload") == "specialist"
            for item in reconciliations
        ),
        "specialist_tables_eligible_for_claim_extraction": (
            len(selection.specialist_table_ordinals)
            - len(selection.table_grobid_payload_by_specialist)
        ),
        "material_formula_conflicts": formula_verdicts["material_conflict"],
        "specialist_formulas_symbol_verified": (
            formula_verdicts["exact"] + formula_verdicts["normalized_equivalent"]
        ),
        "specialist_formulas_unverified": formula_verdicts["insufficient"],
        "specialist_items_quarantined": sum(
            item.get("status") == "quarantined"
            for item in specialist.item_diagnostics
        ),
        "specialist_items_recovered": sum(
            item.get("status") == "recovered"
            for item in specialist.item_diagnostics
        ),
        "specialist_formula_relationships_resolved": len(
            specialist.formula_relationships
        ),
        "effective_selection_policy": selection.policy_version,
        "effective_counts": {
            "tables": len(selection.grobid_table_ordinals)
            + len(selection.specialist_table_ordinals),
            "formulas": len(selection.grobid_formula_ordinals)
            + len(selection.specialist_formula_ordinals),
            "figures_and_charts": len(selection.grobid_figure_ordinals)
            + len(selection.specialist_figure_ordinals),
        },
    }


def _conditional_selection_summary(
    parsed: ParsedDocument,
    specialist: DoclingParse,
    selection: ConditionalHybridSelection,
    table_reconciliations: Sequence[Any],
    formula_reconciliations: Sequence[Any],
    routing: SpecialistPageSelection,
) -> dict[str, object]:
    specialist_tables = {
        table.ordinal: table for table in specialist.tables
    }
    grobid_tables = {table.ordinal: table for table in parsed.tables}
    review_candidates = _review_candidate_summary(
        parsed,
        specialist,
        selection,
        table_reconciliations,
        formula_reconciliations,
        routing,
    )
    return {
        "policy_version": selection.policy_version,
        "prose_source": "grobid",
        "tables": {
            "grobid_ordinals": selection.grobid_table_ordinals,
            "specialist_ordinals": selection.specialist_table_ordinals,
            "grobid_payload_by_specialist": {
                str(specialist_ordinal): grobid_ordinal
                for specialist_ordinal, grobid_ordinal in sorted(
                    selection.table_grobid_payload_by_specialist.items()
                )
            },
            "cell_reconciliation_by_specialist": {
                str(item.specialist_ordinal): {
                    "structure_ordinal": item.structure_ordinal,
                    "verdict": item.verdict,
                    "bbox_containment": round(item.overlap, 6),
                    "recommended_payload": item.details.get(
                        "recommended_payload"
                    ),
                    "structure_validation": item.details.get(
                        "structure_validation"
                    ),
                    "specialist_validation": item.details.get(
                        "specialist_validation"
                    ),
                    "cell_comparison": item.details.get("cell_comparison"),
                    "numeric_comparison": item.details.get(
                        "numeric_comparison"
                    ),
                    "absolute_numeric_comparison": item.details.get(
                        "absolute_numeric_comparison"
                    ),
                    "omission_assessment": item.details.get(
                        "omission_assessment"
                    ),
                }
                for item in table_reconciliations
            },
            "count": len(selection.grobid_table_ordinals)
            + len(selection.specialist_table_ordinals),
            "cell_count": sum(
                len(grobid_tables[ordinal].cells)
                for ordinal in selection.grobid_table_ordinals
            )
            + sum(
                len(specialist_tables[ordinal].cells)
                for ordinal in selection.specialist_table_ordinals
            ),
        },
        "formulas": {
            "grobid_ordinals": selection.grobid_formula_ordinals,
            "specialist_ordinals": selection.specialist_formula_ordinals,
            "grobid_payload_by_specialist": {
                str(specialist_ordinal): grobid_ordinal
                for specialist_ordinal, grobid_ordinal in sorted(
                    selection.formula_grobid_payload_by_specialist.items()
                )
            },
            "symbol_reconciliation_by_specialist": {
                str(item.specialist_ordinal): {
                    "structure_ordinal": item.structure_ordinal,
                    "verdict": item.verdict,
                    "bbox_containment": round(item.overlap, 6),
                    "symbol_precision": item.details.get("symbol_precision"),
                    "symbol_recall": item.details.get("symbol_recall"),
                    "symbol_f1": item.details.get("symbol_f1"),
                    "sequence_similarity": item.details.get(
                        "sequence_similarity"
                    ),
                    "recommended_payload": item.details.get(
                        "recommended_payload"
                    ),
                    "payload_reason": item.details.get("payload_reason"),
                    "specialist_source_symbol_f1": item.details.get(
                        "specialist_source_symbol_f1"
                    ),
                    "specialist_source_sequence_similarity": item.details.get(
                        "specialist_source_sequence_similarity"
                    ),
                    "payload_symbol_count_ratio": item.details.get(
                        "payload_symbol_count_ratio"
                    ),
                    "pathological_filler": item.details.get(
                        "pathological_filler"
                    ),
                    "merge_imbalance": item.details.get("merge_imbalance"),
                    "critical_symbol_conflict": item.details.get(
                        "critical_symbol_conflict"
                    ),
                }
                for item in formula_reconciliations
            },
            "count": len(selection.grobid_formula_ordinals)
            + len(selection.specialist_formula_ordinals),
        },
        "figures_and_charts": {
            "grobid_ordinals": selection.grobid_figure_ordinals,
            "specialist_ordinals": selection.specialist_figure_ordinals,
            "grobid_payload_by_specialist": {
                str(specialist_ordinal): grobid_ordinal
                for specialist_ordinal, grobid_ordinal in sorted(
                    selection.figure_grobid_payload_by_specialist.items()
                )
            },
            "count": len(selection.grobid_figure_ordinals)
            + len(selection.specialist_figure_ordinals),
        },
        "withheld_specialist": {
            "tables": len(specialist.tables)
            - len(selection.specialist_table_ordinals),
            "formulas": len(specialist.formulas)
            - len(selection.specialist_formula_ordinals),
            "figures_and_charts": len(specialist.figures)
            - len(selection.specialist_figure_ordinals),
        },
        "withheld_grobid": {
            "tables": len(parsed.tables) - len(selection.grobid_table_ordinals),
            "formulas": len(parsed.formulas)
            - len(selection.grobid_formula_ordinals),
            "figures_and_charts": len(parsed.figures)
            - len(selection.grobid_figure_ordinals),
        },
        "review_identity_manifest": review_identity_manifest(
            review_candidates
        ),
        "review_candidates": review_candidates,
        "formula_relationships": [
            relationship.model_dump()
            for relationship in specialist.formula_relationships
        ],
    }


def _review_candidate_summary(
    structure: ParsedDocument,
    specialist: DoclingParse,
    selection: ConditionalHybridSelection,
    table_reconciliations: Sequence[Any],
    formula_reconciliations: Sequence[Any],
    routing: SpecialistPageSelection,
) -> list[dict[str, object]]:
    """Emit deterministic benchmark counterparts of production review items."""
    candidates = grobid_coordinate_review_candidates(structure)
    formula_ambiguity_pages: set[int] = set()
    visual_ambiguity_pages: set[int] = set()
    tables = {item.ordinal: item for item in specialist.tables}
    formulas = {item.ordinal: item for item in specialist.formulas}
    figures = {item.ordinal: item for item in specialist.figures}
    for relationship in specialist.formula_relationships:
        candidates.append(
            {
                "object_kind": "formula",
                "review_dimension": "object_detection",
                "object_key": relationship.relationship_key,
                "target_scope": "formula_relationship",
                "pages": relationship.pages,
                "reason_code": "formula_split_merge_relationship_resolved",
                "severity": "low",
                "queue_disposition": "telemetry",
                "evidence": relationship.model_dump(),
            }
        )
    for diagnostic in specialist.item_diagnostics:
        if not diagnostic.get("requires_review"):
            continue
        candidates.append(
            {
                "object_kind": str(diagnostic.get("kind") or "document"),
                "review_dimension": "object_detection",
                "object_key": (
                    f"docling-raw:{diagnostic.get('raw_ordinal', 'unknown')}"
                ),
                "target_scope": "specialist_raw_object",
                "pages": sorted(
                    {
                        int(page)
                        for page in diagnostic.get("pages", [])
                        if isinstance(page, int)
                    }
                ),
                "reason_code": str(
                    diagnostic.get("reason_code")
                    or "specialist_item_quarantined"
                ),
                "severity": (
                    "high"
                    if diagnostic.get("status") == "quarantined"
                    else "medium"
                ),
                "queue_disposition": "active",
                "evidence": dict(diagnostic),
            }
        )
    for decision in table_reconciliations:
        assessment = decision.details.get("omission_assessment", {})
        if decision.verdict != "material_conflict" and not assessment.get(
            "review_recommended"
        ):
            continue
        hard_veto = bool(assessment.get("hard_veto"))
        candidates.append(
            {
                "object_kind": "table",
                "review_dimension": "content_fidelity",
                "object_key": f"specialist:{decision.specialist_ordinal}",
                "target_scope": "canonical_object",
                "pages": sorted(
                    {
                        box.page
                        for box in tables[decision.specialist_ordinal].boxes
                    }
                ),
                "reason_code": (
                    "table_material_omission_veto"
                    if hard_veto
                    else "table_soft_omission_or_conflict"
                ),
                "severity": "high" if hard_veto else "medium",
                "queue_disposition": (
                    "active" if hard_veto else "telemetry"
                ),
                "evidence": {
                    "verdict": decision.verdict,
                    "structure_ordinal": decision.structure_ordinal,
                    "selected_payload": decision.details.get(
                        "recommended_payload"
                    ),
                    "bbox_containment": round(decision.overlap, 6),
                    "omission_assessment": assessment,
                    "boxes": [
                        box.model_dump()
                        for box in tables[decision.specialist_ordinal].boxes
                    ],
                },
            }
        )
        if decision.structure_ordinal is not None and decision.overlap < 0.50:
            candidates.append(
                {
                    "object_kind": "table",
                    "review_dimension": "coordinate_fidelity",
                    "object_key": f"specialist:{decision.specialist_ordinal}",
                    "target_scope": "canonical_object",
                    "pages": sorted(
                        {
                            box.page
                            for box in tables[
                                decision.specialist_ordinal
                            ].boxes
                        }
                    ),
                    "reason_code": "table_coordinate_disagreement",
                    "severity": "high",
                    "queue_disposition": "active",
                    "evidence": {
                        "structure_ordinal": decision.structure_ordinal,
                        "bbox_containment": round(decision.overlap, 6),
                        "boxes": [
                            box.model_dump()
                            for box in tables[
                                decision.specialist_ordinal
                            ].boxes
                        ],
                    },
                }
            )
    for decision in formula_reconciliations:
        if decision.verdict not in {"material_conflict", "insufficient"}:
            continue
        formula = formulas[decision.specialist_ordinal]
        formula_risk = _formula_review_risk(formula, decision)
        candidates.append(
            {
                "object_kind": "formula",
                "review_dimension": (
                    "object_detection"
                    if decision.verdict == "insufficient"
                    else "content_fidelity"
                ),
                "object_key": f"specialist:{decision.specialist_ordinal}",
                "target_scope": "canonical_object",
                "pages": sorted(
                    {
                        box.page
                        for box in formula.boxes
                    }
                ),
                "reason_code": f"formula_{decision.verdict}",
                "severity": (
                    formula_risk["severity"]
                ),
                "queue_disposition": "active",
                "evidence": {
                    "verdict": decision.verdict,
                    "structure_ordinal": decision.structure_ordinal,
                    "bbox_containment": round(decision.overlap, 6),
                    "symbol_precision": decision.details.get(
                        "symbol_precision"
                    ),
                    "symbol_recall": decision.details.get("symbol_recall"),
                    "symbol_f1": decision.details.get("symbol_f1"),
                    "operator_f1": decision.details.get("operator_f1"),
                    "number_f1": decision.details.get("number_f1"),
                    "signed_number_f1": decision.details.get(
                        "signed_number_f1"
                    ),
                    "risk_signals": formula_risk["signals"],
                    "boxes": [box.model_dump() for box in formula.boxes],
                },
            }
        )
        symbol_precision = float(
            decision.details.get("symbol_precision") or 0.0
        )
        symbol_recall = float(
            decision.details.get("symbol_recall") or 0.0
        )
        operator_f1 = float(
            decision.details.get("operator_f1") or 0.0
        )
        if (
            decision.verdict == "material_conflict"
            and decision.structure_ordinal is not None
            and (
                abs(symbol_precision - symbol_recall) >= 0.25
                or operator_f1 < 0.50
            )
        ):
            formula_ambiguity_pages.update(box.page for box in formula.boxes)
        if decision.structure_ordinal is not None and decision.overlap < 0.50:
            candidates.append(
                {
                    "object_kind": "formula",
                    "review_dimension": "coordinate_fidelity",
                    "object_key": f"specialist:{decision.specialist_ordinal}",
                    "target_scope": "canonical_object",
                    "pages": sorted({box.page for box in formula.boxes}),
                    "reason_code": "formula_coordinate_disagreement",
                    "severity": "high",
                    "queue_disposition": "active",
                    "evidence": {
                        "structure_ordinal": decision.structure_ordinal,
                        "bbox_containment": round(decision.overlap, 6),
                        "boxes": [
                            box.model_dump() for box in formula.boxes
                        ],
                    },
                }
            )
    for specialist_ordinal, structure_ordinal in sorted(
        selection.figure_grobid_payload_by_specialist.items()
    ):
        figure = figures.get(specialist_ordinal)
        candidates.append(
            {
                "object_kind": figure.kind if figure is not None else "figure",
                "review_dimension": "content_fidelity",
                "object_key": f"specialist:{specialist_ordinal}",
                "target_scope": "canonical_object",
                "pages": (
                    sorted({box.page for box in figure.boxes})
                    if figure is not None
                    else []
                ),
                "reason_code": "figure_payload_fallback",
                "severity": "medium",
                "queue_disposition": "active",
                "evidence": {
                    "selected_payload": "structure",
                    "structure_ordinal": structure_ordinal,
                    "boxes": (
                        [box.model_dump() for box in figure.boxes]
                        if figure is not None
                        else []
                    ),
                },
            }
        )
        if figure is not None:
            visual_ambiguity_pages.update(box.page for box in figure.boxes)
    formula_pages = {
        box.page for formula in specialist.formulas for box in formula.boxes
    }
    visual_pages = {
        box.page for figure in specialist.figures for box in figure.boxes
    }
    structure_formula_counts = Counter(
        box.page
        for formula in structure.formulas
        for box in {box.page: box for box in formula.boxes}.values()
    )
    specialist_formula_counts = Counter(
        box.page
        for formula in specialist.formulas
        for box in {box.page: box for box in formula.boxes}.values()
    )
    structure_visual_counts = Counter(
        box.page
        for figure in structure.figures
        for box in {box.page: box for box in figure.boxes}.values()
    )
    specialist_visual_counts = Counter(
        box.page
        for figure in specialist.figures
        for box in {box.page: box for box in figure.boxes}.values()
    )
    for page in routing.pages:
        reasons = set(routing.reasons.get(page, []))
        allowed = set(routing.allowed_kinds.get(page, []))
        if page in formula_ambiguity_pages:
            candidates.append(
                {
                    "object_kind": "formula",
                    "review_dimension": "object_detection",
                    "object_key": f"page:{page}",
                    "target_scope": "missing_object_page",
                    "pages": [page],
                    "reason_code": "formula_region_ambiguity",
                    "severity": "high",
                    "queue_disposition": "active",
                    "evidence": {
                        "routing_reasons": sorted(reasons),
                        "basis": (
                            "aligned_formula_symbol_or_operator_asymmetry"
                        ),
                    },
                }
            )
        if page in visual_ambiguity_pages:
            candidates.append(
                {
                    "object_kind": "figure",
                    "review_dimension": "object_detection",
                    "object_key": f"page:{page}",
                    "target_scope": "missing_object_page",
                    "pages": [page],
                    "reason_code": "visual_region_ambiguity",
                    "severity": "high",
                    "queue_disposition": "active",
                    "evidence": {
                        "routing_reasons": sorted(reasons),
                        "basis": "specialist_region_with_structure_payload_fallback",
                    },
                }
            )
        formula_coverage_gap = (
            "formula" in allowed
            and structure_formula_counts[page]
            > specialist_formula_counts[page]
        )
        if formula_coverage_gap:
            candidates.append(
                {
                    "object_kind": "formula",
                    "review_dimension": "object_detection",
                    "object_key": f"page:{page}",
                    "target_scope": "missing_object_page",
                    "pages": [page],
                    "reason_code": "formula_coverage_gap",
                    "severity": "high",
                    "queue_disposition": "active",
                    "evidence": {
                        "routing_reasons": sorted(reasons),
                        "structure_formula_count": (
                            structure_formula_counts[page]
                        ),
                        "specialist_formula_count": (
                            specialist_formula_counts[page]
                        ),
                    },
                }
            )
        elif (
            "formula" in allowed
            and page not in formula_pages
            and reasons.intersection(
                {
                    "equation_caption_text_region",
                    "mathematical_text_region",
                    "pdf_scan_likelihood",
                }
            )
        ):
            candidates.append(
                {
                    "object_kind": "formula",
                    "review_dimension": "object_detection",
                    "object_key": f"page:{page}",
                    "target_scope": "missing_object_page",
                    "pages": [page],
                    "reason_code": "formula_candidate_absent",
                    "severity": "high",
                    "queue_disposition": "active",
                    "evidence": {
                        "routing_reasons": sorted(reasons),
                        "specialist_formula_count": 0,
                    },
                }
            )
        visual_coverage_gap = (
            bool(allowed.intersection({"figure", "chart"}))
            and structure_visual_counts[page]
            > specialist_visual_counts[page]
        )
        if visual_coverage_gap:
            candidates.append(
                {
                    "object_kind": "figure",
                    "review_dimension": "object_detection",
                    "object_key": f"page:{page}",
                    "target_scope": "missing_object_page",
                    "pages": [page],
                    "reason_code": "visual_coverage_gap",
                    "severity": "high",
                    "queue_disposition": "active",
                    "evidence": {
                        "routing_reasons": sorted(reasons),
                        "structure_visual_count": (
                            structure_visual_counts[page]
                        ),
                        "specialist_visual_count": (
                            specialist_visual_counts[page]
                        ),
                    },
                }
            )
        elif (
            allowed.intersection({"figure", "chart"})
            and page not in visual_pages
            and reasons.intersection(
                {
                    "figure_caption_text_region",
                    "pdf_image_coverage",
                    "pdf_scan_likelihood",
                }
            )
        ):
            candidates.append(
                {
                    "object_kind": "figure",
                    "review_dimension": "object_detection",
                    "object_key": f"page:{page}",
                    "target_scope": "missing_object_page",
                    "pages": [page],
                    "reason_code": "visual_candidate_absent",
                    "severity": "medium",
                    "queue_disposition": "telemetry",
                    "evidence": {
                        "routing_reasons": sorted(reasons),
                        "specialist_visual_count": 0,
                    },
                }
            )
    return candidates


def _formula_review_risk(
    formula: Any,
    decision: Any,
) -> dict[str, object]:
    """Prioritize formula review using independent semantic risk signals."""
    tokens = formula_tokens(formula)
    operators = {
        token
        for token in tokens
        if token
        in {
            "=",
            "+",
            "-",
            "*",
            "/",
            "^",
            "_",
            "<",
            ">",
            "<=",
            ">=",
            "!=",
            ":=",
            "->",
        }
    }
    signals: list[str] = []
    if decision.structure_ordinal is None:
        signals.append("parser_disagreement_unaligned_formula")
    if formula.equation_label:
        signals.append("equation_label_present")
    if len(tokens) >= 5:
        signals.append("substantive_symbol_sequence")
    if operators:
        signals.append("mathematical_operator_present")
    symbol_f1 = float(decision.details.get("symbol_f1") or 0.0)
    if (
        decision.details.get("signed_number_f1") not in {None, 1}
        and symbol_f1 >= 0.70
    ):
        signals.append("signed_number_conflict")
    if (
        decision.details.get("number_f1") not in {None, 1}
        and symbol_f1 >= 0.70
    ):
        signals.append("numeric_conflict")
    if (
        decision.details.get("operator_f1") not in {None, 1}
        and symbol_f1 >= 0.75
    ):
        signals.append("operator_conflict")
    if decision.verdict == "material_conflict" and any(
        signal in signals
        for signal in (
            "signed_number_conflict",
            "numeric_conflict",
            "operator_conflict",
        )
    ):
        severity = "critical"
    elif decision.verdict == "material_conflict" or len(signals) >= 2:
        severity = "high"
    else:
        severity = "medium"
    return {"severity": severity, "signals": signals}


def _table_reconciliation_summary(
    reconciliations: Sequence[Any],
) -> dict[str, object]:
    recommendations = Counter(
        str(item.details.get("recommended_payload", "unknown"))
        for item in reconciliations
    )
    compared = [
        item
        for item in reconciliations
        if item.structure_ordinal is not None
        and isinstance(item.details.get("numeric_comparison"), dict)
    ]
    valid_specialist = sum(
        bool(item.details.get("specialist_validation", {}).get("valid"))
        for item in reconciliations
    )

    def mean(name: str) -> float | None:
        if not compared:
            return None
        return round(
            sum(
                float(item.details["numeric_comparison"][name])
                for item in compared
            )
            / len(compared),
            6,
        )

    return {
        "policy_version": RECONCILIATION_POLICY,
        "specialist_table_count": len(reconciliations),
        "compared_count": len(compared),
        "valid_specialist_count": valid_specialist,
        "payload_recommendations": dict(sorted(recommendations.items())),
        "mean_numeric_precision": mean("precision"),
        "mean_numeric_recall": mean("recall"),
        "mean_numeric_f1": mean("f1"),
    }


def _formula_reconciliation_summary(
    reconciliations: Sequence[Any],
) -> dict[str, object]:
    compared = [item for item in reconciliations if "symbol_f1" in item.details]
    if not compared:
        return {
            "policy_version": FORMULA_RECONCILIATION_POLICY,
            "compared_count": 0,
            "mean_symbol_precision": None,
            "mean_symbol_recall": None,
            "mean_symbol_f1": None,
            "mean_sequence_similarity": None,
        }

    def mean(name: str) -> float:
        return round(
            sum(float(item.details[name]) for item in compared) / len(compared), 6
        )

    return {
        "policy_version": FORMULA_RECONCILIATION_POLICY,
        "compared_count": len(compared),
        "mean_symbol_precision": mean("symbol_precision"),
        "mean_symbol_recall": mean("symbol_recall"),
        "mean_symbol_f1": mean("symbol_f1"),
        "mean_sequence_similarity": mean("sequence_similarity"),
    }


def _failure(exc: Exception) -> dict[str, object]:
    code = exc.code if isinstance(exc, StepFailure) else "unexpected_parser_failure"
    return {
        "status": "failed",
        "error": {"code": code, "message": str(exc)[:2000]},
    }


def _aggregate(cases: Sequence[dict[str, object]]) -> dict[str, int]:
    preflight_failures = sum(case["status"] != "ready" for case in cases)
    attempts = [
        attempt
        for case in cases
        for attempt in case.get("attempts", [])
        if isinstance(attempt, dict)
    ]
    successful_pairs = sum(
        bool(attempt.get("comparison", {}).get("pair_valid")) for attempt in attempts
    )
    degraded_pairs = sum(
        bool(attempt.get("comparison", {}).get("degraded"))
        for attempt in attempts
    )
    return {
        "case_count": len(cases),
        "attempt_count": len(attempts),
        "successful_pairs": successful_pairs,
        "failed_pairs": len(attempts) - successful_pairs,
        "degraded_pairs": degraded_pairs,
        "preflight_failures": preflight_failures,
    }


def _aggregate_compute(cases: Sequence[dict[str, object]]) -> dict[str, object]:
    attempts = [
        attempt
        for case in cases
        for attempt in case.get("attempts", [])
        if isinstance(attempt, dict)
        and attempt.get("baseline", {}).get("status") == "completed"
    ]
    completed = [
        attempt
        for attempt in attempts
        if attempt.get("specialist", {}).get("status") == "completed"
    ]
    grobid_seconds = sum(
        float(attempt["baseline"]["duration_seconds"]) for attempt in attempts
    )
    docling_seconds = sum(
        float(attempt["specialist"]["incremental_duration_seconds"])
        for attempt in completed
    )
    comparable_grobid_seconds = sum(
        float(attempt["baseline"]["duration_seconds"]) for attempt in completed
    )
    routed_pages = sum(
        len(attempt["specialist"].get("routed_pages", [])) for attempt in completed
    )
    isolated = [
        attempt["specialist"].get("compute", {}).get("isolated_process", {})
        for attempt in completed
    ]
    tei_bytes = sum(
        int(attempt["baseline"].get("artifacts", {}).get("tei_bytes", 0))
        for attempt in attempts
    )
    specialist_bytes = sum(
        int(attempt["specialist"].get("artifacts", {}).get("json_bytes", 0))
        + int(attempt["specialist"].get("artifacts", {}).get("markdown_bytes", 0))
        for attempt in completed
    )
    combined_seconds = comparable_grobid_seconds + docling_seconds
    return {
        "baseline_attempts": len(attempts),
        "comparable_successful_pairs": len(completed),
        "grobid_wall_seconds_all_attempts": round(grobid_seconds, 6),
        "grobid_wall_seconds_comparable_pairs": round(comparable_grobid_seconds, 6),
        "docling_incremental_wall_seconds": round(docling_seconds, 6),
        "combined_wall_seconds": round(combined_seconds, 6),
        "combined_to_grobid_time_multiplier": (
            round(combined_seconds / comparable_grobid_seconds, 6)
            if comparable_grobid_seconds > 0
            else None
        ),
        "routed_page_attempts": routed_pages,
        "docling_seconds_per_routed_page": (
            round(docling_seconds / routed_pages, 6) if routed_pages else None
        ),
        "isolated_cpu_user_seconds": _sum_usage(isolated, "cpu_user_seconds"),
        "isolated_cpu_kernel_seconds": _sum_usage(isolated, "cpu_kernel_seconds"),
        "peak_isolated_process_memory_bytes": _max_usage(
            isolated, "peak_process_memory_bytes"
        ),
        "peak_isolated_job_memory_bytes": _max_usage(
            isolated, "peak_job_memory_bytes"
        ),
        "isolated_read_bytes": _sum_usage(isolated, "read_bytes"),
        "isolated_write_bytes": _sum_usage(isolated, "write_bytes"),
        "grobid_tei_bytes": tei_bytes,
        "docling_artifact_bytes": specialist_bytes,
    }


def _sum_usage(values: Sequence[dict[str, object]], key: str) -> float | int | None:
    present = [value[key] for value in values if isinstance(value.get(key), (int, float))]
    if not present:
        return None
    total = sum(present)
    return round(total, 6) if any(isinstance(value, float) for value in present) else total


def _max_usage(values: Sequence[dict[str, object]], key: str) -> float | int | None:
    present = [value[key] for value in values if isinstance(value.get(key), (int, float))]
    return max(present) if present else None


def _probe_pdf(
    path: Path, settings: Settings
) -> tuple[int, dict[str, object]]:
    result = run_isolated_python(
        Path(__file__).with_name("pdf_probe.py"),
        [str(path), str(settings.max_pdf_pages)],
        timeout_seconds=settings.pdf_probe_timeout_seconds,
        memory_bytes=settings.pdf_probe_memory_mb * 1024 * 1024,
        max_output_bytes=settings.pdf_probe_max_output_bytes,
    )
    try:
        payload = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("PDF preflight returned invalid structured output") from exc
    if result.returncode != 0 or not isinstance(payload, dict) or payload.get("ok") is not True:
        message = payload.get("message") if isinstance(payload, dict) else None
        raise ValueError(str(message or "PDF preflight rejected the document"))
    page_count = payload.get("page_count")
    if not isinstance(page_count, int) or page_count < 1:
        raise ValueError("PDF preflight omitted a valid page count")
    profile = payload.get("pdf_profile")
    if not isinstance(profile, dict):
        raise TypeError("PDF preflight omitted page-level routing signals")
    return page_count, profile


def _acquisition_key(
    *,
    tei_sha256: str,
    docling_sha256: str,
    parser_version: str,
    specialist_version: str,
    routed_pages: list[int],
    config: dict[str, object],
) -> str:
    return hashlib.sha256(
        canonical_json(
            {
                "policy_version": "parser-acquisition-key-v1",
                "tei_sha256": tei_sha256,
                "docling_sha256": docling_sha256,
                "parser_version": parser_version,
                "specialist_version": specialist_version,
                "routed_pages": routed_pages,
                "config": config,
            }
        ).encode("utf-8")
    ).hexdigest()


def _public_config(settings: Settings) -> dict[str, object]:
    return {
        "grobid_url": settings.grobid_url,
        "grobid_timeout_seconds": settings.grobid_timeout_seconds,
        "parser_max_output_bytes": settings.parser_max_output_bytes,
        "docling_timeout_seconds": settings.docling_timeout_seconds,
        "docling_document_timeout_seconds": settings.docling_document_timeout_seconds,
        "docling_memory_mb": settings.docling_memory_mb,
        "docling_max_output_bytes": settings.docling_max_output_bytes,
        "docling_short_document_full_scan_pages": settings.docling_short_document_full_scan_pages,
        "docling_neighbor_pages": settings.docling_neighbor_pages,
        "docling_max_routed_pages": settings.docling_max_routed_pages,
        "docling_routing_policy": settings.docling_routing_policy,
        "docling_runtime_profile": settings.docling_runtime_profile,
        "docling_execution_profile": settings.docling_execution_profile,
        "docling_formula_execution_profile": (
            settings.docling_formula_execution_profile
        ),
        "docling_cuda_device": settings.docling_cuda_device,
        "docling_allow_cpu_fallback": settings.docling_allow_cpu_fallback,
        "docling_segment_max_pages": settings.docling_segment_max_pages,
        "docling_worker_batch_max_pages": (
            settings.docling_worker_batch_max_pages
        ),
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:60] or "paper"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _runtime_environment() -> dict[str, object]:
    environment: dict[str, object] = {
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "logical_cpu_count": os.cpu_count(),
    }
    try:
        import torch

        cuda_available = bool(torch.cuda.is_available())
        environment["torch"] = {
            "version": str(torch.__version__),
            "cuda_build": torch.version.cuda,
            "cuda_available": cuda_available,
            "device_count": torch.cuda.device_count() if cuda_available else 0,
            "device_name": (
                torch.cuda.get_device_name(0) if cuda_available else None
            ),
        }
    except (ImportError, RuntimeError):
        environment["torch"] = {
            "version": None,
            "cuda_build": None,
            "cuda_available": False,
            "device_count": 0,
            "device_name": None,
        }
    return environment


def parser_ab_cli_summary(report: dict[str, object]) -> str:
    return canonical_json(
        {
            "evaluation_id": report["evaluation_id"],
            "status": report["status"],
            "report_path": report["report_path"],
            "metrics": report["metrics"],
        }
    )
