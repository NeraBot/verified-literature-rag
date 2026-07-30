from verified_rag.milestone_benchmark import (
    build_milestone_report,
    compare_hardware_canonical_parity,
)


def _parser_report(selection_value: str = "same") -> dict[str, object]:
    return {
        "cases": [
            {
                "source": {"sha256": "a" * 64},
                "attempts": [
                    {
                        "repetition": 1,
                        "specialist": {
                            "status": "completed",
                            "effective_selection": {
                                "policy_version": "review-aware-fusion-v4",
                                "value": selection_value,
                            },
                            "incremental_duration_seconds": 2.0,
                            "routed_pages": [1, 2],
                            "compute": {
                                "isolated_process": {
                                    "peak_job_memory_bytes": 100
                                }
                            },
                        },
                    }
                ],
            }
        ]
    }


def test_hardware_parity_uses_canonical_selection_not_raw_artifact_bytes() -> None:
    parity = compare_hardware_canonical_parity(
        _parser_report(), _parser_report()
    )
    mismatch = compare_hardware_canonical_parity(
        _parser_report(), _parser_report("different")
    )

    assert parity["passed"] is True
    assert mismatch["passed"] is False
    assert len(mismatch["mismatches"]) == 1


def test_hardware_parity_normalizes_only_insignificant_bbox_diagnostics() -> None:
    cpu = _parser_report()
    accelerated = _parser_report()
    cpu_selection = cpu["cases"][0]["attempts"][0]["specialist"][
        "effective_selection"
    ]
    accelerated_selection = accelerated["cases"][0]["attempts"][0][
        "specialist"
    ]["effective_selection"]
    cpu_selection["tables"] = {
        "specialist_ordinals": [0],
        "cell_reconciliation_by_specialist": {
            "0": {"bbox_containment": 0.940362}
        },
    }
    accelerated_selection["tables"] = {
        "specialist_ordinals": [0],
        "cell_reconciliation_by_specialist": {
            "0": {"bbox_containment": 0.940359}
        },
    }

    parity = compare_hardware_canonical_parity(cpu, accelerated)
    accelerated_selection["tables"][
        "cell_reconciliation_by_specialist"
    ]["0"]["bbox_containment"] = 0.9415
    material_mismatch = compare_hardware_canonical_parity(cpu, accelerated)

    assert parity["policy_version"] == "hardware-canonical-parity-v2"
    assert parity["passed"] is True
    assert parity["normalization"]["raw_artifact_coordinates_preserved"] is True
    assert material_mismatch["passed"] is False


def test_hardware_parity_ignores_review_routing_diagnostics() -> None:
    cpu = _parser_report()
    accelerated = _parser_report()
    cpu["cases"][0]["attempts"][0]["specialist"][
        "effective_selection"
    ]["review_candidates"] = [{"reason_code": "old"}]
    accelerated["cases"][0]["attempts"][0]["specialist"][
        "effective_selection"
    ]["review_candidates"] = [{"reason_code": "new"}]

    parity = compare_hardware_canonical_parity(cpu, accelerated)

    assert parity["passed"] is True


def test_milestone_report_requires_strict_operational_reliability_and_parity() -> None:
    score = {
        "aggregate": {
            "micro": {
                "grobid_plus_selective_docling": {
                    "overall": {
                        "precision": 0.96,
                        "recall": 0.94,
                        "f1": 0.95,
                        "content_accuracy": {"accuracy": 0.7},
                    }
                }
            }
        }
    }
    outcomes = [
        {"strict_correct": True, "routed_to_review": False}
        for _ in range(18)
    ] + [
        {
            "strict_correct": False,
            "routed_to_review": True,
            "reviewed_correct": True,
        }
        for _ in range(2)
    ]
    report = build_milestone_report(
        score,
        review_outcomes=outcomes,
        reliability={
            "pause_resume": {
                "passed": True,
                "evidence": ["tests/test_api.py::test_pause_resume"],
            },
            "crash_recovery": {
                "passed": True,
                "evidence": ["tests/test_worker.py::test_expired_lease"],
            },
            "checkpoint_integrity": {
                "passed": True,
                "evidence": ["tests/test_docling.py::test_checkpoint"],
            },
        },
        cpu_report=_parser_report(),
        accelerated_report=_parser_report(),
    )

    assert report["strict_quality"]["content_accuracy"]["accuracy"] == 0.7
    assert report["operational_quality"]["strict_accuracy"] == 0.9
    assert report["operational_quality"]["usable_ingestion_coverage"] == 1.0
    assert report["promotion"]["gates"]["reliability"]["check_results"] == {
        "pause_resume": True,
        "crash_recovery": True,
        "checkpoint_integrity": True,
    }
    assert report["promotion"]["passed"] is True


def test_milestone_report_rejects_unaudited_reliability_mapping() -> None:
    score = {
        "aggregate": {
            "micro": {
                "grobid_plus_selective_docling": {
                    "overall": {
                        "precision": 1.0,
                        "recall": 1.0,
                        "f1": 1.0,
                    }
                }
            }
        }
    }
    report = build_milestone_report(
        score,
        review_outcomes=[
            {"strict_correct": True, "routed_to_review": False}
        ],
        reliability={
            "pause_resume": {"passed": True, "evidence": []},
            "crash_recovery": {"passed": True},
            "checkpoint_integrity": False,
        },
        cpu_report=_parser_report(),
        accelerated_report=_parser_report(),
    )

    assert report["promotion"]["gates"]["reliability"]["passed"] is False
    assert report["promotion"]["passed"] is False


def test_milestone_prefers_explicit_promotion_score_over_risk_diagnostics() -> None:
    score = {
        "aggregate": {
            "micro": {
                "grobid_plus_selective_docling": {
                    "overall": {
                        "precision": 1.0,
                        "recall": 1.0,
                        "f1": 1.0,
                    }
                }
            }
        }
    }
    passing = {
        "counts": {
            "objects": 10,
            "strict_errors": 1,
            "routed_to_review": 1,
            "captured_errors": 1,
            "unsafe_escapes": 0,
            "auto_accepted": 9,
            "reviewed_objects": 0,
        },
        "review_capture_recall": 1.0,
        "unsafe_escape_rate": 0.0,
        "usable_ingestion_coverage": 1.0,
        "review_burden": 0.1,
    }
    report = build_milestone_report(
        score,
        review_outcomes={
            "promotion_score": passing,
            "risk_score": {
                **passing,
                "review_capture_recall": 0.0,
                "unsafe_escape_rate": 1.0,
                "review_burden": 1.0,
            },
        },
        reliability={
            "pause_resume": {"passed": True, "evidence": ["test"]},
            "crash_recovery": {"passed": True, "evidence": ["test"]},
            "checkpoint_integrity": {
                "passed": True,
                "evidence": ["test"],
            },
        },
        cpu_report=_parser_report(),
        accelerated_report=_parser_report(),
    )

    assert report["operational_quality"]["review_capture_recall"] == 1.0
    assert report["promotion"]["passed"] is True
