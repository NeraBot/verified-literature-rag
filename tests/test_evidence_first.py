from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from io import BytesIO

import pytest
from conftest import make_pdf
from fastapi.testclient import TestClient
from test_parsing import grobid_transport

from verified_rag.activation import I6ActivationHandler
from verified_rag.api import create_app
from verified_rag.ask import AskService
from verified_rag.evidence_objects import (
    EvidenceCandidate,
    EvidenceObjectService,
    I3EvidenceFidelityHandler,
)
from verified_rag.parser_first import (
    I2ParserFirstHandler,
    ParserGroundedRecoveryService,
)
from verified_rag.parser_review import (
    ParserReviewService,
    insert_parser_review_item,
)
from verified_rag.parsing import GrobidClient, I1ParseHandler
from verified_rag.retrieval import CorpusIndexBuilder
from verified_rag.source_summary import (
    EvidenceSummaryService,
    SourceCitation,
    SourceSummaryDraft,
    SourceSummaryStatement,
    SourceSummaryUnavailable,
    SourceSummaryValidationError,
)
from verified_rag.uploads import UploadService
from verified_rag.worker import PipelineWorker, WorkerRepository


class UnavailableSourceSummaryProvider:
    def summarize(self, *, question, evidence):
        del question, evidence
        raise SourceSummaryUnavailable("bounded model unavailable")


class EvidenceFirstEmbeddingProvider:
    model_name = "evidence-first-test-embedding-v1"

    def embed(self, texts):
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.casefold().encode()).digest()
            vectors.append([byte / 255.0 for byte in digest[:8]])
        return vectors


class StaticEvidenceDatabase:
    def __init__(self, rows):
        self.rows = rows

    @contextmanager
    def connection(self):
        rows = self.rows

        class Result:
            def fetchall(self):
                return rows

        class Connection:
            def execute(self, *_args, **_kwargs):
                return Result()

        yield Connection()


def _static_evidence_row(
    *,
    evidence_object_id,
    object_kind,
    display_text,
    page_start,
):
    return {
        "evidence_object_id": evidence_object_id,
        "paper_id": "p-adam",
        "run_id": "r-adam",
        "object_kind": object_kind,
        "display_text": display_text,
        "page_start": page_start,
        "page_end": page_start,
        "canonical_payload_json": json.dumps({"section": object_kind}),
        "bbox_json": "[]",
        "title": "ADAM",
        "verification_state": "accepted",
    }


def test_evidence_search_uses_title_as_boundary_not_false_relevance() -> None:
    service = EvidenceObjectService(
        StaticEvidenceDatabase(
            [
                _static_evidence_row(
                    evidence_object_id="eo-method",
                    object_kind="prose",
                    display_text="ADAM Finally, we discuss AdaMax.",
                    page_start=1,
                ),
                _static_evidence_row(
                    evidence_object_id="eo-formula",
                    object_kind="formula",
                    display_text="ADAM m_t = beta_1 m_(t-1) + (1-beta_1) g_t.",
                    page_start=2,
                ),
                _static_evidence_row(
                    evidence_object_id="eo-experiment",
                    object_kind="prose",
                    display_text="ADAM We evaluate the method on the MNIST dataset.",
                    page_start=3,
                ),
            ]
        )
    )

    formula = service.search(
        question="What update equations or formulas define Adam?",
        paper_ids=["p-adam"],
    )
    experiment = service.search(
        question="What experiments evaluate Adam?",
        paper_ids=["p-adam"],
    )
    unrelated = service.search(
        question="Does the Adam paper discuss banana cultivation?",
        paper_ids=["p-adam"],
    )

    assert formula[0]["evidence_object_id"] == "eo-formula"
    assert experiment[0]["evidence_object_id"] == "eo-experiment"
    assert unrelated == []


def test_parser_review_chunk_ordinals_and_metadata_map_fail_closed() -> None:
    chunk = EvidenceCandidate(
        object_kind="prose",
        source_locator_kind="chunk",
        source_locator_id="ch-uuid",
        display_text="Source text",
        canonical_payload={"section": "Introduction"},
        page_start=1,
        page_end=2,
        bbox=[],
        source_ordinal=6,
    )
    metadata = EvidenceCandidate(
        object_kind="prose",
        source_locator_kind="chunk",
        source_locator_id="ch-metadata",
        display_text="Paper title",
        canonical_payload={"section": "Document metadata"},
        page_start=1,
        page_end=1,
        bbox=[],
        source_ordinal=0,
    )

    assert EvidenceObjectService._review_matches(
        chunk,
        {
            "source_region_id": None,
            "object_key": "grobid-chunk:6",
            "evidence_json": json.dumps({"chunk_ordinal": 6}),
        },
    )
    assert EvidenceObjectService._review_matches(
        metadata,
        {
            "source_region_id": None,
            "object_key": "grobid-metadata:identity",
            "evidence_json": json.dumps({"target_scope": "canonical_object"}),
        },
    )
    assert EvidenceObjectService._review_matches(
        metadata,
        {
            "source_region_id": None,
            "object_key": "grobid-metadata:keywords",
            "evidence_json": json.dumps({"target_scope": "canonical_object"}),
        },
    )


def test_extractive_summary_prefers_author_stated_method_over_background() -> None:
    draft = EvidenceSummaryService._extractive_draft(
        question="What is the method of Adam?",
        evidence=[
            {
                "evidence_object_id": "eo-background",
                "paper_id": "p-adam",
                "display_text": (
                    "Gradient descent is a relatively efficient optimization "
                    "method for differentiable objectives."
                ),
            },
            {
                "evidence_object_id": "eo-method",
                "paper_id": "p-adam",
                "display_text": (
                    "We propose Adam, a method for efficient stochastic "
                    "optimization that only requires first-order gradients."
                ),
            },
        ],
    )

    assert draft.statements[0].statement.startswith("We propose Adam")
    assert draft.statements[0].citations[0].evidence_object_id == "eo-method"


def test_negative_prompt_does_not_reactivate_excluded_method_intent() -> None:
    excluded = EvidenceObjectService._excluded_intents(
        "Tell me anything but the method."
    )

    assert "method" in excluded
    assert (
        EvidenceObjectService._intent_score(
            {
                "object_kind": "prose",
                "display_text": "We propose a new method.",
            },
            "tell me anything but the method",
            excluded=excluded,
        )
        == 0.0
    )


def test_multi_paper_rendered_answer_labels_every_source() -> None:
    text = EvidenceSummaryService._render_answer_text(
        draft=SourceSummaryDraft(
            statements=[
                SourceSummaryStatement(
                    statement="First exact excerpt.",
                    paper_id="p-one",
                    citations=[SourceCitation(evidence_object_id="eo-one")],
                ),
                SourceSummaryStatement(
                    statement="Second exact excerpt.",
                    paper_id="p-two",
                    citations=[SourceCitation(evidence_object_id="eo-two")],
                ),
            ]
        ),
        statements=[
            {"paper_id": "p-one", "statement": "First exact excerpt."},
            {"paper_id": "p-two", "statement": "Second exact excerpt."},
        ],
        resolved_papers=[
            {"paper": {"paper_id": "p-one", "title": "Paper One"}},
            {"paper": {"paper_id": "p-two", "title": "Paper Two"}},
        ],
    )

    assert text == (
        "Paper One: First exact excerpt. Paper Two: Second exact excerpt."
    )


def test_exact_source_excerpt_is_not_rejected_by_other_sentence_qualifier() -> None:
    evidence = [
        {
            "evidence_object_id": "eo-source",
            "paper_id": "p-source",
            "display_text": (
                "We argue that form alone cannot provide meaning. "
                "Other components may still be useful."
            ),
            "page_start": 1,
            "object_kind": "prose",
        }
    ]
    draft = SourceSummaryDraft(
        statements=[
            SourceSummaryStatement(
                statement="We argue that form alone cannot provide meaning.",
                paper_id="p-source",
                citations=[SourceCitation(evidence_object_id="eo-source")],
            )
        ]
    )

    statements = EvidenceSummaryService._validate(draft, evidence)
    assert statements[0]["statement"] == (
        "We argue that form alone cannot provide meaning."
    )


def _activate_parser_grounded_paper(database, settings):
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="evidence first")),
        filename="evidence-first.pdf",
        content_type="application/pdf",
        title="Evidence First Paper",
    )

    def semantic_must_not_run(_claim):
        raise AssertionError("Evidence-first ingestion must not call a model")

    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="evidence-first-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(settings, transport=grobid_transport()),
            ),
            "I2_extract": I2ParserFirstHandler(
                database,
                settings,
                semantic_must_not_run,
            ),
            "I3_verify": I3EvidenceFidelityHandler(
                database,
                semantic_must_not_run,
            ),
            "I6_activate": I6ActivationHandler(database, settings),
        },
    )
    for _ in range(4):
        assert worker.run_once() is not None
    CorpusIndexBuilder(
        database,
        settings,
        EvidenceFirstEmbeddingProvider(),
    ).build()
    return registration


def test_parser_grounded_recovery_reuses_i1_without_semantic_reextraction(
    database, settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="parser recovery")),
        filename="parser-recovery.pdf",
        content_type="application/pdf",
        title="Parser Recovery Paper",
    )

    def semantic_must_not_run(_claim):
        raise AssertionError("Recovery must remain model-free")

    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="parser-recovery-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(settings, transport=grobid_transport()),
            ),
            "I2_extract": I2ParserFirstHandler(
                database,
                settings,
                semantic_must_not_run,
            ),
            "I3_verify": I3EvidenceFidelityHandler(
                database,
                semantic_must_not_run,
            ),
            "I6_activate": I6ActivationHandler(database, settings),
        },
    )
    assert worker.run_once() is not None
    with database.connection() as connection, connection:
        connection.execute(
            """
            UPDATE pipeline_runs
            SET status = 'failed', error_code = 'legacy_i2_failed'
            WHERE run_id = ?
            """,
            (registration.run_id,),
        )

    recovery = ParserGroundedRecoveryService(database)
    created = recovery.recover(registration.run_id)
    reused = recovery.recover(registration.run_id)

    assert created["run_id"] == reused["run_id"]
    assert created["idempotent_reuse"] is False
    assert reused["idempotent_reuse"] is True
    assert created["model_request_count"] == 0

    for _ in range(3):
        assert worker.run_once() is not None

    with database.connection() as connection:
        replacement = connection.execute(
            """
            SELECT run_kind, status
            FROM pipeline_runs
            WHERE run_id = ?
            """,
            (created["run_id"],),
        ).fetchone()
        extraction = connection.execute(
            """
            SELECT extraction_mode
            FROM extractions
            WHERE run_id = ?
            """,
            (created["run_id"],),
        ).fetchone()
        accepted = connection.execute(
            """
            SELECT count(*)
            FROM current_evidence_objects
            WHERE paper_id = ? AND verification_state = 'accepted'
            """,
            (registration.paper_id,),
        ).fetchone()[0]

    assert tuple(replacement) == ("ingestion", "active")
    assert extraction["extraction_mode"] == "parser_grounded"
    assert accepted > 0


def test_parser_objects_support_direct_citation_bound_api_summary(
    database, settings
) -> None:
    registration = _activate_parser_grounded_paper(database, settings)

    with TestClient(
        create_app(
            settings,
            embedding_provider=EvidenceFirstEmbeddingProvider(),
        )
    ) as client:
        response = client.post(
            "/api/ask",
            json={
                "paper": registration.paper_id,
                "question": "What system was tested?",
            },
        )

        assert response.status_code == 200
        answer = response.json()
        assert answer["trust_label"] == "citation_bound_source_summary"
        assert answer["reviewer_status"] == "source_fidelity_guard_passed"
        assert answer["abstained"] is False
        assert answer["retrieval"]["synthesis_trace"]["model_called"] is True
        assert answer["retrieval"]["hybrid_retrieval"]["status"] == "current"
        assert len(answer["retrieval"]["triple_synthesis"]["views"]) == 3
        citation = answer["answer_claims"][0]["citations"][0]
        assert citation["evidence_object_id"].startswith("eo-")

        detail = client.get(f"/api/query-runs/{answer['query_run_id']}")
        evidence = client.get(f"/evidence/{citation['evidence_object_id']}")

    assert detail.status_code == 200
    assert (
        detail.json()["answer_claims"][0]["citations"][0][
            "evidence_object_id"
        ]
        == citation["evidence_object_id"]
    )
    assert evidence.status_code == 200
    with database.connection() as connection:
        states = {
            row["verification_state"]: row["count"]
            for row in connection.execute(
                """
                SELECT verification_state, count(*) AS count
                FROM current_evidence_objects
                GROUP BY verification_state
                """
            )
        }
        semantic_claim_count = connection.execute(
            "SELECT count(*) FROM claims"
        ).fetchone()[0]
    assert states["accepted"] > 0
    assert "admitted" not in states
    assert semantic_claim_count == 0


def test_source_summary_guard_rejects_numbers_and_inference_absent_from_source() -> None:
    evidence = [
        {
            "evidence_object_id": "eo-source",
            "paper_id": "p-source",
            "display_text": "The authors tested the system.",
            "page_start": 1,
            "object_kind": "prose",
        }
    ]
    draft = SourceSummaryDraft(
        statements=[
            SourceSummaryStatement(
                statement="The system therefore improved accuracy by 25%.",
                paper_id="p-source",
                citations=[SourceCitation(evidence_object_id="eo-source")],
            )
        ]
    )

    with pytest.raises(SourceSummaryValidationError):
        EvidenceSummaryService._validate(draft, evidence)


def test_source_summary_uses_cited_extractive_fallback_when_model_is_unavailable(
    database, settings
) -> None:
    registration = _activate_parser_grounded_paper(database, settings)

    with TestClient(
        create_app(
            settings,
            source_summary_provider=UnavailableSourceSummaryProvider(),
            embedding_provider=EvidenceFirstEmbeddingProvider(),
        )
    ) as client:
        response = client.post(
            "/api/ask",
            json={
                "paper": registration.paper_id,
                "question": "What system was tested?",
            },
        )

    assert response.status_code == 200
    answer = response.json()
    assert answer["trust_label"] == "citation_bound_source_summary"
    assert answer["retrieval"]["synthesis_trace"][
        "deterministic_fallback"
    ] is True
    assert answer["answer_claims"][0]["citations"][0][
        "evidence_object_id"
    ].startswith("eo-")


def test_multi_paper_extractive_draft_preserves_separate_attribution() -> None:
    evidence = [
        {
            "evidence_object_id": "eo-alpha",
            "paper_id": "p-alpha",
            "display_text": "Alpha reports an increase of 10%.",
            "page_start": 1,
            "object_kind": "prose",
        },
        {
            "evidence_object_id": "eo-beta",
            "paper_id": "p-beta",
            "display_text": "Beta reports a decrease of 5%.",
            "page_start": 2,
            "object_kind": "prose",
        },
    ]

    draft = EvidenceSummaryService._extractive_draft(
        question="What does each paper report?",
        evidence=evidence,
    )
    statements = EvidenceSummaryService._validate(draft, evidence)

    assert {item["paper_id"] for item in statements} == {
        "p-alpha",
        "p-beta",
    }
    assert {
        citation["evidence_object_id"]
        for item in statements
        for citation in item["citations"]
    } == {"eo-alpha", "eo-beta"}


def test_evidence_realign_and_restart_are_idempotent(
    database, settings
) -> None:
    registration = _activate_parser_grounded_paper(database, settings)
    service = EvidenceObjectService(database)
    with database.connection() as connection:
        before = connection.execute(
            "SELECT count(*) FROM evidence_objects"
        ).fetchone()[0]

    first = service.backfill_parser_grounded()
    second = service.backfill_parser_grounded()
    with database.connection() as connection:
        after = connection.execute(
            "SELECT count(*) FROM evidence_objects"
        ).fetchone()[0]
        duplicate_count = connection.execute(
            """
            SELECT count(*) FROM (
              SELECT extraction_id, object_kind, source_locator_kind,
                     source_locator_id, content_sha256
              FROM evidence_objects
              GROUP BY extraction_id, object_kind, source_locator_kind,
                       source_locator_id, content_sha256
              HAVING count(*) > 1
            )
            """
        ).fetchone()[0]
        admitted_count = connection.execute(
            """
            SELECT count(*) FROM current_evidence_objects
            WHERE verification_state = 'admitted'
            """
        ).fetchone()[0]

    first_answer = AskService(database, settings).ask(
        paper=registration.paper_id,
        question="What system was tested?",
    )
    restarted_answer = AskService(
        type(database)(settings),
        settings,
    ).ask(
        paper=registration.paper_id,
        question="What system was tested?",
    )

    assert first["model_request_count"] == 0
    assert second["model_request_count"] == 0
    assert before == after
    assert duplicate_count == 0
    assert admitted_count == 0
    assert restarted_answer["answer_text"] == first_answer["answer_text"]
    assert restarted_answer["answer_claims"] == first_answer["answer_claims"]


@pytest.mark.parametrize("decision", ["accepted", "edited"])
def test_parser_review_decision_updates_linked_evidence_append_only(
    database, settings, decision
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="review linked")),
        filename="review-linked.pdf",
        content_type="application/pdf",
        title="Review Linked Paper",
    )

    def semantic_must_not_run(_claim):
        raise AssertionError("Evidence-first ingestion must not call a model")

    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="review-link-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(settings, transport=grobid_transport()),
            ),
            "I2_extract": I2ParserFirstHandler(
                database,
                settings,
                semantic_must_not_run,
            ),
            "I3_verify": I3EvidenceFidelityHandler(
                database,
                semantic_must_not_run,
            ),
            "I6_activate": I6ActivationHandler(database, settings),
        },
    )
    assert worker.run_once() is not None
    with database.connection() as connection, connection:
        parse = connection.execute(
            "SELECT parse_id FROM document_parses WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        region = connection.execute(
            """
            SELECT source_region_id, region_kind FROM source_regions
            WHERE parse_id = ? ORDER BY ordinal LIMIT 1
            """,
            (parse["parse_id"],),
        ).fetchone()
        review_item_id = insert_parser_review_item(
            connection,
            run_id=registration.run_id,
            parse_id=parse["parse_id"],
            document_version_id=registration.document_version_id,
            object_kind=region["region_kind"],
            object_key=region["source_region_id"],
            reason_code="focused_source_review",
            severity="medium",
            recommended_action="confirm_selection",
            evidence={"test": True},
            source_region_id=region["source_region_id"],
        )
    assert worker.run_once() is not None
    assert worker.run_once() is not None
    assert worker.run_once() is not None
    with database.connection() as connection:
        before = connection.execute(
            """
            SELECT current.evidence_object_id, current.verification_state
            FROM current_evidence_objects current
            JOIN evidence_object_review_links link
              ON link.evidence_object_id = current.evidence_object_id
            WHERE link.review_item_id = ?
            """,
            (review_item_id,),
        ).fetchone()
    assert before["verification_state"] == "needs_review"

    ParserReviewService(database).decide(
        review_item_id,
        decision=decision,
        reviewer="fixture-reviewer",
        value=(
            {
                "display_text": "Human-corrected source text.",
                "canonical_payload": {
                    "kind": "human_correction",
                    "text": "Human-corrected source text.",
                },
            }
            if decision == "edited"
            else None
        ),
    )
    with database.connection() as connection:
        after = connection.execute(
            """
            SELECT current.verification_state, count(event.evidence_object_event_id)
              AS event_count
            FROM current_evidence_objects current
            JOIN evidence_object_events event
              ON event.evidence_object_id = current.evidence_object_id
            WHERE current.evidence_object_id = ?
            GROUP BY current.verification_state
            """,
            (before["evidence_object_id"],),
        ).fetchone()
        correction = connection.execute(
            """
            SELECT current.verification_state, current.source_authority,
                   current.display_text
            FROM current_evidence_objects current
            WHERE current.supersedes_evidence_object_id = ?
            """,
            (before["evidence_object_id"],),
        ).fetchone()
        refresh = connection.execute(
            """
            SELECT status, reason FROM retrieval_refresh_queue
            WHERE run_id = ?
            """,
            (registration.run_id,),
        ).fetchone()
    assert after["verification_state"] == (
        "accepted" if decision == "accepted" else "superseded"
    )
    assert after["event_count"] >= 3
    assert tuple(refresh) == ("pending", "evidence_review_decision")
    if decision == "edited":
        assert correction["verification_state"] == "accepted"
        assert correction["source_authority"] == "human_correction"
        assert correction["display_text"] == "Human-corrected source text."
    else:
        assert correction is None
