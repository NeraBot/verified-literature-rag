from __future__ import annotations

import hashlib
import json

import httpx

from conftest import make_pdf
from verified_rag.health_corpus import (
    HEALTH_PAPERS,
    HEALTH_QUESTIONS,
    HealthCorpusManager,
    HealthFixtureIndexBuilder,
    HealthFixtureRetrievalService,
    HealthPaper,
    HealthQuestion,
    Phase2HealthHarness,
)


class FixtureCoverage:
    def __init__(self, outcomes: dict[str, list[tuple[str, bool]]]) -> None:
        self.outcomes = outcomes

    def check(
        self,
        question: str,
        *,
        candidate_limit: int | None = None,
        selection_limit: int | None = None,
    ) -> dict[str, object]:
        assert candidate_limit == 20
        assert selection_limit == 20
        return {
            "candidates": [
                {"title": title, "relevance": {"relevant": relevant}}
                for title, relevant in self.outcomes[question]
            ]
        }


class FixtureEmbeddings:
    model_name = "fixture-embedding"

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [
            [
                float("fixture" in text.casefold()),
                float("botany" in text.casefold()) + 0.1,
            ]
            for text in texts
        ]


def test_bundled_health_manifest_is_complete_and_self_consistent() -> None:
    paper_ids = {paper.anthology_id for paper in HEALTH_PAPERS}

    assert len(HEALTH_PAPERS) == 5
    assert len(HEALTH_QUESTIONS) == 25
    assert len({question.question_id for question in HEALTH_QUESTIONS}) == 25
    assert sum(question.tier == "fast" for question in HEALTH_QUESTIONS) == 6
    assert all(
        set(question.expected_anthology_ids) <= paper_ids
        for question in HEALTH_QUESTIONS
    )
    assert all(
        bool(question.expected_anthology_ids) == (question.kind == "recall")
        for question in HEALTH_QUESTIONS
    )


def test_health_corpus_bootstrap_is_isolated_checksum_pinned_and_idempotent(
    settings,
    tmp_path,
) -> None:
    pdf = make_pdf(marker="health-fixture")
    paper = HealthPaper(
        anthology_id="TEST-1",
        title="Isolated fixture paper",
        url="https://example.test/fixture.pdf",
        filename="TEST-1.pdf",
        sha256=hashlib.sha256(pdf).hexdigest(),
        page_count=1,
    )
    question = HealthQuestion(
        question_id="q-health-test-1",
        question="Which fixture is isolated?",
        expected_anthology_ids=("TEST-1",),
        tier="fast",
    )
    requests = 0

    def transport(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(200, content=pdf)

    configured = settings.model_copy(
        update={"health_corpus_dir": tmp_path / "private-health"}
    )
    manager = HealthCorpusManager(
        configured,
        papers=(paper,),
        questions=(question,),
    )

    first = manager.bootstrap(transport=httpx.MockTransport(transport))
    second = manager.bootstrap(transport=httpx.MockTransport(transport))

    assert manager.runtime_settings.database_path != settings.database_path
    assert first["downloaded_count"] == 1
    assert first["registered_count"] == 1
    assert second["downloaded_count"] == 0
    assert second["registered_count"] == 0
    assert requests == 1
    with manager.database.connection() as connection:
        assert connection.execute("SELECT count(*) FROM papers").fetchone()[0] == 1
        golden = connection.execute(
            "SELECT question, expected_json FROM golden_questions"
        ).fetchone()
    assert golden["question"] == question.question
    assert json.loads(golden["expected_json"])["expected_papers"] == [paper.title]
    cancelled = manager.cancel_processing(reason="test cleanup")
    assert cancelled == {"cancelled": 1, "cancel_requested": 0}
    assert manager.cancel_processing(reason="already clean") == {
        "cancelled": 0,
        "cancel_requested": 0,
    }
    assert manager.queue_inactive_reextraction(limit=1) == 0


def test_fast_health_index_uses_pinned_sources_without_active_research_runs(
    settings,
    tmp_path,
) -> None:
    pdf = make_pdf(marker="fixture retrieval method")
    paper = HealthPaper(
        "TEST-FAST",
        "Fast fixture method",
        "https://example.test/fast.pdf",
        "fast.pdf",
        hashlib.sha256(pdf).hexdigest(),
        1,
    )
    manager = HealthCorpusManager(
        settings.model_copy(update={"health_corpus_dir": tmp_path / "fast-health"}),
        papers=(paper,),
        questions=(),
    )
    manager.ensure_sources(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=pdf))
    )

    manifest = HealthFixtureIndexBuilder(manager, FixtureEmbeddings()).build()
    result = HealthFixtureRetrievalService(manager, FixtureEmbeddings()).search(
        "fixture"
    )

    assert manifest["paper_count"] == 1
    assert manifest["page_count"] == 1
    assert result["generation_current"] is True
    assert result["candidates"][0]["paper_id"] == "TEST-FAST"
    assert {item["channel"] for item in result["candidates"][0]["channels"]} == {
        "health_lexical",
        "health_dense",
    }


def test_phase2_health_harness_returns_only_aggregate_metrics(
    settings, tmp_path
) -> None:
    positive = HealthQuestion(
        "q-health-test-positive",
        "Which paper is expected?",
        ("TEST-1",),
        tier="fast",
    )
    negative = HealthQuestion(
        "q-health-test-negative",
        "Which paper discusses botany?",
        (),
        kind="negative",
        tier="fast",
    )
    paper = HealthPaper(
        "TEST-1",
        "Expected fixture",
        "https://example.test/unused.pdf",
        "unused.pdf",
        "0" * 64,
        1,
    )
    manager = HealthCorpusManager(
        settings.model_copy(update={"health_corpus_dir": tmp_path / "health"}),
        papers=(paper,),
        questions=(positive, negative),
    )
    manager.seed_questions()
    coverage = FixtureCoverage(
        {
            positive.question: [(paper.title, True)],
            negative.question: [(paper.title, False)],
        }
    )

    result = Phase2HealthHarness(manager.database, coverage).run(tier="fast")
    latest = manager.latest_summary()

    assert result["metrics"]["total"] == 2
    assert result["metrics"]["passed"] == 2
    assert result["metrics"]["paper_recall_at_1"] == 1.0
    assert result["metrics"]["relevance_recall"] == 1.0
    assert result["metrics"]["negative_pass_rate"] == 1.0
    assert "results" not in result
    assert positive.question not in json.dumps(latest)
    assert latest["last_evaluation"]["metrics"]["passed"] == 2
