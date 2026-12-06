from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

import httpx

from verified_rag.config import ProviderLocation, Settings, canonical_json
from verified_rag.generation_candidates import (
    adapt_candidate_messages,
    generation_candidate_for_model,
)
from verified_rag.model_profiles import (
    profile_provenance,
    reasoning_request_fields,
    role_model,
    selected_profile,
)

ModelRole = Literal["extraction", "verification", "answer", "coverage", "embedding"]


class ProviderPolicyError(ValueError):
    """Raised before any request when external processing was not explicitly enabled."""


@dataclass(frozen=True)
class ModelEndpoint:
    role: ModelRole
    location: ProviderLocation
    base_url: str
    model: str
    api_key: str | None

    @property
    def headers(self) -> dict[str, str]:
        if self.api_key is None:
            return {}
        return {"Authorization": f"Bearer {self.api_key}"}

    profile: dict[str, object] | None = None

    def public_provenance(self) -> dict[str, object]:
        return {
            "role": self.role,
            "location": self.location,
            "base_url": self.base_url,
            "model": self.model,
            "profile": self.profile,
        }


@dataclass(frozen=True)
class StructuredCompletionResult:
    envelope: dict[str, object]
    protocol: Literal["openai_compatible_chat", "ollama_native_chat"]
    request_controls: dict[str, object]


def ollama_wire_schema(schema: dict[str, object]) -> dict[str, object]:
    """Reduce JSON Schema to the grammar subset supported by local Ollama."""

    definitions = schema.get("$defs")
    defs = definitions if isinstance(definitions, dict) else {}

    def normalize(node: object) -> object:
        if not isinstance(node, dict):
            return node
        reference = node.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            name = reference.removeprefix("#/$defs/")
            return normalize(defs[name])
        alternatives = node.get("anyOf")
        if isinstance(alternatives, list):
            non_null = [
                item
                for item in alternatives
                if not (isinstance(item, dict) and item.get("type") == "null")
            ]
            if len(non_null) == 1:
                return normalize(non_null[0])
            normalized_alternatives = [normalize(item) for item in non_null]
            return {"anyOf": normalized_alternatives}
        node_type = node.get("type")
        if node_type == "object":
            raw_properties = node.get("properties")
            properties = (
                {
                    str(key): normalize(value)
                    for key, value in raw_properties.items()
                }
                if isinstance(raw_properties, dict)
                else {}
            )
            return {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            }
        if node_type == "array":
            normalized_array: dict[str, object] = {
                "type": "array",
                "items": normalize(node.get("items", {})),
            }
            for constraint in ("minItems", "maxItems"):
                value = node.get(constraint)
                if isinstance(value, int):
                    normalized_array[constraint] = value
            return normalized_array
        normalized: dict[str, object] = {}
        if isinstance(node_type, str):
            normalized["type"] = node_type
        enum = node.get("enum")
        if isinstance(enum, list):
            normalized["enum"] = enum
        for constraint in ("minLength", "maxLength"):
            value = node.get(constraint)
            if isinstance(value, int):
                normalized[constraint] = value
        return normalized

    result = normalize(schema)
    if not isinstance(result, dict):
        raise TypeError("Ollama wire schema must be an object schema")
    return result


_OPTIONAL_WIRE_STRING_FIELDS = {
    "abstention_reason",
    "intervention_or_system",
    "metric",
    "navigation_summary",
    "outcome",
    "population",
    "qualification",
    "relationship_key",
    "unit",
}


def normalize_ollama_optional_strings(content: object) -> object:
    """Restore empty optional strings used by the native grammar to nulls."""

    if isinstance(content, list):
        return [normalize_ollama_optional_strings(item) for item in content]
    if not isinstance(content, dict):
        return content
    normalized: dict[str, object] = {}
    for key, value in content.items():
        if key in _OPTIONAL_WIRE_STRING_FIELDS and value == "":
            normalized[key] = None
        else:
            normalized[key] = normalize_ollama_optional_strings(value)
    return normalized


def uses_native_ollama(
    settings: Settings,
    endpoint: ModelEndpoint,
) -> bool:
    """Return true only for explicit managed profiles on local Ollama."""

    if (
        selected_profile(settings) is None
        and generation_candidate_for_model(endpoint.model) is None
    ):
        return False
    parsed = urlparse(endpoint.base_url)
    return (
        endpoint.location == "local"
        and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        and parsed.port == 11434
    )


def unload_native_ollama_model(
    settings: Settings,
    *,
    role: ModelRole = "answer",
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float = 10.0,
) -> bool:
    """Release a managed generation model before memory-intensive parsing."""
    endpoint = model_endpoint(settings, role)
    if not uses_native_ollama(settings, endpoint):
        return False
    parsed = urlparse(endpoint.base_url)
    host = parsed.hostname or "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    native_base_url = f"{parsed.scheme}://{host}:{parsed.port}"
    with httpx.Client(
        timeout=timeout_seconds,
        transport=transport,
        headers=endpoint.headers,
    ) as client:
        response = client.post(
            native_base_url + "/api/generate",
            json={"model": endpoint.model, "keep_alive": 0},
        )
        response.raise_for_status()
    return True


def native_think_control(
    *,
    model: str,
    reasoning_effort: str,
) -> bool | str:
    """Map profile reasoning intent to the model family's Ollama contract."""

    candidate = generation_candidate_for_model(model)
    if candidate is not None:
        return candidate.native_think
    if model.casefold().startswith("gpt-oss"):
        return reasoning_effort
    return reasoning_effort != "none"


def structured_chat_completion(
    *,
    settings: Settings,
    endpoint: ModelEndpoint,
    messages: list[dict[str, str]],
    response_schema: dict[str, object],
    schema_name: str,
    max_output_tokens: int,
    transport: httpx.BaseTransport | None = None,
    timeout_seconds: float | None = None,
    context_tokens_override: int | None = None,
) -> StructuredCompletionResult:
    """Execute one schema-bound generation request through the resolved provider."""

    profile = selected_profile(settings)
    candidate = generation_candidate_for_model(endpoint.model)
    if uses_native_ollama(settings, endpoint):
        if profile is None and candidate is None:
            raise ProviderPolicyError(
                "Native Ollama generation requires a managed profile or a "
                "registered P2.7B candidate."
            )
        context_limit = (
            profile.context_tokens
            if profile is not None
            else candidate.context_tokens
        )
        reasoning_effort = (
            profile.reasoning_effort if profile is not None else "high"
        )
        effective_output_tokens = min(
            max_output_tokens,
            (
                candidate.max_output_tokens
                if candidate is not None and endpoint.role == "answer"
                else max_output_tokens
            ),
        )
        context_tokens = (
            context_limit
            if context_tokens_override is None
            else max(1024, min(context_tokens_override, context_limit))
        )
        parsed = urlparse(endpoint.base_url)
        host = parsed.hostname or "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        native_base_url = f"{parsed.scheme}://{host}:{parsed.port}"
        wire_schema = ollama_wire_schema(response_schema)
        adapted_messages = (
            adapt_candidate_messages(candidate, messages)
            if candidate is not None
            else messages
        )
        controls: dict[str, object] = {
            "reasoning_effort": reasoning_effort,
            "native_think": native_think_control(
                model=endpoint.model,
                reasoning_effort=reasoning_effort,
            ),
            "context_tokens": context_tokens,
            "max_output_tokens": effective_output_tokens,
            "wire_schema_sha256": hashlib.sha256(
                canonical_json(wire_schema).encode("utf-8")
            ).hexdigest(),
        }
        if candidate is not None:
            controls["generation_candidate"] = candidate.manifest()
        request_timeout_seconds = timeout_seconds or settings.llm_timeout_seconds
        controls["timeout_seconds"] = request_timeout_seconds
        with httpx.Client(
            timeout=request_timeout_seconds,
            transport=transport,
            headers=endpoint.headers,
        ) as client:
            response = client.post(
                native_base_url + "/api/chat",
                json={
                    "model": endpoint.model,
                    "messages": adapted_messages,
                    "stream": False,
                    "keep_alive": "30s",
                    "format": wire_schema,
                    "options": {
                        "temperature": 0,
                        "num_ctx": context_tokens,
                        "num_predict": effective_output_tokens,
                        **(
                            {"stop": list(candidate.stop_sequences)}
                            if candidate is not None
                            and candidate.stop_sequences
                            else {}
                        ),
                    },
                    "think": native_think_control(
                        model=endpoint.model,
                        reasoning_effort=reasoning_effort,
                    ),
                },
            )
            response.raise_for_status()
            native_envelope = response.json()
        message = native_envelope["message"]
        prompt_tokens = native_envelope.get("prompt_eval_count")
        completion_tokens = native_envelope.get("eval_count")
        total_tokens = (
            prompt_tokens + completion_tokens
            if isinstance(prompt_tokens, int)
            and isinstance(completion_tokens, int)
            else None
        )
        return StructuredCompletionResult(
            envelope={
                "choices": [
                    {
                        "message": {
                            "content": message.get("content"),
                            "reasoning": message.get("thinking"),
                        },
                        "finish_reason": native_envelope.get("done_reason"),
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": total_tokens,
                },
            },
            protocol="ollama_native_chat",
            request_controls=controls,
        )

    controls = {
        "reasoning": reasoning_request_fields(settings),
        "max_output_tokens": max_output_tokens,
    }
    request_timeout_seconds = timeout_seconds or settings.llm_timeout_seconds
    controls["timeout_seconds"] = request_timeout_seconds
    with httpx.Client(
        timeout=request_timeout_seconds,
        transport=transport,
        headers=endpoint.headers,
    ) as client:
        response = client.post(
            endpoint.base_url + "/chat/completions",
            json={
                "model": endpoint.model,
                "temperature": 0,
                "max_tokens": max_output_tokens,
                **reasoning_request_fields(settings),
                "messages": messages,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema_name,
                        "strict": True,
                        "schema": response_schema,
                    },
                },
            },
        )
        response.raise_for_status()
        return StructuredCompletionResult(
            envelope=response.json(),
            protocol="openai_compatible_chat",
            request_controls=controls,
        )


def model_endpoint(settings: Settings, role: ModelRole) -> ModelEndpoint:
    """Resolve a role-specific endpoint without ever exposing its credential."""

    model_role = role
    model = role_model(settings, role)
    if model == "unconfigured":
        fallbacks: dict[ModelRole, tuple[ModelRole, ...]] = {
            "extraction": (),
            "verification": ("extraction",),
            "answer": ("extraction",),
            "coverage": ("answer", "extraction"),
            "embedding": (),
        }
        for fallback in fallbacks[role]:
            candidate = role_model(settings, fallback)
            if candidate != "unconfigured":
                model = candidate
                model_role = fallback
                break

    location = getattr(settings, f"{role}_provider_location")
    explicit_base_url = getattr(settings, f"{role}_base_url")
    if explicit_base_url is None and model_role != role:
        explicit_base_url = getattr(settings, f"{model_role}_base_url")
        location = getattr(settings, f"{model_role}_provider_location")
    base_url = (explicit_base_url or settings.llm_base_url).rstrip("/")

    secret = getattr(settings, f"{role}_api_key")
    if secret is None and model_role != role:
        secret = getattr(settings, f"{model_role}_api_key")
    api_key = secret.get_secret_value() if secret is not None else None

    if location == "remote" and not settings.remote_processing_enabled:
        raise ProviderPolicyError(
            f"Remote {role} processing is configured but VRAG_REMOTE_PROCESSING_ENABLED "
            "is false. External processing must be explicitly opted into."
        )
    parsed = urlparse(base_url)
    loopback = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    cloud_model = model.endswith(("-cloud", ":cloud"))
    if settings.local_inference_only and (
        location != "local" or not loopback or cloud_model
    ):
        raise ProviderPolicyError(
            f"Local-only mode blocked the {role} provider. Use a loopback endpoint "
            "and a non-cloud local model; off-device fallback is prohibited."
        )
    generation_candidate = generation_candidate_for_model(model)
    profile = (
        generation_candidate.manifest()
        if generation_candidate is not None
        else profile_provenance(settings)
    )
    return ModelEndpoint(
        role=role,
        location=location,
        base_url=base_url,
        model=model,
        api_key=api_key,
        profile=profile,
    )


def provider_provenance(settings: Settings) -> dict[str, object]:
    """Return credential-free provider configuration for durable run provenance."""

    roles: dict[str, object] = {}
    for role in ("extraction", "verification", "answer", "coverage", "embedding"):
        try:
            roles[role] = model_endpoint(settings, role).public_provenance()
        except ProviderPolicyError:
            roles[role] = {
                "role": role,
                "location": getattr(settings, f"{role}_provider_location"),
                "base_url": (
                    getattr(settings, f"{role}_base_url") or settings.llm_base_url
                ).rstrip("/"),
                "model": getattr(settings, f"{role}_model"),
                "blocked_without_opt_in": True,
            }
    return {
        "remote_processing_enabled": settings.remote_processing_enabled,
        "local_inference_only": settings.local_inference_only,
        "generation_profile": profile_provenance(settings),
        "roles": roles,
    }
