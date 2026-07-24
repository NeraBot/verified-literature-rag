from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pypdf import PdfReader


ParserGoldKind = Literal[
    "table",
    "formula",
    "algorithm",
    "figure",
    "chart",
    "prose",
]


class StrictGoldModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SpecialistReview(StrictGoldModel):
    decision: str = Field(min_length=1)
    notes: str = ""


class GoldItemProvenance(StrictGoldModel):
    codex_ids: list[str] = Field(default_factory=list)
    claude_ids: list[str] = Field(default_factory=list)
    relationships: list[str] = Field(default_factory=list)
    human_decisions: list[str] = Field(min_length=1)
    adjudicator_notes: list[str] = Field(default_factory=list)
    specialist_review: SpecialistReview | None = None

    @model_validator(mode="after")
    def source_identity_is_present(self) -> GoldItemProvenance:
        if not self.codex_ids and not self.claude_ids:
            raise ValueError("gold provenance requires at least one source object")
        return self


class ParserGoldItem(StrictGoldModel):
    item_id: str = Field(min_length=1)
    kind: ParserGoldKind
    pages: list[int] = Field(min_length=1)
    label: str = Field(min_length=1)
    description: str = Field(min_length=1)
    checks: list[str] = Field(min_length=1)
    exact_transcription: str | None = None
    caption_transcription: str | None = None
    coordinates: str | None = None
    confidence: Literal["High", "Medium", "Low"] | None = None
    review_status: Literal["human_adjudicated"]
    provenance: GoldItemProvenance

    @model_validator(mode="after")
    def lists_are_canonical(self) -> ParserGoldItem:
        if self.pages != sorted(set(self.pages)):
            raise ValueError("gold pages must be sorted and unique")
        if self.checks != sorted(set(self.checks)):
            raise ValueError("gold checks must be sorted and unique")
        return self


class ParserGoldPaper(StrictGoldModel):
    paper_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_count: int = Field(gt=0)
    items: list[ParserGoldItem] = Field(min_length=1)

    @model_validator(mode="after")
    def item_ids_and_pages_are_valid(self) -> ParserGoldPaper:
        if Path(self.source_file).name != self.source_file:
            raise ValueError("source_file must be a basename")
        item_ids = [item.item_id for item in self.items]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError(f"duplicate item IDs in {self.paper_id}")
        if any(
            page < 1 or page > self.page_count
            for item in self.items
            for page in item.pages
        ):
            raise ValueError(f"gold page outside {self.source_file}")
        return self


class ParserGoldV2(StrictGoldModel):
    protocol: Literal["parser_gold_v2"]
    gold_id: str = Field(min_length=1)
    status: Literal["human_adjudicated_promoted"]
    promoted_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    adjudicator: str = Field(min_length=1)
    source_authority: Literal["original_pdf_only"]
    parser_artifacts_consulted: Literal[False]
    taxonomy: list[ParserGoldKind] = Field(min_length=1)
    policies: dict[str, str] = Field(min_length=1)
    provenance: dict[str, object] = Field(min_length=1)
    papers: list[ParserGoldPaper] = Field(min_length=1)

    @model_validator(mode="after")
    def corpus_identity_is_unique(self) -> ParserGoldV2:
        paper_ids = [paper.paper_id for paper in self.papers]
        source_files = [paper.source_file for paper in self.papers]
        item_ids = [
            item.item_id for paper in self.papers for item in paper.items
        ]
        if len(paper_ids) != len(set(paper_ids)):
            raise ValueError("paper IDs must be unique")
        if len(source_files) != len(set(source_files)):
            raise ValueError("source files must be unique")
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("gold item IDs must be globally unique")
        used_kinds = {item.kind for paper in self.papers for item in paper.items}
        if not used_kinds.issubset(set(self.taxonomy)):
            raise ValueError("taxonomy must include every used gold kind")
        return self


def load_parser_gold(path: Path) -> ParserGoldV2:
    return ParserGoldV2.model_validate_json(path.read_text(encoding="utf-8"))


def validate_parser_gold_sources(
    gold: ParserGoldV2, source_root: Path
) -> dict[str, object]:
    papers: list[dict[str, object]] = []
    for paper in gold.papers:
        source = source_root / paper.source_file
        if not source.is_file():
            raise ValueError(f"missing source PDF: {source}")
        digest = _file_sha256(source)
        if digest != paper.sha256:
            raise ValueError(f"source checksum mismatch: {paper.source_file}")
        page_count = len(PdfReader(source).pages)
        if page_count != paper.page_count:
            raise ValueError(f"source page-count mismatch: {paper.source_file}")
        papers.append(
            {
                "paper_id": paper.paper_id,
                "source_file": paper.source_file,
                "sha256": digest,
                "page_count": page_count,
                "gold_object_count": len(paper.items),
            }
        )
    return {
        "gold_id": gold.gold_id,
        "gold_object_count": sum(len(paper.items) for paper in gold.papers),
        "paper_count": len(gold.papers),
        "papers": papers,
    }


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()
