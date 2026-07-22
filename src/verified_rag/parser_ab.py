from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from verified_rag.config import Settings, canonical_json
from verified_rag.docling import DoclingClient, DoclingParse, reconcile_tables
from verified_rag.ids import new_id
from verified_rag.isolated_process import IsolationError, run_isolated_python
from verified_rag.parsing import (
    GrobidClient,
    ParsedDocument,
    SpecialistPageSelection,
    select_specialist_pages,
    validate_source_anchors,
)
from verified_rag.worker import StepFailure


PARSER_AB_PROTOCOL = "parser_ab_v1"


class StructureClient(Protocol):
    def parse_pdf(self, pdf_path: Path) -> ParsedDocument: ...


class LayoutClient(Protocol):
    def parse_pdf(
        self,
        pdf_path: Path,
        pages: list[Any],
        selected_pages: list[int],
    ) -> DoclingParse: ...


Probe = Callable[[Path, Settings], int]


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
                settings=settings,
                structure_client=structure,
                layout_client=layout,
                attempt_directory=attempt_directory,
                repetition=repetition,
            )
            attempts.append(attempt)

    metrics = _aggregate(cases)
    report: dict[str, object] = {
        "evaluation_id": evaluation_id,
        "evaluation_kind": PARSER_AB_PROTOCOL,
        "status": (
            "completed"
            if metrics["failed_pairs"] == 0 and metrics["preflight_failures"] == 0
            else "completed_with_failures"
        ),
        "started_at": started_at,
        "completed_at": _utc_now(),
        "report_path": str((run_directory / "report.json").resolve()),
        "protocol": {
            "baseline": "one whole-document GROBID parse",
            "specialist": "the same GROBID parse plus selectively routed Docling",
            "authority": "the raw PDF remains the scoring authority",
            "scope": "parser-level structural comparison; counts are not accuracy scores",
            "database_isolation": "no application SQLite or LanceDB access",
            "repetitions": repetitions,
        },
        "config": _public_config(settings),
        "metrics": metrics,
        "cases": cases,
    }
    (run_directory / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return report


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
        source_details.update(
            {
                "sha256": _sha256(source),
                "byte_count": byte_count,
                "page_count": probe(source, settings),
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
        )
        tei_path = attempt_directory / "document.grobid.tei.xml"
        tei_path.write_bytes(parsed.tei_xml)
        baseline = _baseline_summary(parsed, structure_seconds, routing, tei_path)
    except Exception as exc:  # one failed arm must still produce an auditable report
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
        specialist = layout_client.parse_pdf(source, parsed.pages, routing.pages)
        layout_seconds = time.perf_counter() - layout_started
        if specialist.routed_pages != routing.pages:
            raise ValueError("Docling output pages differ from the routing decision")
        specialist_json = attempt_directory / "document.docling.json"
        specialist_markdown = attempt_directory / "document.machine.md"
        specialist_json.write_bytes(specialist.raw_json)
        specialist_markdown.write_text(specialist.markdown, encoding="utf-8")
        reconciliations = reconcile_tables(parsed.tables, specialist.tables)
        specialist_summary = _specialist_summary(
            specialist,
            layout_seconds,
            structure_seconds,
            specialist_json,
            specialist_markdown,
            reconciliations,
        )
        comparison = _comparison(parsed, specialist, reconciliations)
        status = "completed"
    except Exception as exc:  # retain the successful baseline when Docling fails
        specialist_summary = _failure(exc)
        comparison = {
            "pair_valid": False,
            "reason": "specialist_failed",
            "requires_pdf_review": False,
        }
        status = "failed"

    return {
        "repetition": repetition,
        "status": status,
        "duration_seconds": round(time.perf_counter() - started, 6),
        "baseline": baseline,
        "specialist": specialist_summary,
        "comparison": comparison,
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
        "counts": {
            "pages": len(parsed.pages),
            "chunks": len(parsed.chunks),
            "tables": len(parsed.tables),
            "table_cells": sum(len(table.cells) for table in parsed.tables),
            "formulas": len(parsed.formulas),
            "figures": sum(figure.kind == "figure" for figure in parsed.figures),
            "charts": sum(figure.kind == "chart" for figure in parsed.figures),
            "references": len(parsed.references),
        },
        "candidate_specialist_pages": routing.pages,
        "routing_reasons": routing.reasons,
        "artifacts": {
            "tei_path": str(tei_path.resolve()),
            "tei_sha256": _sha256(tei_path),
        },
    }


def _specialist_summary(
    specialist: DoclingParse,
    layout_seconds: float,
    structure_seconds: float,
    json_path: Path,
    markdown_path: Path,
    reconciliations: Sequence[Any],
) -> dict[str, object]:
    verdicts = Counter(item.verdict for item in reconciliations)
    return {
        "status": "completed",
        "arm": "grobid_plus_selective_docling",
        "parser_version": specialist.parser_version,
        "incremental_duration_seconds": round(layout_seconds, 6),
        "total_duration_seconds": round(structure_seconds + layout_seconds, 6),
        "routed_pages": specialist.routed_pages,
        "counts": {
            "tables": len(specialist.tables),
            "table_cells": sum(len(table.cells) for table in specialist.tables),
            "formulas": len(specialist.formulas),
            "figures": sum(figure.kind == "figure" for figure in specialist.figures),
            "charts": sum(figure.kind == "chart" for figure in specialist.figures),
        },
        "table_reconciliation_verdicts": dict(sorted(verdicts.items())),
        "artifacts": {
            "json_path": str(json_path.resolve()),
            "json_sha256": _sha256(json_path),
            "markdown_path": str(markdown_path.resolve()),
            "markdown_sha256": _sha256(markdown_path),
        },
    }


def _comparison(
    parsed: ParsedDocument,
    specialist: DoclingParse,
    reconciliations: Sequence[Any],
) -> dict[str, object]:
    verdicts = Counter(item.verdict for item in reconciliations)
    return {
        "pair_valid": True,
        "specialist_invoked": True,
        "requires_pdf_review": True,
        "warning": "Positive count deltas are discoveries, not proof of accuracy.",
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
        "specialist_tables_eligible_for_claim_extraction": len(specialist.tables)
        - verdicts["material_conflict"],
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
    return {
        "case_count": len(cases),
        "attempt_count": len(attempts),
        "successful_pairs": successful_pairs,
        "failed_pairs": len(attempts) - successful_pairs,
        "preflight_failures": preflight_failures,
    }


def _probe_pdf(path: Path, settings: Settings) -> int:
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
    return page_count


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


def parser_ab_cli_summary(report: dict[str, object]) -> str:
    return canonical_json(
        {
            "evaluation_id": report["evaluation_id"],
            "status": report["status"],
            "report_path": report["report_path"],
            "metrics": report["metrics"],
        }
    )
