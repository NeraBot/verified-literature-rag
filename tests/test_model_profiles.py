from __future__ import annotations

import json

import httpx
import pytest

from verified_rag.ask import OpenAICompatibleAnswerProvider
from verified_rag.config import Settings
from verified_rag.extraction import (
    ExtractionDocument,
    ModelExtractionPayload,
    OpenAICompatibleExtractionProvider,
)
from verified_rag.model_profiles import (
    LOCAL_MODEL_PROFILES,
    LocalModelManager,
    adaptive_setting,
    reasoning_request_fields,
    role_max_output_tokens,
    selected_profile_id,
)
from verified_rag.providers import (
    ProviderPolicyError,
    model_endpoint,
    native_think_control,
    unload_native_ollama_model,
)
from verified_rag.retrieval import OpenAICompatibleRelevanceProvider
from verified_rag.verification import OpenAICompatibleVerificationProvider


def test_selection_resolves_one_profile_across_generation_roles(
    settings: Settings,
) -> None:
    manager = LocalModelManager(settings)
    selected = manager.select("portable-8g-system-v1")

    assert selected_profile_id(settings) == "portable-8g-system-v1"
    assert selected["profile"]["reasoning_effort"] == "high"
    assert model_endpoint(settings, "extraction").model == "qwen3.5:4b-q4_K_M"
    assert model_endpoint(settings, "answer").model == "qwen3.5:4b-q4_K_M"
    assert model_endpoint(settings, "embedding").model == "bge-m3"
    assert adaptive_setting(settings, "verification_batch_size") == 1
    assert role_max_output_tokens(settings, "extraction") == 8192
    assert role_max_output_tokens(settings, "verification") == 6144
    assert role_max_output_tokens(settings, "answer") == 6144
    assert role_max_output_tokens(settings, "adjudication") == 8192
    assert role_max_output_tokens(settings, "coverage") == 6144
    assert reasoning_request_fields(settings) == {
        "reasoning_effort": "high",
        "options": {"num_ctx": 16384},
    }


def test_managed_model_can_be_unloaded_before_parser_runtime(
    settings: Settings,
) -> None:
    LocalModelManager(settings).select("standard-16g-system-v1")
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.url.path, json.loads(request.read())))
        return httpx.Response(200, json={"done": True})

    unloaded = unload_native_ollama_model(
        settings,
        transport=httpx.MockTransport(handler),
    )

    assert unloaded is True
    assert requests == [
        (
            "/api/generate",
            {"model": "qwen3.5:9b-q4_K_M", "keep_alive": 0},
        )
    ]


def test_native_thinking_control_matches_model_family_contract() -> None:
    assert native_think_control(
        model="qwen3.5:9b-q4_K_M",
        reasoning_effort="high",
    ) is True
    assert (
        native_think_control(
            model="gpt-oss:20b",
            reasoning_effort="high",
        )
        == "high"
    )


def test_local_only_policy_rejects_remote_and_cloud_models(settings: Settings) -> None:
    remote = settings.model_copy(
        update={
            "extraction_model": "model",
            "extraction_provider_location": "remote",
            "extraction_base_url": "https://example.test/v1",
            "remote_processing_enabled": True,
        }
    )
    with pytest.raises(ProviderPolicyError, match="Local-only"):
        model_endpoint(remote, "extraction")

    cloud = settings.model_copy(
        update={"extraction_model": "gpt-oss:120b-cloud"}
    )
    with pytest.raises(ProviderPolicyError, match="Local-only"):
        model_endpoint(cloud, "extraction")


def test_inventory_reports_installed_selected_and_recommended_profile(
    settings: Settings,
) -> None:
    LocalModelManager(settings).select("portable-8g-system-v1")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "qwen3.5:4b-q4_K_M",
                        "digest": "sha256:portable",
                        "size": 3_400_000_000,
                    }
                ]
            },
        )

    inventory = LocalModelManager(
        settings, transport=httpx.MockTransport(handler)
    ).inventory()
    portable = next(
        item
        for item in inventory["profiles"]
        if item["profile_id"] == "portable-8g-system-v1"
    )
    assert inventory["provider_reachable"] is True
    assert portable["installed"] is True
    assert portable["selected"] is True
    assert inventory["recommended_profile_id"] in LOCAL_MODEL_PROFILES


def test_selection_file_is_atomic_and_contains_no_prompt_data(
    settings: Settings,
) -> None:
    manager = LocalModelManager(settings)
    manager.select("standard-16g-system-v1")
    path = settings.data_dir.resolve() / "local-models" / "selection.json"
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["selected_profile_id"] == "standard-16g-system-v1"
    assert payload["profile"]["model"] == "qwen3.5:9b-q4_K_M"
    assert not path.with_suffix(".tmp").exists()


def test_selected_profile_controls_real_generation_request(
    settings: Settings,
) -> None:
    LocalModelManager(settings).select("portable-8g-system-v1")
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.url.path, json.loads(request.read())))
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            **ModelExtractionPayload().model_dump(),
                            "claims": [
                                {
                                    "claim_text": "",
                                    "claim_kind": "method",
                                    "evidence": [],
                                }
                            ],
                            "study_attributes": [
                                {"name": "", "value": "must not be inferred"}
                            ],
                        }
                    ),
                    "thinking": "Checked every supplied evidence unit.",
                },
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 100,
                "eval_count": 40,
            },
        )

    provider = OpenAICompatibleExtractionProvider(
        settings, transport=httpx.MockTransport(handler)
    )
    result = provider.extract(
        ExtractionDocument(
            paper_id="p1",
            document_version_id="dv1",
            parse_id="dp1",
            title="Local profile",
            chunks=[
                {
                    "source_id": "ch1",
                    "section": "Methods and data",
                    "page_start": 1,
                    "page_end": 1,
                    "text": "We used the benchmark dataset for training.",
                }
            ],
            tables=[],
        )
    )

    path, payload = requests[0]
    assert path == "/api/chat"
    assert payload["model"] == "qwen3.5:4b-q4_K_M"
    assert payload["think"] is True
    assert payload["keep_alive"] == "30s"
    assert payload["options"] == {
        "temperature": 0,
        "num_ctx": 16384,
        "num_predict": 8192,
    }
    assert payload["format"]["properties"]["claims"]["maxItems"] == 6
    assert payload["format"]["properties"]["study_attributes"]["maxItems"] == 4
    assert (
        payload["format"]["properties"]["claims"]["items"]["properties"][
            "claim_text"
        ]["maxLength"]
        == 1000
    )
    assert result.claims == []
    assert result.study_attributes == []
    assert provider.last_run_metrics["model_request_count"] == 1
    assert provider.last_run_metrics["prompt_tokens"] == 100
    assert provider.last_run_metrics["completion_tokens"] == 40
    assert provider.last_run_metrics["total_tokens"] == 140
    assert (
        provider.last_run_metrics["candidate_plan"]["ambiguous_evidence_count"]
        == 1
    )


def test_managed_extraction_skips_model_for_clear_source_literal(
    settings: Settings,
) -> None:
    LocalModelManager(settings).select("portable-8g-system-v1")

    def unexpected_request(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Unexpected model request to {request.url}")

    provider = OpenAICompatibleExtractionProvider(
        settings, transport=httpx.MockTransport(unexpected_request)
    )
    result = provider.extract(
        ExtractionDocument(
            paper_id="p1",
            document_version_id="dv1",
            parse_id="dp1",
            title="Deterministic candidate",
            chunks=[
                {
                    "source_id": "ch1",
                    "section": "Methods",
                    "page_start": 1,
                    "page_end": 1,
                    "text": "The study used a controlled comparison.",
                }
            ],
            tables=[],
        )
    )

    assert len(result.claims) == 1
    assert result.claims[0].claim_kind == "method"
    assert result.claims[0].claim_text == "The study used a controlled comparison."
    assert result.claims[0].evidence[0].quote_text == result.claims[0].claim_text
    assert provider.last_run_metrics["model_request_count"] == 0
    assert (
        provider.last_run_metrics["candidate_plan"]["deterministic_claim_count"]
        == 1
    )


def test_standard_profile_reasoning_budget_is_not_capped_by_custom_defaults(
    settings: Settings,
) -> None:
    LocalModelManager(settings).select("standard-16g-system-v1")

    assert settings.answer_max_output_tokens == 768
    assert role_max_output_tokens(settings, "answer") == 12288
    assert role_max_output_tokens(settings, "adjudication") == 16384
    assert role_max_output_tokens(settings, "extraction") == 16384
    assert role_max_output_tokens(settings, "verification") == 12288
    assert role_max_output_tokens(settings, "coverage") == 12288


def test_managed_answer_profile_uses_native_ollama_context_controls(
    settings: Settings,
) -> None:
    LocalModelManager(settings).select("portable-8g-system-v1")
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read())
        requests.append((request.url.path, payload))
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "abstained": False,
                            "abstention_reason": "",
                            "answer_claims": [
                                {
                                    "statement": "The paper used Adam.",
                                    "citations": [
                                        {"citation_key": "citation-1"}
                                    ],
                                    "statement_type": "paper_finding",
                                    "qualification": "",
                                    "relationship_key": "",
                                }
                            ],
                        }
                    ),
                    "thinking": "Internal reasoning is not user-visible.",
                },
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 120,
                "eval_count": 80,
            },
        )

    result = OpenAICompatibleAnswerProvider(
        settings, transport=httpx.MockTransport(handler)
    ).answer_candidate(
        question="What method was used?",
        paper={
            "scope": "selected_active_papers",
            "relationship_candidates": [],
        },
        ledger=[
            {
                "claim_id": "claim-1",
                "claim_type": "method",
                "statement": "The paper used Adam.",
                "evidence": [
                    {
                        "span_id": "span-1",
                        "exact_quote": "We use Adam.",
                        "page_start": 1,
                        "page_end": 1,
                    }
                ],
            }
        ],
        perspective="direct",
    )

    path, payload = requests[0]
    assert path == "/api/chat"
    assert payload["model"] == "qwen3.5:4b-q4_K_M"
    assert payload["stream"] is False
    assert payload["think"] is True
    assert payload["options"] == {
        "temperature": 0,
        "num_ctx": 16384,
        "num_predict": 6144,
    }
    assert "$defs" not in payload["format"]
    assert set(payload["format"]["required"]) == {
        "abstained",
        "abstention_reason",
        "answer_claims",
    }
    claim_schema = payload["format"]["properties"]["answer_claims"]["items"]
    assert "$ref" not in claim_schema
    assert set(claim_schema["required"]) == {
        "statement",
        "citations",
        "statement_type",
        "qualification",
        "relationship_key",
    }
    assert result.draft.answer_claims[0].citations[0].claim_id == "claim-1"
    assert result.draft.answer_claims[0].qualification is None
    assert result.trace["provider_protocol"] == "ollama_native_chat"
    assert result.trace["request_controls"]["context_tokens"] == 16384
    assert result.trace["usage"]["total_tokens"] == 200


def test_managed_verification_and_coverage_use_native_ollama(
    settings: Settings,
) -> None:
    LocalModelManager(settings).select("portable-8g-system-v1")
    requests: list[tuple[str, dict[str, object]]] = []

    def verification_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read())
        requests.append((request.url.path, payload))
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "faithfulness": "clean",
                            "context": "clean",
                            "hedge": "not_applicable",
                            "reason": "Directly supported.",
                        }
                    )
                },
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 80,
                "eval_count": 30,
            },
        )

    decision = OpenAICompatibleVerificationProvider(
        settings,
        transport=httpx.MockTransport(verification_handler),
    ).verify(
        target_type="claim",
        statement="The study used Adam.",
        hedges="",
        evidence=[{"exact_quote": "We use Adam."}],
    )
    assert decision.final_status == "verified"
    assert requests[0][0] == "/api/chat"
    assert requests[0][1]["options"]["num_ctx"] == 16384
    assert requests[0][1]["options"]["num_predict"] == 6144

    def coverage_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.read())
        requests.append((request.url.path, payload))
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": json.dumps(
                        {
                            "decisions": [
                                {
                                    "candidate_key": "candidate-1",
                                    "relevant": True,
                                    "confidence": "high",
                                    "reason": "The method directly answers the question.",
                                }
                            ]
                        }
                    )
                },
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 90,
                "eval_count": 35,
            },
        )

    coverage = OpenAICompatibleRelevanceProvider(
        settings,
        transport=httpx.MockTransport(coverage_handler),
    ).judge(
        question="Which optimizer was used?",
        candidates=[
            {
                "paper_id": "paper-1",
                "title": "Adam",
                "channels": [{"channel": "chunk_dense"}],
                "evidence": [
                    {
                        "record_kind": "claim",
                        "page_start": 1,
                        "text": "The method uses Adam.",
                    }
                ],
            }
        ],
    )
    assert coverage[0]["relevant"] is True
    assert requests[1][0] == "/api/chat"
    assert requests[1][1]["options"]["num_ctx"] == 16384
    assert requests[1][1]["options"]["num_predict"] == 6144


def test_install_and_remove_use_only_local_model_management_endpoints(
    settings: Settings,
) -> None:
    requests: list[tuple[str, str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            (request.method, request.url.path, json.loads(request.read()))
        )
        return httpx.Response(200, json={"status": "success"})

    manager = LocalModelManager(
        settings, transport=httpx.MockTransport(handler)
    )
    installed = manager.install("portable-8g-system-v1")
    removed = manager.remove("portable-8g-system-v1")

    assert installed["model"] == "qwen3.5:4b-q4_K_M"
    assert removed["removed"] is True
    assert requests == [
        (
            "POST",
            "/api/pull",
            {"model": "qwen3.5:4b-q4_K_M", "stream": False},
        ),
        (
            "DELETE",
            "/api/delete",
            {"model": "qwen3.5:4b-q4_K_M"},
        ),
    ]


def test_selected_profile_cannot_be_removed(settings: Settings) -> None:
    manager = LocalModelManager(settings)
    manager.select("portable-8g-system-v1")

    with pytest.raises(ValueError, match="Select another"):
        manager.remove("portable-8g-system-v1")
