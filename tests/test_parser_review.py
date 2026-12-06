from __future__ import annotations

from verified_rag.db import Database
from verified_rag.parser_review import ParserReviewService, _batch_review_items


def _item(
    review_item_id: str,
    *,
    batch_key: str | None,
    reason_code: str,
    severity: str,
    pages: list[int],
) -> dict[str, object]:
    evidence: dict[str, object] = {"pages": pages}
    if batch_key is not None:
        evidence["review_batch_key"] = batch_key
    return {
        "review_item_id": review_item_id,
        "run_id": "run-1",
        "parse_id": "parse-1",
        "document_version_id": "version-1",
        "title": "Paper",
        "status": "pending",
        "severity": severity,
        "reason_code": reason_code,
        "created_at": "2026-07-26T00:00:00Z",
        "evidence": evidence,
    }


def test_review_items_are_grouped_without_losing_signals() -> None:
    batch_key = "review-region-batch-v1:front-matter:pages-1"
    batches = _batch_review_items(
        [
            _item(
                "review-1",
                batch_key=batch_key,
                reason_code="metadata_identity",
                severity="high",
                pages=[1],
            ),
            _item(
                "review-2",
                batch_key=batch_key,
                reason_code="metadata_keywords",
                severity="medium",
                pages=[1],
            ),
            _item(
                "review-3",
                batch_key=None,
                reason_code="independent",
                severity="low",
                pages=[3],
            ),
        ]
    )

    assert len(batches) == 2
    grouped = batches[0]
    assert grouped["review_batch_key"] == batch_key
    assert grouped["highest_severity"] == "high"
    assert grouped["pages"] == [1]
    assert grouped["item_count"] == 2
    assert grouped["reason_codes"] == [
        "metadata_identity",
        "metadata_keywords",
    ]
    assert [item["review_item_id"] for item in grouped["items"]] == [
        "review-1",
        "review-2",
    ]


def test_active_review_summary_reconciles_independent_counts(
    database: Database,
) -> None:
    summary = ParserReviewService(database).summary(active_only=True)

    assert summary == {
        "run_id": None,
        "active_only": True,
        "total": 0,
        "pending": 0,
        "needs_review_evidence_objects": 0,
        "linked_pending_tasks": 0,
        "unmaterialized_pending_risks": 0,
        "counts": {},
    }
