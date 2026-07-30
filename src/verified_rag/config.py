from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ReviewerPolicy = Literal[
    "local_only",
    "remote_allowed",
    "remote_with_confirmation",
    "review_optional",
]
ProviderLocation = Literal["local", "remote"]
DoclingRoutingPolicy = Literal["page-recall-v1", "region-value-v2"]
DoclingExecutionProfile = Literal["auto", "cpu", "cuda"]
DoclingFormulaExecutionProfile = Literal["same", "cpu"]
DoclingRuntimeProfile = Literal[
    "custom",
    "portable-cpu-8g-v1",
    "accelerated-hybrid-8g-v1",
]


DOCLING_RUNTIME_PROFILES: dict[str, dict[str, object]] = {
    "portable-cpu-8g-v1": {
        "worker_lease_seconds": 7320,
        "docling_enabled": True,
        "docling_timeout_seconds": 7260.0,
        "docling_document_timeout_seconds": 7200.0,
        "docling_memory_mb": 8192,
        "docling_execution_profile": "cpu",
        "docling_formula_execution_profile": "cpu",
        "docling_allow_cpu_fallback": False,
        "docling_segment_max_pages": 1,
        "docling_worker_batch_max_pages": 100,
        "docling_routing_policy": "region-value-v2",
    },
    "accelerated-hybrid-8g-v1": {
        "worker_lease_seconds": 7320,
        "docling_enabled": True,
        "docling_timeout_seconds": 7260.0,
        "docling_document_timeout_seconds": 7200.0,
        "docling_memory_mb": 8192,
        "docling_execution_profile": "cuda",
        "docling_formula_execution_profile": "cpu",
        "docling_allow_cpu_fallback": False,
        "docling_segment_max_pages": 1,
        "docling_worker_batch_max_pages": 100,
        "docling_routing_policy": "region-value-v2",
    },
}


class Settings(BaseSettings):
    """Runtime settings; secrets remain outside SQLite and source control."""

    model_config = SettingsConfigDict(
        env_prefix="VRAG_",
        env_file=".env",
        extra="ignore",
        frozen=True,
    )

    data_dir: Path = Field(default=Path("data"))
    health_corpus_dir: Path = Field(default=Path("data/health-corpus"))
    max_upload_bytes: int = Field(default=100 * 1024 * 1024, gt=0)
    max_pdf_pages: int = Field(default=1000, gt=0)
    pdf_probe_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    pdf_probe_memory_mb: int = Field(default=512, ge=128, le=4096)
    pdf_probe_max_output_bytes: int = Field(default=64 * 1024, ge=4096, le=1024 * 1024)
    pdf_render_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    pdf_render_memory_mb: int = Field(default=1024, ge=256, le=8192)
    pdf_render_max_pixels: int = Field(default=40_000_000, ge=1_000_000)
    pdf_render_max_output_bytes: int = Field(default=32 * 1024 * 1024, ge=1024 * 1024)
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=100)
    upload_chunk_bytes: int = Field(default=1024 * 1024, ge=4096)
    reviewer_policy: ReviewerPolicy = "local_only"
    worker_lease_seconds: int = Field(default=300, ge=15)
    worker_max_retries: int = Field(default=2, ge=0)
    auto_recover_interrupted_runs: bool = True
    grobid_url: str = "http://127.0.0.1:8070"
    grobid_timeout_seconds: float = Field(default=180.0, gt=0)
    grobid_managed_sidecar_enabled: bool = True
    grobid_sidecar_dir: Path | None = None
    grobid_sidecar_startup_seconds: float = Field(default=90.0, gt=0, le=300)
    grobid_sidecar_memory_mb: int = Field(default=4096, ge=1024, le=8192)
    grobid_sidecar_log_max_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024 * 1024,
        le=256 * 1024 * 1024,
    )
    grobid_docker_startup_seconds: float = Field(default=180.0, gt=0, le=600)
    grobid_docker_pull_seconds: float = Field(default=1800.0, gt=30, le=7200)
    grobid_docker_memory_mb: int = Field(default=8192, ge=4096, le=32768)
    grobid_docker_cpus: float = Field(default=2.0, gt=0, le=64)
    parser_max_output_bytes: int = Field(default=128 * 1024 * 1024, ge=1024 * 1024)
    docling_enabled: bool = False
    docling_timeout_seconds: float = Field(default=600.0, gt=0, le=7260)
    docling_document_timeout_seconds: float = Field(default=540.0, gt=0, le=7200)
    docling_memory_mb: int = Field(default=8192, ge=1024, le=32768)
    docling_max_output_bytes: int = Field(default=256 * 1024 * 1024, ge=1024 * 1024)
    docling_short_document_full_scan_pages: int = Field(default=6, ge=0, le=50)
    docling_neighbor_pages: int = Field(default=1, ge=0, le=2)
    docling_max_routed_pages: int = Field(default=100, ge=1, le=1000)
    docling_routing_policy: DoclingRoutingPolicy = "region-value-v2"
    docling_runtime_profile: DoclingRuntimeProfile = "custom"
    docling_execution_profile: DoclingExecutionProfile = "auto"
    docling_formula_execution_profile: DoclingFormulaExecutionProfile = "same"
    docling_cuda_device: int = Field(default=0, ge=0, le=32)
    docling_allow_cpu_fallback: bool = True
    docling_segment_max_pages: int = Field(default=8, ge=1, le=100)
    docling_worker_batch_max_pages: int = Field(default=8, ge=1, le=100)
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    remote_processing_enabled: bool = False
    local_inference_only: bool = True
    require_selected_generation_profile: bool = False
    local_model_profile: str = "custom"
    extraction_provider_location: ProviderLocation = "local"
    verification_provider_location: ProviderLocation = "local"
    answer_provider_location: ProviderLocation = "local"
    coverage_provider_location: ProviderLocation = "local"
    embedding_provider_location: ProviderLocation = "local"
    extraction_base_url: str | None = None
    verification_base_url: str | None = None
    answer_base_url: str | None = None
    coverage_base_url: str | None = None
    embedding_base_url: str | None = None
    extraction_api_key: SecretStr | None = Field(default=None, exclude=True)
    verification_api_key: SecretStr | None = Field(default=None, exclude=True)
    answer_api_key: SecretStr | None = Field(default=None, exclude=True)
    coverage_api_key: SecretStr | None = Field(default=None, exclude=True)
    embedding_api_key: SecretStr | None = Field(default=None, exclude=True)
    extraction_model: str = "unconfigured"
    verification_model: str = "unconfigured"
    answer_model: str = "unconfigured"
    coverage_model: str = "unconfigured"
    embedding_model: str = "bge-m3"
    embedding_batch_size: int = Field(default=16, ge=1, le=256)
    llm_timeout_seconds: float = Field(default=1800.0, gt=0)
    extraction_max_output_tokens: int = Field(default=2048, ge=512, le=8192)
    verification_max_output_tokens: int = Field(default=512, ge=128, le=4096)
    verification_batch_size: int = Field(default=4, ge=1, le=20)
    answer_max_output_tokens: int = Field(default=768, ge=128, le=4096)
    adjudication_max_output_tokens: int = Field(default=4096, ge=512, le=8192)
    coverage_max_output_tokens: int = Field(default=768, ge=128, le=4096)
    coverage_batch_size: int = Field(default=5, ge=1, le=20)
    coverage_candidate_limit: int = Field(default=20, ge=1, le=100)
    coverage_synthesis_limit: int = Field(default=10, ge=1, le=50)
    coverage_evidence_chars: int = Field(default=2400, ge=400, le=12000)
    corpus_ledger_per_paper_limit: int = Field(default=5, ge=1, le=50)
    corpus_ledger_total_limit: int = Field(default=30, ge=1, le=200)
    extraction_unit_max_chars: int = Field(default=12000, ge=1000, le=100000)
    extraction_evidence_batch_size: int = Field(default=16, ge=1, le=100)
    extraction_request_timeout_seconds: float = Field(default=180.0, gt=0, le=1800)
    extraction_document_budget_seconds: float = Field(default=1200.0, gt=0, le=7200)

    @model_validator(mode="before")
    @classmethod
    def apply_locked_docling_runtime_profile(cls, values: object) -> object:
        if not isinstance(values, dict):
            return values
        profile = values.get("docling_runtime_profile", "custom")
        locked = DOCLING_RUNTIME_PROFILES.get(str(profile))
        if locked is None:
            return values
        resolved = dict(values)
        resolved.update(locked)
        return resolved

    @model_validator(mode="after")
    def lease_outlasts_parser_request(self) -> Settings:
        if (
            self.extraction_document_budget_seconds
            < self.extraction_request_timeout_seconds
        ):
            raise ValueError(
                "extraction_document_budget_seconds must be at least "
                "extraction_request_timeout_seconds"
            )
        if self.worker_lease_seconds <= self.grobid_timeout_seconds + 15:
            raise ValueError(
                "worker_lease_seconds must exceed grobid_timeout_seconds by more than 15 seconds"
            )
        if (
            self.docling_enabled
            and self.worker_lease_seconds <= self.docling_timeout_seconds + 15
        ):
            raise ValueError(
                "worker_lease_seconds must exceed docling_timeout_seconds by more than 15 seconds when Docling is enabled"
            )
        if (
            self.docling_enabled
            and self.docling_document_timeout_seconds >= self.docling_timeout_seconds
        ):
            raise ValueError(
                "docling_document_timeout_seconds must be shorter than docling_timeout_seconds"
            )
        return self

    @computed_field
    @property
    def database_path(self) -> Path:
        return self.data_dir.resolve() / "app.db"

    @property
    def pdf_dir(self) -> Path:
        return self.data_dir.resolve() / "pdfs"

    @property
    def staged_upload_dir(self) -> Path:
        return self.data_dir.resolve() / "staged" / "uploads"

    @property
    def staged_run_dir(self) -> Path:
        return self.data_dir.resolve() / "staged"

    @property
    def corpus_index_dir(self) -> Path:
        return self.data_dir.resolve() / "index" / "corpus"

    def ensure_storage_layout(self) -> None:
        root = self.data_dir.resolve()
        for relative in (
            "pdfs",
            "page-images",
            "index",
            "staged/uploads",
            "local-models",
            "logs",
            "exports",
        ):
            (root / relative).mkdir(parents=True, exist_ok=True)


DEFAULT_CONFIG = {
    "parser": {
        "name": "grobid",
        "version": "unconfigured",
        "ocr": "unconfigured",
        "table_extraction": "unconfigured",
    },
    "extraction_model": {
        "endpoint": "http://127.0.0.1:11434/v1",
        "model": "unconfigured",
        "revision": "unconfigured",
        "quantization": "unconfigured",
        "temperature": 0,
    },
    "reviewer_model": {
        "policy": "local_only",
        "model": "unconfigured",
        "revision": "unconfigured",
    },
    "prompt_versions": {
        "document_boundary": "v1",
        "extraction": "v1",
        "verification": "v1",
        "single_paper_answer": "v1",
        "paper_relevance": "v1",
    },
    "embedding": {"model": "bge-m3", "revision": "unconfigured"},
    "retrieval": {"index": "lancedb", "fusion": "rrf", "version": "v1"},
    "chunking": {"strategy": "section_then_tokens", "tokens": 800, "overlap": 100},
}


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def default_config_version(config: object = DEFAULT_CONFIG) -> str:
    digest = hashlib.sha256(canonical_json(config).encode("utf-8")).hexdigest()
    return f"cfg-{digest[:16]}"
