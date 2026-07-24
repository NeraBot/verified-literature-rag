from __future__ import annotations

import json

import pytest

from verified_rag.cli import main
from verified_rag.parser_scoring import (
    CaseAnnotations,
    FalsePositive,
    GoldItem,
    ItemJudgement,
    ParserScoringAnnotations,
    score_parser_ab,
    select_evaluation_cases,
)


SHA = "a" * 64


def _judgement(
    *, detected: bool, exact: bool = False, coordinates: bool = False, grid: bool = False
) -> ItemJudgement:
    if not detected:
        return ItemJudgement(detected=False)
    return ItemJudgement(
        detected=True,
        predicted_pages=[1],
        content_exact=exact,
        coordinates_correct=coordinates,
        checks={"grid_structure": grid},
    )


def _annotations() -> ParserScoringAnnotations:
    return ParserScoringAnnotations(
        evaluation_id="er-test",
        cases=[
            CaseAnnotations(
                case_id="case-01",
                source_sha256=SHA,
                page_count=2,
                gold_items=[
                    GoldItem(
                        item_id="table-1",
                        kind="table",
                        pages=[1],
                        required_checks=["grid_structure"],
                        judgements={
                            "grobid_only": _judgement(
                                detected=True,
                                exact=False,
                                coordinates=True,
                                grid=False,
                            ),
                            "grobid_plus_selective_docling": _judgement(
                                detected=True,
                                exact=True,
                                coordinates=True,
                                grid=True,
                            ),
                        },
                    ),
                    GoldItem(
                        item_id="formula-1",
                        kind="formula",
                        pages=[2],
                        required_checks=["symbols_exact"],
                        judgements={
                            "grobid_only": ItemJudgement(detected=False),
                            "grobid_plus_selective_docling": ItemJudgement(
                                detected=False
                            ),
                        },
                    ),
                ],
                false_positives=[
                    FalsePositive(
                        item_id="grobid-invented-table",
                        arm="grobid_only",
                        kind="table",
                        predicted_pages=[2],
                        reason="No corresponding table exists in the PDF.",
                    )
                ],
            )
        ],
    )


def _report() -> dict[str, object]:
    return {
        "evaluation_id": "er-test",
        "cases": [
            {
                "case_id": "case-01",
                "source": {"sha256": SHA, "page_count": 2},
            }
        ],
    }


def test_scoring_keeps_precision_recall_f1_and_accuracy_separate() -> None:
    score = score_parser_ab(_report(), _annotations())
    grobid = score["cases"][0]["arms"]["grobid_only"]["table"]
    combined = score["cases"][0]["arms"]["grobid_plus_selective_docling"][
        "table"
    ]

    assert grobid["precision"] == 0.5
    assert grobid["recall"] == 1.0
    assert grobid["f1"] == 0.666667
    assert grobid["accuracy"] == 0.5
    assert grobid["object_detection"] == {
        "tp": 1,
        "fp": 1,
        "fn": 0,
        "precision": 0.5,
        "recall": 1.0,
        "f1": 0.666667,
    }
    assert grobid["page_presence"]["tn"] == 0
    assert grobid["content_accuracy"]["accuracy"] == 0.0
    assert grobid["coordinate_accuracy"]["accuracy"] == 1.0
    assert grobid["checks"]["grid_structure"]["accuracy"] == 0.0

    assert combined["precision"] == 1.0
    assert combined["recall"] == 1.0
    assert combined["f1"] == 1.0
    assert combined["accuracy"] == 1.0
    assert combined["content_accuracy"]["accuracy"] == 1.0
    assert combined["checks"]["grid_structure"]["accuracy"] == 1.0
    missed_formula = score["cases"][0]["arms"]["grobid_only"]["formula"]
    assert missed_formula["precision"] == 0.0
    assert missed_formula["recall"] == 0.0
    assert missed_formula["f1"] == 0.0
    assert missed_formula["accuracy"] == 0.5
    assert score["aggregate"]["micro"]["grobid_only"]["table"]["precision"] == 0.5
    assert score["aggregate"]["macro"]["grobid_only"]["table"]["accuracy"] == 0.5
    overall = score["aggregate"]["overall_micro"]["grobid_only"]
    assert overall["object_detection"] == {
        "tp": 1,
        "fp": 1,
        "fn": 1,
        "precision": 0.5,
        "recall": 0.5,
        "f1": 0.5,
    }
    assert score["gold_object_count"] == 2
    errors = score["error_taxonomy"]["aggregate"]["grobid_only"]
    assert errors == {
        "check:grid_structure": 1,
        "content_mismatch": 1,
        "false_positive": 1,
        "missed_object": 1,
    }


def test_scoring_rejects_incomplete_or_mismatched_audit_inputs() -> None:
    annotations = _annotations()
    bad_report = _report()
    bad_report["cases"][0]["source"]["sha256"] = "b" * 64
    with pytest.raises(ValueError, match="checksum mismatch"):
        score_parser_ab(bad_report, annotations)

    with pytest.raises(ValueError, match="both parser-arm"):
        GoldItem(
            item_id="formula-1",
            kind="formula",
            pages=[1],
            judgements={"grobid_only": ItemJudgement(detected=False)},
        )


def test_scoring_reports_normalized_and_graded_content_without_weakening_exact() -> None:
    annotations = _annotations()
    table = annotations.cases[0].gold_items[0]
    table.gold_content = "Bidirec-\ntional model: accuracy 95%."
    table.judgements["grobid_only"].predicted_content = (
        "Bidirectional model: accuracy 94%."
    )
    table.judgements[
        "grobid_plus_selective_docling"
    ].predicted_content = "Bidirectional model: accuracy 95%."

    score = score_parser_ab(_report(), annotations)
    grobid = score["aggregate"]["micro"]["grobid_only"]["table"]
    combined = score["aggregate"]["micro"][
        "grobid_plus_selective_docling"
    ]["table"]

    assert grobid["content_accuracy"]["accuracy"] == 0.0
    assert grobid["content_similarity"]["raw_exact"]["accuracy"] == 0.0
    assert grobid["content_similarity"]["normalized_exact"]["accuracy"] == 0.0
    assert 0.8 < grobid["content_similarity"]["mean_token_f1"] < 1.0
    assert 0.8 < grobid["content_similarity"]["mean_character_accuracy"] < 1.0
    assert combined["content_accuracy"]["accuracy"] == 1.0
    assert combined["content_similarity"]["raw_exact"]["accuracy"] == 0.0
    assert combined["content_similarity"]["normalized_exact"]["accuracy"] == 1.0
    assert combined["content_similarity"]["mean_token_f1"] == 1.0
    assert combined["content_similarity"]["mean_character_accuracy"] == 1.0


def test_undetected_items_cannot_claim_quality_success() -> None:
    with pytest.raises(ValueError, match="undetected item"):
        ItemJudgement(
            detected=False,
            content_exact=True,
        )


def test_parser_score_cli_writes_checksum_bound_report(tmp_path, capsys) -> None:
    report_path = tmp_path / "report.json"
    annotations_path = tmp_path / "annotations.json"
    output_path = tmp_path / "quality" / "score.json"
    report_path.write_text(json.dumps(_report()), encoding="utf-8")
    annotations_path.write_text(_annotations().model_dump_json(), encoding="utf-8")

    main(
        [
            "parser-ab-score",
            "--report",
            str(report_path),
            "--annotations",
            str(annotations_path),
            "--output",
            str(output_path),
            "--case-id",
            "case-01",
            "--label",
            "b4-baseline",
        ]
    )

    written = json.loads(output_path.read_text(encoding="utf-8"))
    summary = json.loads(capsys.readouterr().out)
    assert written["evaluation_id"] == "er-test"
    assert written["inputs"]["report_sha256"]
    assert written["inputs"]["annotations_sha256"]
    assert written["experiment"] == {
        "label": "b4-baseline",
        "selected_case_ids": ["case-01"],
        "case_count": 1,
        "gold_object_count": 2,
        "source_sha256": {"case-01": SHA},
        "parser_config": {},
        "environment": {},
    }
    assert summary["score_path"] == str(output_path.resolve())
    assert summary["micro"]["grobid_only"]["table"]["precision"] == 0.5


def test_case_selection_preserves_requested_order_and_rejects_unknown() -> None:
    report, annotations = select_evaluation_cases(
        _report(), _annotations(), ["case-01", "case-01"]
    )
    assert [case["case_id"] for case in report["cases"]] == ["case-01"]
    assert [case.case_id for case in annotations.cases] == ["case-01"]

    with pytest.raises(ValueError, match="missing_report"):
        select_evaluation_cases(_report(), _annotations(), ["case-missing"])
