from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import make_pdf
from verified_rag.cli import build_parser
from verified_rag.docling import DoclingParse, DoclingUnavailable
from verified_rag.parser_ab import parser_ab_cli_summary, run_parser_ab
from verified_rag.parsing import (
    PageSurface,
    ParsedChunk,
    ParsedDocument,
    ParsedFigure,
    ParsedFormula,
    ParsedTable,
    ParsedTableCell,
    SourceBox,
)


BOX = SourceBox(page=1, x=10, y=10, width=100, height=20)


def _document(*, specialist_signal: bool = True) -> ParsedDocument:
    tables = (
        [
            ParsedTable(
                ordinal=0,
                caption="Table 1",
                linearized_text="metric | value\naccuracy | 0.95",
                cells=[
                    ParsedTableCell(row=0, column=0, text="metric", role="column_header"),
                    ParsedTableCell(row=0, column=1, text="value", role="column_header"),
                    ParsedTableCell(row=1, column=0, text="accuracy"),
                    ParsedTableCell(row=1, column=1, text="0.95"),
                ],
                boxes=[BOX],
            )
        ]
        if specialist_signal
        else []
    )
    return ParsedDocument(
        parser_name="grobid",
        parser_version="0.9.0",
        tei_xml=b"<TEI>fixture</TEI>",
        pages=[PageSurface(page=1, width=612, height=792)],
        chunks=[
            ParsedChunk(
                ordinal=0,
                text="Ordinary methods prose.",
                boxes=[BOX],
            )
        ],
        tables=tables,
        references=[],
    )


def _specialist(*, routed_pages: list[int] | None = None) -> DoclingParse:
    table = ParsedTable(
        ordinal=0,
        caption="Table 1",
        linearized_text="metric | value\naccuracy | 0.95",
        cells=[
            ParsedTableCell(row=0, column=0, text="metric", role="column_header"),
            ParsedTableCell(row=0, column=1, text="value", role="column_header"),
            ParsedTableCell(row=1, column=0, text="accuracy"),
            ParsedTableCell(row=1, column=1, text="0.95"),
        ],
        boxes=[BOX],
    )
    return DoclingParse(
        parser_name="docling",
        parser_version="2.114.0",
        raw_json=b'{"parser_name":"docling"}',
        markdown="| metric | value |\n|---|---|\n| accuracy | 0.95 |",
        tables=[table],
        formulas=[ParsedFormula(ordinal=0, latex="p < 0.05", boxes=[BOX])],
        figures=[ParsedFigure(ordinal=0, kind="chart", caption="Figure 1", boxes=[BOX])],
        routed_pages=routed_pages or [1],
    )


class _Structure:
    def __init__(self, document: ParsedDocument | Exception):
        self.document = document
        self.calls = 0

    def parse_pdf(self, _path: Path) -> ParsedDocument:
        self.calls += 1
        if isinstance(self.document, Exception):
            raise self.document
        return self.document


class _Layout:
    def __init__(self, parsed: DoclingParse | Exception):
        self.parsed = parsed
        self.calls: list[list[int]] = []

    def parse_pdf(self, _path: Path, _pages, selected_pages: list[int]) -> DoclingParse:
        self.calls.append(selected_pages)
        if isinstance(self.parsed, Exception):
            raise self.parsed
        return self.parsed


def _pdf(tmp_path: Path) -> Path:
    path = tmp_path / "paper.pdf"
    path.write_bytes(make_pdf())
    return path


def _probe(_path: Path, _settings) -> int:
    return 1


def test_parser_ab_uses_one_structure_parse_per_pair_and_writes_audit_artifacts(
    settings, tmp_path: Path
) -> None:
    structure = _Structure(_document())
    layout = _Layout(_specialist())

    report = run_parser_ab(
        settings,
        [_pdf(tmp_path)],
        output_root=tmp_path / "evaluations",
        repetitions=2,
        structure_client=structure,
        layout_client=layout,
    )

    assert report["status"] == "completed"
    assert report["metrics"] == {
        "case_count": 1,
        "attempt_count": 2,
        "successful_pairs": 2,
        "failed_pairs": 0,
        "preflight_failures": 0,
    }
    assert structure.calls == 2
    assert layout.calls == [[1], [1]]
    attempt = report["cases"][0]["attempts"][0]
    assert attempt["baseline"]["counts"]["tables"] == 1
    assert attempt["specialist"]["counts"] == {
        "tables": 1,
        "table_cells": 4,
        "formulas": 1,
        "figures": 0,
        "charts": 1,
    }
    assert attempt["comparison"]["pair_valid"] is True
    assert attempt["comparison"]["requires_pdf_review"] is True
    assert attempt["comparison"]["material_table_conflicts"] == 0
    report_path = Path(report["report_path"])
    assert json.loads(report_path.read_text(encoding="utf-8"))["evaluation_id"] == report[
        "evaluation_id"
    ]
    assert not list((tmp_path / "evaluations").rglob("app.db"))


def test_parser_ab_records_specialist_failure_without_discarding_baseline(
    settings, tmp_path: Path
) -> None:
    report = run_parser_ab(
        settings,
        [_pdf(tmp_path)],
        output_root=tmp_path / "evaluations",
        structure_client=_Structure(_document()),
        layout_client=_Layout(DoclingUnavailable("layout timed out")),
        probe=_probe,
    )

    attempt = report["cases"][0]["attempts"][0]
    assert report["status"] == "completed_with_failures"
    assert attempt["baseline"]["status"] == "completed"
    assert attempt["specialist"]["error"] == {
        "code": "docling_unavailable",
        "message": "layout timed out",
    }
    assert attempt["comparison"]["pair_valid"] is False


def test_parser_ab_skips_docling_when_router_selects_no_pages(settings, tmp_path: Path) -> None:
    configured = settings.model_copy(
        update={"docling_short_document_full_scan_pages": 0}
    )
    layout = _Layout(_specialist())
    report = run_parser_ab(
        configured,
        [_pdf(tmp_path)],
        output_root=tmp_path / "evaluations",
        structure_client=_Structure(_document(specialist_signal=False)),
        layout_client=layout,
        probe=_probe,
    )

    attempt = report["cases"][0]["attempts"][0]
    assert layout.calls == []
    assert attempt["specialist"]["status"] == "not_needed"
    assert attempt["comparison"]["pair_valid"] is True
    assert attempt["comparison"]["requires_pdf_review"] is False


def test_parser_ab_records_baseline_and_preflight_failures(settings, tmp_path: Path) -> None:
    missing = tmp_path / "missing.pdf"
    failed_structure = _Structure(RuntimeError("structure crash"))
    report = run_parser_ab(
        settings,
        [missing, _pdf(tmp_path)],
        output_root=tmp_path / "evaluations",
        structure_client=failed_structure,
        layout_client=_Layout(_specialist()),
        probe=_probe,
    )

    assert report["metrics"] == {
        "case_count": 2,
        "attempt_count": 1,
        "successful_pairs": 0,
        "failed_pairs": 1,
        "preflight_failures": 1,
    }
    assert report["cases"][0]["error"]["code"] == "pdf_preflight_failed"
    attempt = report["cases"][1]["attempts"][0]
    assert attempt["baseline"]["error"]["code"] == "unexpected_parser_failure"
    assert attempt["specialist"]["status"] == "not_run"


def test_parser_ab_rejects_invalid_invocation_and_cli_exposes_command(
    settings, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="At least one PDF"):
        run_parser_ab(settings, [], output_root=tmp_path)
    with pytest.raises(ValueError, match="between 1 and 10"):
        run_parser_ab(settings, [_pdf(tmp_path)], output_root=tmp_path, repetitions=11)

    args = build_parser().parse_args(
        ["parser-ab", "--pdf", "one.pdf", "two.pdf", "--repetitions", "2"]
    )
    assert args.command == "parser-ab"
    assert args.pdf == [Path("one.pdf"), Path("two.pdf")]
    assert args.repetitions == 2

    summary = json.loads(
        parser_ab_cli_summary(
            {
                "evaluation_id": "er-test",
                "status": "completed",
                "report_path": "report.json",
                "metrics": {"successful_pairs": 1},
            }
        )
    )
    assert summary["metrics"] == {"successful_pairs": 1}
