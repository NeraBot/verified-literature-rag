from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pypdf import PdfReader


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BenchmarkPaper(_StrictModel):
    paper_id: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_count: int = Field(gt=0)

    @model_validator(mode="after")
    def source_is_a_basename(self) -> BenchmarkPaper:
        if Path(self.source_file).name != self.source_file:
            raise ValueError("source_file must be a basename")
        return self


class ParserBenchmarkManifest(_StrictModel):
    protocol: Literal["parser_benchmark_manifest_v1"]
    benchmark_id: str = Field(min_length=1)
    split: Literal["development", "promotion"]
    status: Literal["frozen"]
    frozen_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    source_authority: Literal["original_pdf_only"]
    gold_file: str = Field(min_length=1)
    gold_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    papers: list[BenchmarkPaper] = Field(min_length=1)
    policies: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def identities_are_unique(self) -> ParserBenchmarkManifest:
        paper_ids = [paper.paper_id for paper in self.papers]
        source_files = [paper.source_file for paper in self.papers]
        source_hashes = [paper.sha256 for paper in self.papers]
        if len(paper_ids) != len(set(paper_ids)):
            raise ValueError("paper IDs must be unique")
        if len(source_files) != len(set(source_files)):
            raise ValueError("source files must be unique")
        if len(source_hashes) != len(set(source_hashes)):
            raise ValueError("source checksums must be unique")
        if Path(self.gold_file).name != self.gold_file:
            raise ValueError("gold_file must be a basename")
        return self


def load_benchmark_manifest(path: Path) -> ParserBenchmarkManifest:
    return ParserBenchmarkManifest.model_validate_json(
        path.read_text(encoding="utf-8")
    )


def validate_benchmark_manifest(
    manifest: ParserBenchmarkManifest,
    source_root: Path,
    *,
    development_manifest: ParserBenchmarkManifest | None = None,
) -> dict[str, object]:
    gold = source_root / manifest.gold_file
    if not gold.is_file():
        raise ValueError(f"missing benchmark gold: {gold}")
    if _file_sha256(gold) != manifest.gold_sha256:
        raise ValueError(f"gold checksum mismatch: {manifest.gold_file}")

    development_hashes = (
        {paper.sha256 for paper in development_manifest.papers}
        if development_manifest is not None
        else set()
    )
    if manifest.split == "promotion" and not development_manifest:
        raise ValueError(
            "promotion validation requires the frozen development manifest"
        )

    papers: list[dict[str, object]] = []
    for paper in manifest.papers:
        source = source_root / paper.source_file
        if not source.is_file():
            raise ValueError(f"missing source PDF: {source}")
        digest = _file_sha256(source)
        if digest != paper.sha256:
            raise ValueError(f"source checksum mismatch: {paper.source_file}")
        page_count = len(PdfReader(source).pages)
        if page_count != paper.page_count:
            raise ValueError(f"source page-count mismatch: {paper.source_file}")
        if manifest.split == "promotion" and digest in development_hashes:
            raise ValueError(
                f"promotion source overlaps development: {paper.source_file}"
            )
        papers.append(
            {
                "paper_id": paper.paper_id,
                "source_file": paper.source_file,
                "sha256": digest,
                "page_count": page_count,
            }
        )
    return {
        "benchmark_id": manifest.benchmark_id,
        "split": manifest.split,
        "paper_count": len(papers),
        "gold_sha256": manifest.gold_sha256,
        "development_overlap_count": 0,
        "papers": papers,
    }


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()
