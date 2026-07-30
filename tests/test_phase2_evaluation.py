from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from verified_rag.db import Database
from verified_rag.phase2_evaluation import (
    Phase2EvaluationHarness,
    load_phase2_observations,
    load_phase2_suite,
)

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "docs" / "evaluation-manifests" / "p2-5-development-v1.json"
OBSERVATIONS = (
    ROOT
    / "docs"
    / "evaluation-manifests"
    / "p2-5-development-observations-v1.json"
)


def test_p2_5_six_case_suite_passes_alpha_and_blocks_production(
    database: Database,
) -> None:
    report = Phase2EvaluationHarness(database).run(
        load_phase2_suite(SUITE),
        load_phase2_observations(OBSERVATIONS),
    )

    assert len(report["case_results"]) == 6
    assert report["activation"] == {
        "status": "passed",
        "alpha_eligible": True,
        "production_promotion_eligible": False,
        "parser_promotion_dependency": "pending",
        "disclosure": (
            "Alpha activation uses deterministic Phase 2 fixtures. "
            "Production promotion remains blocked until checksum-disjoint "
            "parser validation passes."
        ),
    }
    assert report["metrics"]["retrieval"]["paper_recall"] == 1.0
    assert report["metrics"]["evidence"]["precision"] == 1.0
    assert report["metrics"]["reviewer"]["capture"] == 1.0
    assert report["metrics"]["reviewer"]["unsafe_escape"] == 0.0
    assert report["metrics"]["resources"]["model_calls"] == 11
    assert len(report["report_sha256"]) == 64

    persisted = Phase2EvaluationHarness(database).latest()
    assert persisted == report
    with database.connection() as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """
                UPDATE phase2_evaluation_runs SET status = 'failed'
                WHERE phase2_evaluation_run_id = ?
                """,
            (report["phase2_evaluation_run_id"],),
        )


def test_p2_5_exposes_component_failure_without_hiding_abstention(
    database: Database,
) -> None:
    suite = load_phase2_suite(SUITE)
    observations = load_phase2_observations(OBSERVATIONS)
    payload = observations.model_dump(mode="json")
    target = next(
        item for item in payload["cases"] if item["case_id"] == "negative-control"
    )
    target["retrieved_paper_ids"] = ["paper-a"]
    broken = observations.model_validate(payload)

    report = Phase2EvaluationHarness(database).run(suite, broken)

    assert report["activation"]["alpha_eligible"] is False
    assert report["metrics"]["retrieval"]["negative_control_rejection"] == 0.0
    assert report["metrics"]["abstention"]["recall"] == 1.0
    assert report["gates"]["negative_control_rejection"]["passed"] is False


def test_p2_5_requires_exact_case_boundary(database: Database) -> None:
    suite = load_phase2_suite(SUITE)
    payload = json.loads(OBSERVATIONS.read_text(encoding="utf-8"))
    payload["cases"].pop()

    with pytest.raises(ValueError, match="exactly cover"):
        Phase2EvaluationHarness(database).run(
            suite,
            load_phase2_observations_from_payload(payload),
        )


def load_phase2_observations_from_payload(payload: dict[str, object]):
    from verified_rag.phase2_evaluation import Phase2EvaluationObservations

    return Phase2EvaluationObservations.model_validate(payload)
