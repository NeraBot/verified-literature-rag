from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

GENERATION_CANDIDATE_POLICY = "p2.7b-generation-candidates-v1"


@dataclass(frozen=True)
class GenerationCandidate:
    candidate_id: str
    hardware_tier: Literal["portable", "standard", "workstation"]
    model: str
    quantization: str
    expected_download_bytes: int
    registry_digest_prefix: str
    license_id: str
    license_url: str
    minimum_ollama_version: str | None
    context_tokens: int
    max_output_tokens: int
    prompt_adapter: str
    reasoning_effort: Literal["high"] = "high"
    native_think: bool | str = False
    control_messages: tuple[tuple[str, str], ...] = ()
    stop_sequences: tuple[str, ...] = ()
    resolved_artifact_digest: str | None = None
    status: Literal["candidate"] = "candidate"

    def manifest(self) -> dict[str, object]:
        return {
            "policy_version": GENERATION_CANDIDATE_POLICY,
            **asdict(self),
            "reasoning_invariant": "high",
            "artifact_identity_status": (
                "resolved"
                if self.resolved_artifact_digest is not None
                else "must_resolve_before_scoring"
            ),
        }


GENERATION_CANDIDATES: dict[str, GenerationCandidate] = {
    "phi-4-mini-portable-v1": GenerationCandidate(
        candidate_id="phi-4-mini-portable-v1",
        hardware_tier="portable",
        model="phi4-mini:3.8b-q4_K_M",
        quantization="Q4_K_M",
        expected_download_bytes=2_500_000_000,
        registry_digest_prefix="78fad5d182a7",
        license_id="MIT",
        license_url="https://ollama.com/library/phi4-mini:3.8b-q4_K_M",
        minimum_ollama_version="0.5.13",
        context_tokens=4096,
        max_output_tokens=2048,
        prompt_adapter="phi4-mini-source-ledger-v1",
    ),
    "granite-3.3-standard-v1": GenerationCandidate(
        candidate_id="granite-3.3-standard-v1",
        hardware_tier="standard",
        model="granite3.3:8b",
        quantization="Q4_K_M",
        expected_download_bytes=4_900_000_000,
        registry_digest_prefix="fd429f23b909",
        license_id="Apache-2.0",
        license_url="https://ollama.com/library/granite3.3:8b",
        # Ollama does not publish a tag-specific minimum on the model page.
        # The clean-machine preflight must resolve this before certification.
        minimum_ollama_version=None,
        context_tokens=8192,
        max_output_tokens=2048,
        prompt_adapter="granite-3.3-source-ledger-v1",
        control_messages=(("control", "thinking"),),
    ),
    "mistral-small-3.2-workstation-v1": GenerationCandidate(
        candidate_id="mistral-small-3.2-workstation-v1",
        hardware_tier="workstation",
        model="mistral-small3.2:24b-instruct-2506-q4_K_M",
        quantization="Q4_K_M",
        expected_download_bytes=15_000_000_000,
        registry_digest_prefix="5a408ab55df5",
        license_id="Apache-2.0",
        license_url=(
            "https://ollama.com/library/"
            "mistral-small3.2:24b-instruct-2506-q4_K_M"
        ),
        # As above, certification must record a measured compatible version.
        minimum_ollama_version=None,
        context_tokens=8192,
        max_output_tokens=2048,
        prompt_adapter="mistral-small-3.2-source-ledger-v1",
    ),
}

_CANDIDATES_BY_MODEL = {
    candidate.model.casefold(): candidate
    for candidate in GENERATION_CANDIDATES.values()
}


def generation_candidate_for_model(
    model: str,
) -> GenerationCandidate | None:
    return _CANDIDATES_BY_MODEL.get(model.casefold())


def adapt_candidate_messages(
    candidate: GenerationCandidate,
    messages: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Apply a narrow model adapter without changing the common schema."""
    adapted = [dict(message) for message in messages]
    rigor = (
        "Use high reasoning rigor internally. Verify every atomic statement "
        "against the supplied evidence and return only the required JSON "
        "schema within the bounded output budget."
    )
    for message in adapted:
        if message.get("role") == "system":
            message["content"] = f"{message.get('content', '').rstrip()} {rigor}"
            break
    else:
        adapted.insert(0, {"role": "system", "content": rigor})
    if candidate.control_messages:
        insertion = next(
            (
                index + 1
                for index, message in enumerate(adapted)
                if message.get("role") == "system"
            ),
            0,
        )
        for role, content in reversed(candidate.control_messages):
            adapted.insert(insertion, {"role": role, "content": content})
    return adapted
