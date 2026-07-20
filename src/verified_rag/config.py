from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


ReviewerPolicy = Literal[
    "local_only",
    "remote_allowed",
    "remote_with_confirmation",
    "review_optional",
]


class Settings(BaseSettings):
    """Runtime settings; secrets remain outside SQLite and source control."""

    model_config = SettingsConfigDict(
        env_prefix="VRAG_",
        env_file=".env",
        extra="ignore",
        frozen=True,
    )

    data_dir: Path = Field(default=Path("data"))
    max_upload_bytes: int = Field(default=100 * 1024 * 1024, gt=0)
    max_pdf_pages: int = Field(default=1000, gt=0)
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=100)
    upload_chunk_bytes: int = Field(default=1024 * 1024, ge=4096)
    reviewer_policy: ReviewerPolicy = "local_only"
    worker_lease_seconds: int = Field(default=300, ge=15)
    worker_max_retries: int = Field(default=2, ge=0)
    auto_recover_interrupted_runs: bool = True
    grobid_url: str = "http://127.0.0.1:8070"
    grobid_timeout_seconds: float = Field(default=180.0, gt=0)
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    extraction_model: str = "unconfigured"
    verification_model: str = "unconfigured"
    answer_model: str = "unconfigured"
    llm_timeout_seconds: float = Field(default=300.0, gt=0)
    verification_max_output_tokens: int = Field(default=512, ge=128, le=4096)
    answer_max_output_tokens: int = Field(default=768, ge=128, le=4096)

    @model_validator(mode="after")
    def lease_outlasts_parser_request(self) -> "Settings":
        if self.worker_lease_seconds <= self.grobid_timeout_seconds + 15:
            raise ValueError(
                "worker_lease_seconds must exceed grobid_timeout_seconds by more than 15 seconds"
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

    def ensure_storage_layout(self) -> None:
        root = self.data_dir.resolve()
        for relative in (
            "pdfs",
            "page-images",
            "index",
            "staged/uploads",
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
    },
    "embedding": {"model": "unconfigured", "revision": "unconfigured"},
    "retrieval": {"index": "lancedb", "fusion": "rrf", "version": "v1"},
    "chunking": {"strategy": "section_then_tokens", "tokens": 800, "overlap": 100},
}


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def default_config_version(config: object = DEFAULT_CONFIG) -> str:
    digest = hashlib.sha256(canonical_json(config).encode("utf-8")).hexdigest()
    return f"cfg-{digest[:16]}"
