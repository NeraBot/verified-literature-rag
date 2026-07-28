from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import make_pdf
from test_parsing import VALID_TEI
from verified_rag.cli import build_parser
from verified_rag.docling import (
    DoclingParse,
    DoclingUnavailable,
    parse_docling_envelope,
)
from verified_rag.parser_ab import (
    parser_ab_cli_summary,
    replay_parser_ab,
    run_parser_ab,
)
from verified_rag.parsing import (
    PageSurface,
    ParsedChunk,
    ParsedDocument,
    ParsedFigure,
    ParsedFormula,
    ParsedTable,
    ParsedTableCell,
    SourceBox,
    parse_grobid_tei,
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
        resource_usage={
            "wall_seconds": 0.25,
            "peak_job_memory_bytes": 4096,
            "cpu_user_seconds": 0.1,
        },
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
        "degraded_pairs": 0,
    }
    assert structure.calls == 2
    assert layout.calls == [[1], [1]]
    assert report["compute_metrics"]["comparable_successful_pairs"] == 2
    assert report["compute_metrics"]["routed_page_attempts"] == 2
    assert report["compute_metrics"]["combined_to_grobid_time_multiplier"] > 1
    assert report["compute_metrics"]["peak_isolated_job_memory_bytes"] == 4096
    assert report["compute_metrics"]["isolated_cpu_user_seconds"] == 0.2
    assert report["config"]["docling_execution_profile"] == "auto"
    assert report["config"]["docling_formula_execution_profile"] == "same"
    assert report["config"]["docling_runtime_profile"] == "custom"
    assert report["config"]["docling_cuda_device"] == 0
    assert report["config"]["docling_allow_cpu_fallback"] is True
    assert report["config"]["docling_segment_max_pages"] == 8
    assert report["config"]["docling_worker_batch_max_pages"] == 8
    assert "cuda_available" in report["environment"]["torch"]
    attempt = report["cases"][0]["attempts"][0]
    assert attempt["baseline"]["counts"]["tables"] == 1
    assert attempt["specialist"]["counts"] == {
        "tables": 1,
        "table_cells": 4,
        "formulas": 1,
        "figures": 0,
        "charts": 1,
        "figure_labels": 0,
    }
    assert attempt["comparison"]["pair_valid"] is True
    assert attempt["comparison"]["requires_pdf_review"] is True
    assert attempt["comparison"]["material_table_conflicts"] == 0
    assert attempt["comparison"]["cell_validated_specialist_table_conflicts"] == 0
    assert attempt["comparison"]["specialist_formulas_unverified"] == 1
    assert attempt["comparison"]["effective_selection_policy"] == (
        "review-aware-fusion-v4"
    )
    assert attempt["comparison"]["effective_counts"] == {
        "tables": 1,
        "formulas": 1,
        "figures_and_charts": 1,
    }
    effective = attempt["specialist"]["effective_selection"]
    assert effective["policy_version"] == "review-aware-fusion-v4"
    assert effective["prose_source"] == "grobid"
    assert effective["tables"]["grobid_ordinals"] == []
    assert effective["tables"]["specialist_ordinals"] == [0]
    assert effective["tables"]["grobid_payload_by_specialist"] == {}
    assert effective["tables"]["count"] == 1
    assert effective["tables"]["cell_count"] == 4
    cell_decision = effective["tables"]["cell_reconciliation_by_specialist"]["0"]
    assert cell_decision["structure_ordinal"] == 0
    assert cell_decision["verdict"] == "exact"
    assert cell_decision["recommended_payload"] == "specialist"
    assert cell_decision["structure_validation"]["valid"] is True
    assert cell_decision["specialist_validation"]["valid"] is True
    assert cell_decision["cell_comparison"]["exact_cells"] == 4
    assert cell_decision["numeric_comparison"]["f1"] == 1.0
    assert effective["formulas"]["specialist_ordinals"] == [0]
    assert effective["figures_and_charts"]["specialist_ordinals"] == [0]
    assert effective["withheld_specialist"] == {
        "tables": 0,
        "formulas": 0,
        "figures_and_charts": 0,
    }
    assert len(effective["review_candidates"]) == 1
    review_candidate = effective["review_candidates"][0]
    assert {
        key: review_candidate[key]
        for key in (
            "object_kind",
            "review_dimension",
            "object_key",
            "target_scope",
            "pages",
            "reason_code",
            "severity",
            "queue_disposition",
        )
    } == {
        "object_kind": "formula",
        "review_dimension": "object_detection",
        "object_key": "specialist:0",
        "target_scope": "canonical_object",
        "pages": [1],
        "reason_code": "formula_insufficient",
        "severity": "high",
        "queue_disposition": "active",
    }
    assert review_candidate["evidence"]["risk_signals"] == [
        "parser_disagreement_unaligned_formula",
        "mathematical_operator_present",
    ]
    assert review_candidate["evidence"]["boxes"] == [BOX.model_dump()]
    assert attempt["specialist"]["table_reconciliation"] == {
        "policy_version": "table-cell-v3",
        "specialist_table_count": 1,
        "compared_count": 1,
        "valid_specialist_count": 1,
        "payload_recommendations": {"specialist": 1},
        "mean_numeric_precision": 1.0,
        "mean_numeric_recall": 1.0,
        "mean_numeric_f1": 1.0,
    }
    assert attempt["specialist"]["formula_reconciliation_verdicts"] == {
        "insufficient": 1
    }
    assert attempt["comparison"]["compute_deltas"]["time_multiplier"] > 1
    assert attempt["baseline"]["artifacts"]["tei_bytes"] > 0
    assert attempt["specialist"]["artifacts"]["json_bytes"] > 0
    assert attempt["specialist"]["artifacts"]["markdown_bytes"] > 0
    assert Path(
        attempt["specialist"]["artifacts"]["hybrid_selection_path"]
    ).is_file()
    assert attempt["specialist"]["artifacts"]["hybrid_selection_sha256"]
    assert attempt["specialist"]["compute"]["isolated_process"] == {
        "wall_seconds": 0.25,
        "peak_job_memory_bytes": 4096,
        "cpu_user_seconds": 0.1,
    }
    report_path = Path(report["report_path"])
    assert json.loads(report_path.read_text(encoding="utf-8"))["evaluation_id"] == report[
        "evaluation_id"
    ]
    assert not list((tmp_path / "evaluations").rglob("app.db"))


def test_parser_ab_reports_symbol_verified_formula_metrics(settings, tmp_path: Path) -> None:
    document = _document().model_copy(
        update={
            "formulas": [
                ParsedFormula(ordinal=0, latex="p < 0.05", boxes=[BOX])
            ]
        }
    )

    report = run_parser_ab(
        settings,
        [_pdf(tmp_path)],
        output_root=tmp_path / "evaluations",
        structure_client=_Structure(document),
        layout_client=_Layout(_specialist()),
        probe=_probe,
    )

    attempt = report["cases"][0]["attempts"][0]
    assert attempt["specialist"]["formula_reconciliation_verdicts"] == {
        "exact": 1
    }
    assert attempt["specialist"]["formula_reconciliation"] == {
        "policy_version": "formula-symbol-v4",
        "compared_count": 1,
        "mean_symbol_precision": 1.0,
        "mean_symbol_recall": 1.0,
        "mean_symbol_f1": 1.0,
        "mean_sequence_similarity": 1.0,
    }
    assert attempt["comparison"]["material_formula_conflicts"] == 0
    assert attempt["comparison"]["specialist_formulas_symbol_verified"] == 1
    assert attempt["comparison"]["specialist_formulas_unverified"] == 0
    assert attempt["comparison"]["effective_counts"]["formulas"] == 1
    formula_selection = attempt["specialist"]["effective_selection"]["formulas"]
    assert {
        key: value
        for key, value in formula_selection.items()
        if key != "symbol_reconciliation_by_specialist"
    } == {
        "grobid_ordinals": [],
        "specialist_ordinals": [0],
        "grobid_payload_by_specialist": {},
        "count": 1,
    }
    assert formula_selection["symbol_reconciliation_by_specialist"]["0"][
        "verdict"
    ] == "exact"


def test_parser_ab_reviews_a_routed_math_page_with_no_formula_candidate(
    settings, tmp_path: Path
) -> None:
    document = _document(specialist_signal=False)
    document = document.model_copy(
        update={
            "chunks": [
                document.chunks[0].model_copy(
                    update={"text": "We optimize log(softmax(CW T))."}
                )
            ]
        }
    )
    specialist = replace(
        _specialist(),
        tables=[],
        formulas=[],
        figures=[],
    )

    report = run_parser_ab(
        settings,
        [_pdf(tmp_path)],
        output_root=tmp_path / "evaluations",
        structure_client=_Structure(document),
        layout_client=_Layout(specialist),
        probe=_probe,
    )

    candidates = report["cases"][0]["attempts"][0]["specialist"][
        "effective_selection"
    ]["review_candidates"]
    assert candidates == [
        {
            "object_kind": "formula",
                "review_dimension": "object_detection",
                "object_key": "page:1",
                "target_scope": "missing_object_page",
                "pages": [1],
            "reason_code": "formula_candidate_absent",
            "severity": "high",
            "queue_disposition": "active",
            "evidence": {
                "routing_reasons": [
                    "mathematical_text_region",
                    "short_document_recall_scan",
                ],
                "specialist_formula_count": 0,
            },
        }
    ]


def test_parser_ab_prioritizes_structure_specialist_formula_coverage_gap(
    settings, tmp_path: Path
) -> None:
    document = _document(specialist_signal=False).model_copy(
        update={
            "chunks": [
                ParsedChunk(
                    ordinal=0,
                    text="Equation (1) defines the objective.",
                    boxes=[BOX],
                )
            ],
            "formulas": [
                ParsedFormula(ordinal=0, latex="L = -log(p)", boxes=[BOX]),
            ],
        }
    )
    specialist = replace(
        _specialist(),
        tables=[],
        formulas=[],
        figures=[],
    )

    report = run_parser_ab(
        settings,
        [_pdf(tmp_path)],
        output_root=tmp_path / "evaluations",
        structure_client=_Structure(document),
        layout_client=_Layout(specialist),
        probe=_probe,
    )

    candidates = report["cases"][0]["attempts"][0]["specialist"][
        "effective_selection"
    ]["review_candidates"]
    gap = next(
        item
        for item in candidates
        if item["reason_code"] == "formula_coverage_gap"
    )
    assert gap["queue_disposition"] == "active"
    assert gap["object_key"] == "page:1"
    assert gap["evidence"]["structure_formula_count"] == 1
    assert gap["evidence"]["specialist_formula_count"] == 0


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
    assert report["status"] == "completed_with_degradation"
    assert attempt["baseline"]["status"] == "completed"
    assert attempt["status"] == "completed_degraded"
    assert attempt["specialist"]["error"] == {
        "code": "docling_unavailable",
        "message": "layout timed out",
    }
    assert attempt["specialist"]["status"] == "degraded_to_grobid"
    assert attempt["comparison"]["pair_valid"] is True
    assert attempt["comparison"]["degraded"] is True
    assert attempt["comparison"]["requires_pdf_review"] is True
    assert attempt["comparison"]["effective_counts"]["tables"] == 1
    assert report["metrics"]["degraded_pairs"] == 1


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
        "degraded_pairs": 0,
    }
    assert report["cases"][0]["error"]["code"] == "pdf_preflight_failed"
    attempt = report["cases"][1]["attempts"][0]
    assert attempt["baseline"]["error"]["code"] == "unexpected_parser_failure"
    assert attempt["specialist"]["status"] == "not_run"


def test_parser_ab_replay_verifies_and_reprocesses_immutable_artifacts(
    settings, tmp_path: Path
) -> None:
    document = parse_grobid_tei(VALID_TEI, parser_version="0.9.0")
    envelope = json.dumps(
        {
            "parser_name": "docling",
            "parser_version": "2.114.0",
            "segments": [
                {
                    "page_start": 1,
                    "page_end": 1,
                    "document": {
                        "groups": [],
                        "pictures": [],
                        "texts": [],
                        "tables": [],
                    },
                    "markdown": "",
                }
            ],
        }
    ).encode()
    source = run_parser_ab(
        settings,
        [_pdf(tmp_path)],
        output_root=tmp_path / "source",
        structure_client=_Structure(document),
        layout_client=_Layout(
            parse_docling_envelope(envelope, document.pages)
        ),
        probe=_probe,
    )

    replay = replay_parser_ab(
        settings,
        Path(source["report_path"]),
        output_root=tmp_path / "replay",
    )

    assert replay["evaluation_kind"] == "parser_ab_replay_v1"
    assert replay["status"] == "completed"
    assert replay["source_report"]["sha256"]
    assert replay["compute_metrics"]["parser_inference_reused"] is True
    attempt = replay["cases"][0]["attempts"][0]
    assert attempt["status"] == "completed"
    assert attempt["comparison"]["replay_only"] is True
    assert attempt["replay"]["tei_source_sha256"]
    assert attempt["replay"]["docling_source_sha256"]
    source_attempt = source["cases"][0]["attempts"][0]
    assert (
        attempt["acquisition"]["acquisition_key"]
        == source_attempt["acquisition"]["acquisition_key"]
    )
    assert (
        attempt["acquisition"]["canonical_selection_sha256"]
        == source_attempt["acquisition"]["canonical_selection_sha256"]
    )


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

    score_args = build_parser().parse_args(
        [
            "parser-ab-score",
            "--report",
            "report.json",
            "--annotations",
            "annotations.json",
        ]
    )
    assert score_args.command == "parser-ab-score"
    replay_args = build_parser().parse_args(
        [
            "parser-ab-replay",
            "--source-report",
            "report.json",
            "--output-dir",
            "replay",
        ]
    )
    assert replay_args.command == "parser-ab-replay"
    assert replay_args.source_report == Path("report.json")
    assert score_args.report == Path("report.json")
    assert score_args.annotations == Path("annotations.json")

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
