from __future__ import annotations

import ctypes
import json
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import httpx

if TYPE_CHECKING:
    from verified_rag.config import Settings


ProfileStatus = Literal["candidate", "certified", "retired"]
GENERATION_PROFILE_POLICY_VERSION = "access-equity-profile-v1"


@dataclass(frozen=True)
class LocalModelProfile:
    profile_id: str
    label: str
    model: str
    quantization: str
    download_bytes: int
    minimum_system_memory_bytes: int
    recommended_system_memory_bytes: int
    context_tokens: int
    extraction_unit_max_chars: int
    extraction_evidence_batch_size: int
    verification_batch_size: int
    coverage_batch_size: int
    extraction_claim_passes: tuple[tuple[str, ...], ...]
    max_output_tokens: dict[str, int]
    reasoning_effort: Literal["high"] = "high"
    artifact_digest: str | None = None
    status: ProfileStatus = "candidate"
    cpu_supported: bool = True
    max_parallel_requests: int = 1
    max_loaded_models: int = 1

    def manifest(self) -> dict[str, object]:
        return {
            "policy_version": GENERATION_PROFILE_POLICY_VERSION,
            **asdict(self),
        }


GIB = 1024**3

LOCAL_MODEL_PROFILES: dict[str, LocalModelProfile] = {
    "portable-8g-system-v1": LocalModelProfile(
        profile_id="portable-8g-system-v1",
        label="Portable 8 GB system",
        model="qwen3.5:4b-q4_K_M",
        quantization="q4_K_M",
        download_bytes=3_400_000_000,
        minimum_system_memory_bytes=8 * GIB,
        recommended_system_memory_bytes=10 * GIB,
        context_tokens=16384,
        extraction_unit_max_chars=5000,
        extraction_evidence_batch_size=2,
        verification_batch_size=1,
        coverage_batch_size=2,
        extraction_claim_passes=(
            ("problem", "method", "dataset"),
            ("limitation", "key_result"),
        ),
        max_output_tokens={
            "extraction": 8192,
            "verification": 6144,
            "answer": 6144,
            "adjudication": 8192,
            "coverage": 6144,
        },
    ),
    "standard-16g-system-v1": LocalModelProfile(
        profile_id="standard-16g-system-v1",
        label="Standard 16 GB system",
        model="qwen3.5:9b-q4_K_M",
        quantization="q4_K_M",
        download_bytes=6_600_000_000,
        minimum_system_memory_bytes=16 * GIB,
        recommended_system_memory_bytes=20 * GIB,
        context_tokens=32768,
        extraction_unit_max_chars=9000,
        extraction_evidence_batch_size=3,
        verification_batch_size=2,
        coverage_batch_size=3,
        extraction_claim_passes=(
            ("problem", "method", "dataset", "limitation", "key_result"),
        ),
        max_output_tokens={
            "extraction": 16384,
            "verification": 12288,
            "answer": 12288,
            "adjudication": 16384,
            "coverage": 12288,
        },
    ),
    "workstation-32g-system-v1": LocalModelProfile(
        profile_id="workstation-32g-system-v1",
        label="Workstation 32 GB system",
        model="qwen3.5:27b-q4_K_M",
        quantization="q4_K_M",
        download_bytes=17_000_000_000,
        minimum_system_memory_bytes=32 * GIB,
        recommended_system_memory_bytes=40 * GIB,
        context_tokens=65536,
        extraction_unit_max_chars=16000,
        extraction_evidence_batch_size=6,
        verification_batch_size=4,
        coverage_batch_size=5,
        extraction_claim_passes=(
            ("problem", "method", "dataset", "limitation", "key_result"),
        ),
        max_output_tokens={
            "extraction": 24576,
            "verification": 16384,
            "answer": 16384,
            "adjudication": 24576,
            "coverage": 16384,
        },
    ),
}


def selection_path(settings: Settings) -> Path:
    return settings.data_dir.resolve() / "local-models" / "selection.json"


def selected_profile_id(settings: Settings) -> str:
    configured = settings.local_model_profile
    if configured != "custom":
        return configured
    path = selection_path(settings)
    if not path.is_file():
        return "custom"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "custom"
    selected = payload.get("selected_profile_id")
    return selected if selected in LOCAL_MODEL_PROFILES else "custom"


def selected_profile(settings: Settings) -> LocalModelProfile | None:
    return LOCAL_MODEL_PROFILES.get(selected_profile_id(settings))


def role_model(settings: Settings, role: str) -> str:
    profile = selected_profile(settings)
    if profile is not None and role != "embedding":
        return profile.model
    return str(getattr(settings, f"{role}_model"))


def role_max_output_tokens(settings: Settings, role: str) -> int:
    profile = selected_profile(settings)
    if profile is None:
        return int(getattr(settings, f"{role}_max_output_tokens"))
    return int(profile.max_output_tokens[role])


def adaptive_setting(settings: Settings, name: str) -> int:
    profile = selected_profile(settings)
    if profile is None:
        return int(getattr(settings, name))
    return int(getattr(profile, name))


def reasoning_request_fields(settings: Settings) -> dict[str, object]:
    profile = selected_profile(settings)
    if profile is None:
        return {}
    return {
        "reasoning_effort": profile.reasoning_effort,
        "options": {"num_ctx": profile.context_tokens},
    }


def extraction_claim_passes(settings: Settings) -> tuple[tuple[str, ...], ...]:
    profile = selected_profile(settings)
    if profile is None:
        return (
            ("problem", "method", "dataset", "limitation", "key_result"),
        )
    return profile.extraction_claim_passes


def profile_provenance(settings: Settings) -> dict[str, object]:
    profile = selected_profile(settings)
    if profile is None:
        return {
            "policy_version": GENERATION_PROFILE_POLICY_VERSION,
            "profile_id": "custom",
            "reasoning_invariant": "maximum",
        }
    return {
        **profile.manifest(),
        "reasoning_invariant": "maximum",
    }


def _total_memory_bytes() -> int:
    if os.name == "nt":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("memory_load", ctypes.c_ulong),
                ("total_physical", ctypes.c_ulonglong),
                ("available_physical", ctypes.c_ulonglong),
                ("total_page_file", ctypes.c_ulonglong),
                ("available_page_file", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("available_virtual", ctypes.c_ulonglong),
                ("available_extended_virtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.total_physical)
    page_size = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 0
    pages = os.sysconf("SC_PHYS_PAGES") if hasattr(os, "sysconf") else 0
    return int(page_size * pages)


def hardware_snapshot(settings: Settings) -> dict[str, int]:
    disk = shutil.disk_usage(settings.data_dir.resolve().anchor or ".")
    return {
        "total_system_memory_bytes": _total_memory_bytes(),
        "available_disk_bytes": int(disk.free),
    }


def recommend_profile(settings: Settings) -> LocalModelProfile:
    total = hardware_snapshot(settings)["total_system_memory_bytes"]
    compatible = [
        profile
        for profile in LOCAL_MODEL_PROFILES.values()
        if profile.minimum_system_memory_bytes <= total
    ]
    return max(
        compatible or [LOCAL_MODEL_PROFILES["portable-8g-system-v1"]],
        key=lambda item: item.minimum_system_memory_bytes,
    )


class LocalModelManager:
    """Manage explicit local model installation without handling user content."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.settings = settings
        self.transport = transport

    @property
    def ollama_base_url(self) -> str:
        base = self.settings.llm_base_url.rstrip("/")
        return base.removesuffix("/v1")

    def inventory(self, *, probe: bool = True) -> dict[str, object]:
        installed: dict[str, dict[str, object]] = {}
        reachable: bool | None = None
        if probe:
            try:
                with httpx.Client(
                    timeout=3.0, transport=self.transport
                ) as client:
                    response = client.get(self.ollama_base_url + "/api/tags")
                    response.raise_for_status()
                    for item in response.json().get("models", []):
                        installed[str(item.get("name"))] = item
                reachable = True
            except (httpx.HTTPError, ValueError, TypeError):
                reachable = False
        selected = selected_profile_id(self.settings)
        recommended = recommend_profile(self.settings)
        profiles = []
        for profile in LOCAL_MODEL_PROFILES.values():
            item = profile.manifest()
            installed_item = installed.get(profile.model)
            item.update(
                {
                    "installed": installed_item is not None,
                    "installed_digest": (
                        installed_item.get("digest")
                        if installed_item is not None
                        else None
                    ),
                    "installed_size": (
                        installed_item.get("size")
                        if installed_item is not None
                        else None
                    ),
                    "selected": selected == profile.profile_id,
                    "compatible": (
                        profile.minimum_system_memory_bytes
                        <= hardware_snapshot(self.settings)[
                            "total_system_memory_bytes"
                        ]
                    ),
                }
            )
            profiles.append(item)
        return {
            "format": "verified-rag-local-model-inventory-v1",
            "local_only": self.settings.local_inference_only,
            "provider_reachable": reachable,
            "selected_profile_id": selected,
            "recommended_profile_id": recommended.profile_id,
            "hardware": hardware_snapshot(self.settings),
            "profiles": profiles,
        }

    def select(self, profile_id: str) -> dict[str, object]:
        profile = LOCAL_MODEL_PROFILES.get(profile_id)
        if profile is None:
            raise ValueError(f"Unknown local model profile: {profile_id}")
        path = selection_path(self.settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "format": "verified-rag-local-model-selection-v1",
            "selected_profile_id": profile_id,
            "profile": profile.manifest(),
        }
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
        return payload

    def install(self, profile_id: str) -> dict[str, object]:
        profile = LOCAL_MODEL_PROFILES.get(profile_id)
        if profile is None:
            raise ValueError(f"Unknown local model profile: {profile_id}")
        with httpx.Client(
            timeout=None, transport=self.transport
        ) as client:
            response = client.post(
                self.ollama_base_url + "/api/pull",
                json={"model": profile.model, "stream": False},
            )
            response.raise_for_status()
            result = response.json()
        return {
            "profile_id": profile_id,
            "model": profile.model,
            "result": result,
        }

    def install_all(self) -> dict[str, object]:
        return {
            "format": "verified-rag-local-model-install-all-v1",
            "installations": [
                self.install(profile_id)
                for profile_id in LOCAL_MODEL_PROFILES
            ],
        }

    def remove(self, profile_id: str) -> dict[str, object]:
        profile = LOCAL_MODEL_PROFILES.get(profile_id)
        if profile is None:
            raise ValueError(f"Unknown local model profile: {profile_id}")
        if selected_profile_id(self.settings) == profile_id:
            raise ValueError(
                "Select another local model profile before removing the active one."
            )
        with httpx.Client(
            timeout=30.0, transport=self.transport
        ) as client:
            response = client.request(
                "DELETE",
                self.ollama_base_url + "/api/delete",
                json={"model": profile.model},
            )
            response.raise_for_status()
        return {
            "profile_id": profile_id,
            "model": profile.model,
            "removed": True,
        }
