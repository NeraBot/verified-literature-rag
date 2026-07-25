from verified_rag.operational_quality import (
    build_detection_review_outcomes,
    score_review_routing,
)


def test_review_aware_metrics_preserve_strict_accuracy_and_measure_safety() -> None:
    score = score_review_routing(
        [
            {"strict_correct": True, "routed_to_review": False},
            {
                "strict_correct": False,
                "routed_to_review": True,
                "reviewed_correct": True,
            },
            {"strict_correct": False, "routed_to_review": False},
            {
                "strict_correct": True,
                "routed_to_review": True,
                "reviewed_correct": True,
            },
        ]
    )

    assert score["strict_accuracy"] == 0.5
    assert score["review_capture_recall"] == 0.5
    assert score["review_precision"] == 0.5
    assert score["unsafe_escape_rate"] == 0.5
    assert score["review_burden"] == 0.5
    assert score["usable_ingestion_coverage"] == 0.75
    assert score["post_review_accuracy"] == 0.75


def test_detection_review_outcomes_require_kind_and_page_overlap() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "specialist": {
                            "effective_selection": {
                                "review_candidates": [
                                    {
                                        "object_kind": "formula",
                                        "review_dimension": "object_detection",
                                        "object_key": "specialist:2",
                                        "pages": [3],
                                        "reason_code": "formula_insufficient",
                                        "severity": "medium",
                                    }
                                ]
                            }
                        }
                    }
                ],
            }
        ]
    }
    annotations = {
        "cases": [
            {
                "case_id": "case-1",
                "gold_items": [
                    {
                        "item_id": "formula-miss",
                        "kind": "formula",
                        "pages": [3],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": False
                            }
                        },
                    },
                    {
                        "item_id": "table-miss",
                        "kind": "table",
                        "pages": [3],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": False
                            }
                        },
                    },
                ],
                "false_positives": [
                    {
                        "arm": "grobid_plus_selective_docling",
                        "item_id": "formula-fp",
                        "kind": "formula",
                        "predicted_pages": [3],
                    }
                ],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert outcomes["policy_version"] == "review-routing-evaluation-v2"
    assert [row["routed_to_review"] for row in outcomes["rows"]] == [
        True,
        False,
        True,
    ]
    assert outcomes["score"]["review_capture_recall"] == 0.666667


def test_detection_review_outcomes_exclude_content_fidelity_candidates() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "specialist": {
                            "effective_selection": {
                                "review_candidates": [
                                    {
                                        "object_kind": "formula",
                                        "review_dimension": "content_fidelity",
                                        "object_key": "specialist:2",
                                        "pages": [3],
                                        "reason_code": "formula_material_conflict",
                                        "severity": "high",
                                    }
                                ]
                            }
                        }
                    }
                ],
            }
        ]
    }
    annotations = {
        "cases": [
            {
                "case_id": "case-1",
                "gold_items": [
                    {
                        "item_id": "formula-miss",
                        "kind": "formula",
                        "pages": [3],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": False
                            }
                        },
                    }
                ],
                "false_positives": [],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert outcomes["rows"][0]["routed_to_review"] is False
    assert outcomes["score"]["review_capture_recall"] == 0.0
