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


def test_object_specific_detection_candidate_does_not_fan_out_by_page() -> None:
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

    assert outcomes["policy_version"] == "review-routing-evaluation-v4"
    assert [row["routed_to_review"] for row in outcomes["rows"]] == [
        False,
        False,
        False,
    ]
    assert outcomes["score"]["review_capture_recall"] == 0.0
    assert outcomes["link_adjudication_queue"][0]["object_key"] == (
        "specialist:2"
    )
    assert {
        item["item_id"]
        for item in outcomes["link_adjudication_queue"][0][
            "possible_annotation_items"
        ]
    } == {"formula-miss", "formula-fp"}


def test_missing_object_page_alert_routes_only_undetected_gold() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "status": "completed",
                        "specialist": {
                            "status": "completed",
                            "effective_selection": {
                                "review_candidates": [
                                    {
                                        "object_kind": "formula",
                                        "review_dimension": "object_detection",
                                        "object_key": "page:3",
                                        "pages": [3],
                                        "reason_code": "formula_candidate_absent",
                                        "severity": "high",
                                    }
                                ]
                            },
                        },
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
                        "item_id": "missing",
                        "kind": "formula",
                        "pages": [3],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": False
                            }
                        },
                    },
                    {
                        "item_id": "detected",
                        "kind": "formula",
                        "pages": [3],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": True,
                                "predicted_pages": [3],
                                "content_exact": True,
                                "coordinates_correct": True,
                            }
                        },
                    },
                ],
                "false_positives": [],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert [row["routed_to_review"] for row in outcomes["rows"]] == [
        True,
        False,
    ]
    assert outcomes["rows"][0]["matched_review_candidates"][0][
        "match_basis"
    ] == "missing_object_page_alert"


def test_unmatched_missing_object_page_alert_is_a_completed_false_alarm() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "status": "completed",
                        "specialist": {
                            "status": "completed",
                            "effective_selection": {
                                "review_candidates": [
                                    {
                                        "object_kind": "figure",
                                        "review_dimension": "object_detection",
                                        "object_key": "page:3",
                                        "pages": [3],
                                        "reason_code": "visual_candidate_absent",
                                        "severity": "high",
                                    }
                                ]
                            },
                        },
                    }
                ],
            }
        ]
    }
    annotations = {
        "cases": [
            {
                "case_id": "case-1",
                "gold_items": [],
                "false_positives": [],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert outcomes["task_score"]["counts"]["captured_error_tasks"] == 0
    assert outcomes["task_score"]["counts"]["false_alarm_tasks"] == 1
    assert outcomes["task_score"]["counts"]["unmatched_tasks"] == 0
    assert outcomes["link_adjudication_queue"] == []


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


def test_object_candidate_requires_canonical_prediction_key() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "status": "completed",
                        "specialist": {
                            "status": "completed",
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
                            },
                        },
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
                        "item_id": "same-page-unrelated",
                        "kind": "formula",
                        "pages": [3],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": True,
                                "predicted_pages": [3],
                                "predicted_object_keys": ["specialist:7"],
                                "content_exact": True,
                                "coordinates_correct": True,
                            }
                        },
                    },
                    {
                        "item_id": "exact-object",
                        "kind": "formula",
                        "pages": [3],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": True,
                                "predicted_pages": [3],
                                "predicted_object_keys": ["specialist:2"],
                                "content_exact": True,
                                "coordinates_correct": True,
                            }
                        },
                    },
                ],
                "false_positives": [],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert [row["routed_to_review"] for row in outcomes["rows"]] == [
        False,
        True,
    ]
    assert outcomes["rows"][1]["matched_review_candidates"][0][
        "match_basis"
    ] == "canonical_object_key"


def test_content_routing_is_scored_separately_from_detection() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "status": "completed",
                        "specialist": {
                            "status": "completed",
                            "effective_selection": {
                                "review_candidates": [
                                    {
                                        "object_kind": "formula",
                                        "review_dimension": "content_fidelity",
                                        "object_key": "specialist:2",
                                        "pages": [3],
                                        "reason_code": "formula_material_conflict",
                                        "severity": "critical",
                                    }
                                ]
                            },
                        },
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
                        "item_id": "wrong-content",
                        "kind": "formula",
                        "pages": [3],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": True,
                                "predicted_pages": [3],
                                "predicted_object_keys": ["specialist:2"],
                                "content_exact": False,
                                "coordinates_correct": True,
                            }
                        },
                    }
                ],
                "false_positives": [],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert outcomes["score"]["counts"]["strict_errors"] == 0
    content = outcomes["dimensions"]["content_fidelity"]
    assert content["score"]["counts"]["strict_errors"] == 1
    assert content["score"]["review_capture_recall"] == 1.0
    assert outcomes["risk_score"]["review_capture_recall"] == 1.0


def test_content_candidate_captures_exactly_linked_false_positive() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "status": "completed",
                        "specialist": {
                            "status": "completed",
                            "effective_selection": {
                                "review_candidates": [
                                    {
                                        "object_kind": "formula",
                                        "review_dimension": "content_fidelity",
                                        "object_key": "specialist:2",
                                        "pages": [3],
                                        "reason_code": "formula_material_conflict",
                                        "severity": "critical",
                                    }
                                ]
                            },
                        },
                    }
                ],
            }
        ]
    }
    annotations = {
        "cases": [
            {
                "case_id": "case-1",
                "gold_items": [],
                "false_positives": [
                    {
                        "item_id": "reviewed-fp",
                        "arm": "grobid_plus_selective_docling",
                        "kind": "formula",
                        "predicted_pages": [3],
                        "predicted_object_keys": ["specialist:2"],
                        "reason": "Reviewed duplicate formula.",
                    }
                ],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert outcomes["rows"][0]["routed_to_review"] is True
    assert outcomes["score"]["review_capture_recall"] == 1.0
    assert outcomes["task_score"]["counts"]["captured_error_tasks"] == 1
    assert outcomes["link_adjudication_queue"] == []


def test_failed_attempt_is_routed_as_system_integrity_risk() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "status": "completed_degraded",
                        "specialist": {
                            "status": "degraded_to_grobid",
                            "effective_selection": {"review_candidates": []},
                        },
                    }
                ],
            }
        ]
    }
    annotations = {
        "cases": [
            {
                "case_id": "case-1",
                "gold_items": [],
                "false_positives": [],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    system = outcomes["dimensions"]["system_integrity"]
    assert system["score"]["counts"] == {
        "objects": 1,
        "strict_errors": 1,
        "routed_to_review": 1,
        "captured_errors": 1,
        "unsafe_escapes": 0,
        "auto_accepted": 0,
        "reviewed_objects": 0,
    }
    assert system["rows"][0]["matched_review_candidates"][0][
        "reason_code"
    ] == "specialist_degraded_to_grobid"


def test_telemetry_candidates_do_not_route_or_inflate_active_burden() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "status": "completed",
                        "specialist": {
                            "status": "completed",
                            "effective_selection": {
                                "review_candidates": [
                                    {
                                        "object_kind": "figure",
                                        "review_dimension": "object_detection",
                                        "object_key": "page:2",
                                        "pages": [2],
                                        "reason_code": "visual_candidate_absent",
                                        "severity": "medium",
                                        "queue_disposition": "telemetry",
                                    }
                                ]
                            },
                        },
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
                        "item_id": "missing-figure",
                        "kind": "figure",
                        "pages": [2],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": False,
                                "predicted_pages": [],
                                "predicted_object_keys": [],
                                "content_exact": False,
                                "coordinates_correct": False,
                            }
                        },
                    }
                ],
                "false_positives": [],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert outcomes["score"]["counts"]["routed_to_review"] == 0
    assert outcomes["task_score"]["counts"]["review_tasks"] == 0
    assert outcomes["telemetry_task_score"]["counts"]["review_tasks"] == 1
    assert outcomes["candidate_inventory"]["counts"]["by_disposition"] == {
        "telemetry": 1
    }


def test_promotion_score_excludes_diagnostic_content_and_coordinate_rows() -> None:
    report = {
        "cases": [
            {
                "case_id": "case-1",
                "attempts": [
                    {
                        "status": "completed",
                        "specialist": {
                            "status": "completed",
                            "effective_selection": {"review_candidates": []},
                        },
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
                        "item_id": "imperfect-prose",
                        "kind": "prose",
                        "pages": [1],
                        "required_checks": ["text_fidelity"],
                        "judgements": {
                            "grobid_plus_selective_docling": {
                                "detected": True,
                                "predicted_pages": [1],
                                "predicted_object_keys": [],
                                "content_exact": False,
                                "coordinates_correct": False,
                                "checks": {"text_fidelity": False},
                            }
                        },
                    }
                ],
                "false_positives": [],
            }
        ]
    }

    outcomes = build_detection_review_outcomes(report, annotations)

    assert outcomes["risk_score"]["counts"]["strict_errors"] == 2
    assert outcomes["review_unit_score"]["counts"]["strict_errors"] == 1
    assert outcomes["promotion_score"]["counts"]["strict_errors"] == 0
    assert outcomes["promotion_scope"].startswith("object-detection")
