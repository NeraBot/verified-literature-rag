from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from verified_rag.benchmark_manifest import (
    load_benchmark_manifest,
    validate_benchmark_manifest,
)
from verified_rag.parser_gold import (
    load_parser_gold,
    validate_parser_gold_sources,
)

REPOSITORY = Path(__file__).resolve().parents[1]
CORPUS = (
    REPOSITORY
    / "data"
    / "evaluations"
    / "source-papers"
    / "five-paper"
)
GOLD = CORPUS / "human-gold-v2.json"
MANIFEST = CORPUS / "human-gold-v2.manifest.json"
ADJUDICATION = (
    CORPUS / "adjudication" / "gold-reconciliation-human-v2.xlsx"
)
DEVELOPMENT_MANIFEST = (
    REPOSITORY
    / "docs"
    / "evaluation-manifests"
    / "m3-5-development-v1.json"
)

pytestmark = pytest.mark.skipif(
    not GOLD.is_file(),
    reason="private human-gold artifacts are not distributed in the repository",
)


def test_promoted_human_gold_is_complete_and_checksum_bound() -> None:
    gold = load_parser_gold(GOLD)
    validation = validate_parser_gold_sources(gold, CORPUS)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    assert gold.gold_id == "human-five-paper-v2"
    assert gold.status == "human_adjudicated_promoted"
    assert validation["paper_count"] == 5
    assert validation["gold_object_count"] == 182
    assert manifest["object_count"] == 182
    assert manifest["gold_sha256"] == _sha256(GOLD)
    assert manifest["adjudication_workbook_sha256"] == _sha256(ADJUDICATION)
    assert manifest["frozen_codex_sha256"] == (
        "6cc5dc23dd990c53f8094d749f5bb9d1ce5c8f01e74f7fd3752b304ff099550d"
    )


def test_promoted_human_gold_uses_adjudicated_taxonomy_and_decisions() -> None:
    gold = load_parser_gold(GOLD)
    items = [item for paper in gold.papers for item in paper.items]

    assert Counter(item.kind for item in items) == {
        "formula": 71,
        "prose": 60,
        "figure": 24,
        "table": 24,
        "algorithm": 3,
    }
    assert {
        item.item_id for item in items if item.kind == "algorithm"
    } == {
        "adam-algorithm-1",
        "adam-algorithm-2",
        "tsne-algorithm-1",
    }
    assert all(
        decision.strip() and "unreviewed" not in decision.lower()
        for item in items
        for decision in item.provenance.human_decisions
    )


def test_development_manifest_is_frozen_and_cannot_be_reused_as_promotion() -> None:
    development = load_benchmark_manifest(DEVELOPMENT_MANIFEST)
    validation = validate_benchmark_manifest(development, CORPUS)

    assert validation["split"] == "development"
    assert validation["paper_count"] == 5
    promotion = development.model_copy(
        update={
            "benchmark_id": "invalid-overlapping-promotion",
            "split": "promotion",
        }
    )
    with pytest.raises(ValueError, match="overlaps development"):
        validate_benchmark_manifest(
            promotion,
            CORPUS,
            development_manifest=development,
        )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()
