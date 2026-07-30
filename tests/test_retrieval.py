from __future__ import annotations

import json

import httpx
import pytest

from verified_rag.config import Settings
from verified_rag.retrieval import (
    CoverageCheckInvalidResponse,
    DeterministicRelevanceProvider,
    OpenAICompatibleEmbeddingProvider,
    OpenAICompatibleRelevanceProvider,
)


def test_deterministic_relevance_uses_named_titles_and_rejects_weak_overlap() -> None:
    candidates = [
        {
            "paper_id": "p-adam",
            "title": "Adam: A Method for Stochastic Optimization",
            "evidence": [
                {
                    "text": "We introduce Adam for stochastic optimization.",
                    "factual": True,
                }
            ],
        },
        {
            "paper_id": "p-telescope",
            "title": "A Telescope Survey",
            "evidence": [
                {
                    "text": "This paper reports observations of nearby stars.",
                    "factual": True,
                }
            ],
        },
    ]

    decisions = DeterministicRelevanceProvider().judge(
        question="What is the method of Adam?",
        candidates=candidates,
    )

    assert decisions[0]["relevant"] is True
    assert decisions[0]["confidence"] == "high"
    assert decisions[1]["relevant"] is False

    unsupported = DeterministicRelevanceProvider().judge(
        question=(
            "What zorbaxium telescope measured Europa photosynthesis in 2088?"
        ),
        candidates=[candidates[0]],
    )
    assert not any(item["relevant"] for item in unsupported)


def test_openai_compatible_embedding_provider_batches_and_orders_vectors(
    settings: Settings,
) -> None:
    requests: list[dict[str, object]] = []

    def transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read())
        requests.append(body)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ]
            },
        )

    configured = settings.model_copy(
        update={"embedding_model": "bge-m3", "embedding_batch_size": 2}
    )
    vectors = OpenAICompatibleEmbeddingProvider(
        configured, transport=httpx.MockTransport(transport)
    ).embed(["first", "second"])

    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert requests == [{"model": "bge-m3", "input": ["first", "second"]}]


def test_relevance_provider_uses_aliases_and_requires_one_decision_per_candidate(
    settings: Settings,
) -> None:
    request_body: dict[str, object] = {}

    def transport(request: httpx.Request) -> httpx.Response:
        request_body.update(json.loads(request.read()))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "decisions": [
                                        {
                                            "candidate_key": "candidate-2",
                                            "relevant": False,
                                            "confidence": "high",
                                            "reason": "It concerns a different topic.",
                                        },
                                        {
                                            "candidate_key": "candidate-1",
                                            "relevant": True,
                                            "confidence": "medium",
                                            "reason": "Its method directly addresses the question.",
                                        },
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    configured = settings.model_copy(update={"coverage_model": "qwen-test"})
    provider = OpenAICompatibleRelevanceProvider(
        configured,
        transport=httpx.MockTransport(transport),
    )
    candidates = [
        {
            "paper_id": "p-1",
            "title": "Relevant paper",
            "channels": [{"channel": "chunk_dense", "rank": 1}],
            "evidence": [
                {
                    "record_kind": "chunk",
                    "page_start": 2,
                    "text": "A directly relevant method.",
                }
            ],
        },
        {
            "paper_id": "p-2",
            "title": "Distractor",
            "channels": [{"channel": "summary_dense", "rank": 2}],
            "evidence": [
                {
                    "record_kind": "summary",
                    "page_start": None,
                    "text": "An unrelated subject.",
                }
            ],
        },
    ]

    decisions = provider.judge(question="Which method was used?", candidates=candidates)

    assert [decision["paper_id"] for decision in decisions] == ["p-1", "p-2"]
    assert [decision["relevant"] for decision in decisions] == [True, False]
    schema = request_body["response_format"]["json_schema"]["schema"]
    assert schema["$defs"]["RelevanceDecision"]["properties"]["candidate_key"][
        "enum"
    ] == ["candidate-1", "candidate-2"]
    assert "p-1" not in json.dumps(request_body)


def test_relevance_provider_rejects_incomplete_decisions(settings: Settings) -> None:
    def transport(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "decisions": [
                                        {
                                            "candidate_key": "candidate-1",
                                            "relevant": True,
                                            "confidence": "high",
                                            "reason": "Relevant.",
                                        }
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    provider = OpenAICompatibleRelevanceProvider(
        settings.model_copy(update={"coverage_model": "qwen-test"}),
        transport=httpx.MockTransport(transport),
    )
    candidates = [
        {"paper_id": "p-1", "title": "One", "channels": [], "evidence": []},
        {"paper_id": "p-2", "title": "Two", "channels": [], "evidence": []},
    ]

    with pytest.raises(CoverageCheckInvalidResponse):
        provider.judge(question="Question", candidates=candidates)
