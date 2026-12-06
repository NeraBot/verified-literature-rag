from __future__ import annotations

import json

import httpx

from verified_rag.generation_candidates import (
    GENERATION_CANDIDATES,
    adapt_candidate_messages,
    generation_candidate_for_model,
)
from verified_rag.model_profiles import LOCAL_MODEL_PROFILES
from verified_rag.providers import model_endpoint, structured_chat_completion


def test_p2_7b_candidate_registry_is_bounded_and_not_silently_active() -> None:
    assert {
        candidate.model for candidate in GENERATION_CANDIDATES.values()
    } == {
        "phi4-mini:3.8b-q4_K_M",
        "granite3.3:8b",
        "mistral-small3.2:24b-instruct-2506-q4_K_M",
    }
    assert {
        candidate.hardware_tier
        for candidate in GENERATION_CANDIDATES.values()
    } == {"portable", "standard", "workstation"}
    assert all(
        candidate.status == "candidate"
        and candidate.reasoning_effort == "high"
        and candidate.context_tokens in {4096, 8192}
        and candidate.max_output_tokens == 2048
        and candidate.resolved_artifact_digest is None
        and candidate.manifest()["artifact_identity_status"]
        == "must_resolve_before_scoring"
        for candidate in GENERATION_CANDIDATES.values()
    )
    active_models = {
        profile.model for profile in LOCAL_MODEL_PROFILES.values()
    }
    assert not active_models.intersection(
        candidate.model for candidate in GENERATION_CANDIDATES.values()
    )


def test_granite_adapter_adds_explicit_thinking_control_and_shared_rigor() -> None:
    candidate = GENERATION_CANDIDATES["granite-3.3-standard-v1"]
    messages = adapt_candidate_messages(
        candidate,
        [
            {"role": "system", "content": "Return JSON."},
            {"role": "user", "content": "Summarize the evidence."},
        ],
    )

    assert messages[0]["role"] == "system"
    assert "high reasoning rigor" in messages[0]["content"]
    assert messages[1] == {"role": "control", "content": "thinking"}
    assert messages[2]["role"] == "user"


def test_registered_custom_candidate_uses_bounded_native_ollama_adapter(
    settings,
) -> None:
    requests: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "message": {"content": '{"answer":"supported"}'},
                "done_reason": "stop",
                "prompt_eval_count": 30,
                "eval_count": 10,
            },
        )

    candidate = GENERATION_CANDIDATES["phi-4-mini-portable-v1"]
    configured = settings.model_copy(
        update={
            "answer_model": candidate.model,
            "answer_base_url": "http://127.0.0.1:11434/v1",
            "local_model_profile": "custom",
        }
    )
    endpoint = model_endpoint(configured, "answer")
    result = structured_chat_completion(
        settings=configured,
        endpoint=endpoint,
        messages=[{"role": "user", "content": "Use the evidence."}],
        response_schema={
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
        schema_name="candidate_test",
        max_output_tokens=4096,
        context_tokens_override=9000,
        transport=httpx.MockTransport(handle),
    )

    assert result.protocol == "ollama_native_chat"
    assert result.request_controls["max_output_tokens"] == 2048
    assert result.request_controls["context_tokens"] == 4096
    assert result.request_controls["native_think"] is False
    assert result.request_controls["generation_candidate"][
        "candidate_id"
    ] == candidate.candidate_id
    assert requests[0]["options"]["num_predict"] == 2048
    assert requests[0]["options"]["num_ctx"] == 4096
    assert requests[0]["think"] is False
    assert generation_candidate_for_model(endpoint.model) == candidate
