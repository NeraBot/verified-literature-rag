from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from verified_rag.config import ProviderLocation, Settings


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

    def public_provenance(self) -> dict[str, str]:
        return {
            "role": self.role,
            "location": self.location,
            "base_url": self.base_url,
            "model": self.model,
        }


def model_endpoint(settings: Settings, role: ModelRole) -> ModelEndpoint:
    """Resolve a role-specific endpoint without ever exposing its credential."""

    model_role = role
    model = getattr(settings, f"{role}_model")
    if model == "unconfigured":
        fallbacks: dict[ModelRole, tuple[ModelRole, ...]] = {
            "extraction": (),
            "verification": ("extraction",),
            "answer": ("extraction",),
            "coverage": ("answer", "extraction"),
            "embedding": (),
        }
        for fallback in fallbacks[role]:
            candidate = getattr(settings, f"{fallback}_model")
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
    return ModelEndpoint(
        role=role,
        location=location,
        base_url=base_url,
        model=model,
        api_key=api_key,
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
        "roles": roles,
    }
