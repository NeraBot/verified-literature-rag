from __future__ import annotations

import json
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import make_pdf
from test_parsing import grobid_transport
from verified_rag.activation import I6ActivationHandler
from verified_rag.api import create_app
from verified_rag.ask import (
    AnswerClaimDraft,
    AnswerDraft,
    AnswerValidationError,
    AskService,
    CitationReference,
    OpenAICompatibleAnswerProvider,
)
from verified_rag.db import Database
from verified_rag.extraction import (
    AttributeProposal,
    ClaimProposal,
    EvidenceSource,
    EvidenceProposal,
    EvidenceSelection,
    ExtractionRejected,
    ExtractionDocument,
    ExtractionPayload,
    ModelClaimProposal,
    ModelExtractionPayload,
    I2ExtractHandler,
    OpenAICompatibleExtractionProvider,
    resolve_evidence,
)
from verified_rag.feedback import HumanFeedbackService
from verified_rag.goldens import Phase1GoldenHarness
from verified_rag.lookup import LookupService, PaperNotFound
from verified_rag.review import ManualReviewService, ReviewError
from verified_rag.retrieval import (
    CorpusCoverageService,
    CorpusIndexBuilder,
    CorpusRetrievalService,
)
from verified_rag.parsing import GrobidClient, I1ParseHandler
from verified_rag.uploads import UploadService
from verified_rag.verification import (
    I3VerifyHandler,
    OpenAICompatibleVerificationProvider,
    VerificationDecision,
)
from verified_rag.worker import PipelineWorker, WorkerRepository


class FixtureExtractor:
    def __init__(self, *, include_bad_claim: bool = False):
        self.include_bad_claim = include_bad_claim

    def extract(self, document: ExtractionDocument) -> ExtractionPayload:
        claims = []
        attributes = []
        if document.chunks:
            chunk_id = str(document.chunks[0]["source_id"])
            claims.append(
                ClaimProposal(
                    claim_kind="method",
                    claim_text="The authors tested the system.",
                    hedges="",
                    evidence=[
                        EvidenceProposal(
                            source_id=chunk_id, quote_text="We tested the system."
                        )
                    ],
                )
            )
            attributes.append(
                AttributeProposal(
                    name="validation",
                    value="system test",
                    evidence=EvidenceProposal(
                        source_id=chunk_id, quote_text="We tested the system."
                    ),
                )
            )
        if document.tables:
            table_id = str(document.tables[0]["source_id"])
            claims.append(
                ClaimProposal(
                    claim_kind="key_result",
                    claim_text="The reported accuracy was 0.95.",
                    outcome="accuracy",
                    metric="accuracy",
                    value=0.95,
                    hedges="reported",
                    evidence=[
                        EvidenceProposal(
                            source_id=table_id,
                            quote_text="Accuracy | 0.95",
                            table_cell={"row": 0, "column": 1, "headers": ["Accuracy"]},
                        )
                    ],
                )
            )
        if self.include_bad_claim and document.chunks:
            chunk_id = str(document.chunks[0]["source_id"])
            claims.append(
                ClaimProposal(
                    claim_kind="limitation",
                    claim_text="A limitation was reported.",
                    hedges="",
                    evidence=[
                        EvidenceProposal(
                            source_id=chunk_id, quote_text="We tested the system."
                        )
                    ],
                )
            )
        return ExtractionPayload(
            navigation_summary="A compact test paper.",
            claims=claims,
            study_attributes=attributes,
        )


class CleanVerifier:
    def verify(self, **kwargs) -> VerificationDecision:
        if "limitation" in kwargs["statement"].lower():
            return VerificationDecision(
                faithfulness="insufficient_evidence",
                context="insufficient_evidence",
                hedge="clean",
                reason="The cited sentence does not establish a limitation.",
            )
        if "accuracy" in kwargs["statement"].lower():
            return VerificationDecision(
                faithfulness="clean",
                context="qualified",
                hedge="qualified",
                reason="The reported qualifier must be preserved.",
            )
        return VerificationDecision(
            faithfulness="clean", context="clean", hedge="clean", reason="grounded"
        )


class RecordingVerifier(CleanVerifier):
    def __init__(self) -> None:
        self.statements: list[str] = []

    def verify(self, **kwargs) -> VerificationDecision:
        self.statements.append(str(kwargs["statement"]))
        return super().verify(**kwargs)


class MismatchedNumericExtractor(FixtureExtractor):
    def extract(self, document: ExtractionDocument) -> ExtractionPayload:
        payload = super().extract(document)
        for claim in payload.claims:
            if claim.claim_kind == "key_result":
                claim.value = 0.59
        return payload


def evidence_source(
    source_id: str, text: str, *, char_start: int | None = 100
) -> EvidenceSource:
    return EvidenceSource(
        source_id=source_id,
        source_kind="text",
        text=text,
        page_start=1,
        page_end=1,
        section="Methods",
        char_start=char_start,
        bbox_json="[]",
    )


def test_evidence_alignment_persists_exact_parse_text_for_formatting_and_ocr() -> None:
    source = evidence_source(
        "ch-source",
        "Prefix. 1n the context of spoken dialogue processing, a syntactic parser "
        "has to deal with fragmented input and many syntactically less well-formed "
        "utterances in comparison to text parsing. Suffix.",
    )
    proposal = EvidenceProposal(
        source_id="ch-source",
        quote_text=(
            "In the context of spoken dialogue processing, a syntactic parser has to "
            "deal with fragmented input and many syntactically less well-formed "
            "utterances in comparison to text parsing."
        ),
    )

    resolved = resolve_evidence(proposal, {source.source_id: source})

    assert resolved.proposal.quote_text.startswith("1n the context")
    assert resolved.proposal.quote_text in source.text
    assert resolved.char_start == source.char_start + source.text.index(
        "1n the context"
    )
    assert (
        source.text[
            resolved.char_start - source.char_start : resolved.char_end
            - source.char_start
        ]
        == resolved.proposal.quote_text
    )


def test_evidence_alignment_reanchors_one_exact_quote_to_another_parse_chunk() -> None:
    wrong = evidence_source("ch-wrong", "A diagram caption with unrelated content.")
    correct = evidence_source(
        "ch-correct",
        "The semantic representation is constructed by traversing dependencies."
        "These concepts are stored in a database.",
    )
    proposal = EvidenceProposal(
        source_id=wrong.source_id,
        quote_text=(
            "The semantic representation is constructed by traversing dependencies. "
            "These concepts are stored in a database."
        ),
    )

    resolved = resolve_evidence(
        proposal, {wrong.source_id: wrong, correct.source_id: correct}
    )

    assert resolved.source.source_id == correct.source_id
    assert resolved.proposal.source_id == correct.source_id
    assert resolved.proposal.quote_text in correct.text


def test_evidence_alignment_rejects_paraphrases_and_ambiguous_reanchoring() -> None:
    wrong = evidence_source("ch-wrong", "Unrelated content.")
    first = evidence_source(
        "ch-one", "The same sufficiently long verbatim evidence sentence."
    )
    second = evidence_source(
        "ch-two", "The same sufficiently long verbatim evidence sentence."
    )

    with pytest.raises(ExtractionRejected, match="not a unique verbatim"):
        resolve_evidence(
            EvidenceProposal(
                source_id=wrong.source_id,
                quote_text="This is a model paraphrase that was never present in the source.",
            ),
            {wrong.source_id: wrong},
        )
    with pytest.raises(ExtractionRejected, match="multiple immutable parse sources"):
        resolve_evidence(
            EvidenceProposal(
                source_id=wrong.source_id,
                quote_text="The same sufficiently long verbatim evidence sentence.",
            ),
            {
                wrong.source_id: wrong,
                first.source_id: first,
                second.source_id: second,
            },
        )


class TrialAnswerProvider:
    def __init__(self) -> None:
        self.questions: list[str] = []

    def answer(self, *, question, paper, ledger) -> AnswerDraft:
        self.questions.append(question)
        kind = "key_result" if "accuracy" in question.lower() else "method"
        source = next(item for item in ledger if item["claim_kind"] == kind)
        evidence = source["evidence"][0]
        statement = (
            "The paper reported an accuracy of 0.95."
            if kind == "key_result"
            else "The authors tested the system."
        )
        return AnswerDraft(
            answer_claims=[
                AnswerClaimDraft(
                    statement=statement,
                    citations=[
                        CitationReference(
                            claim_id=source["claim_id"],
                            span_id=evidence["span_id"],
                        )
                    ],
                )
            ]
        )


class CrossPaperAnswerProvider:
    def answer(self, *, question, paper, ledger) -> AnswerDraft:
        selected: dict[str, dict[str, object]] = {}
        for item in ledger:
            if item["claim_kind"] == "method":
                selected.setdefault(str(item["paper_id"]), item)
        return AnswerDraft(
            answer_claims=[
                AnswerClaimDraft(
                    statement=f"{item['paper_title']} reports that the authors tested the system.",
                    citations=[
                        CitationReference(
                            claim_id=str(item["claim_id"]),
                            span_id=str(item["evidence"][0]["span_id"]),
                        )
                    ],
                )
                for item in selected.values()
            ]
        )


class InvalidCitationProvider:
    def answer(self, *, question, paper, ledger) -> AnswerDraft:
        return AnswerDraft(
            answer_claims=[
                AnswerClaimDraft(
                    statement="This must not be accepted.",
                    citations=[
                        CitationReference(claim_id="cl-outside", span_id="sp-outside")
                    ],
                )
            ]
        )


class InvalidOutputProvider:
    def answer(self, *, question, paper, ledger) -> AnswerDraft:
        raise AnswerValidationError("raw model contract details must stay internal")


class FixtureEmbeddingProvider:
    model_name = "test-bge-m3"

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            lowered = text.casefold()
            vectors.append(
                [
                    float("accuracy" in lowered or "result" in lowered),
                    float("test" in lowered or "method" in lowered),
                    float("dataset" in lowered or "sample" in lowered),
                    0.1,
                ]
            )
        return vectors


class FixtureRelevanceProvider:
    model_name = "test-relevance"

    def judge(self, *, question: str, candidates: list[dict[str, object]]):
        relevant = "photosynthesis" not in question.casefold()
        return [
            {
                "paper_id": candidate["paper_id"],
                "relevant": relevant,
                "confidence": "high",
                "reason": (
                    "The nominated material addresses the question."
                    if relevant
                    else "The paper concerns spoken dialogue, not photosynthesis."
                ),
            }
            for candidate in candidates
        ]


def run_i1_i2_i3_i6(
    database: Database,
    settings,
    *,
    include_bad_claim: bool = False,
    marker: str = "phase one",
    title: str = "Phase One Paper",
    doi: str = "10.1000/phase1",
):
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker=marker)),
        filename="phase-one.pdf",
        content_type="application/pdf",
        title=title,
        authors=["Ada Lovelace"],
        doi=doi,
    )
    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="phase-one-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(settings, transport=grobid_transport()),
            ),
            "I2_extract": I2ExtractHandler(
                database,
                settings,
                FixtureExtractor(include_bad_claim=include_bad_claim),
            ),
            "I3_verify": I3VerifyHandler(database, settings, CleanVerifier()),
            "I6_activate": I6ActivationHandler(database, settings),
        },
    )
    worker.run_once()
    worker.run_once()
    worker.run_once()
    if not include_bad_claim:
        worker.run_once()
    return registration, worker


def test_complete_phase1_pipeline_lookup_goldens_and_ui(
    database: Database, settings
) -> None:
    registration, _worker = run_i1_i2_i3_i6(database, settings)
    lookup = LookupService(database).lookup("10.1000/phase1")

    assert lookup["paper"]["status"] == "active"
    assert {claim["claim_kind"] for claim in lookup["claims"]} == {
        "method",
        "key_result",
    }
    table_claim = next(c for c in lookup["claims"] if c["claim_kind"] == "key_result")
    assert table_claim["evidence"][0]["source_kind"] == "table"
    assert table_claim["evidence"][0]["table_cell"]["column"] == 1
    span_id = table_claim["evidence"][0]["span_id"]
    detail = LookupService(database).evidence_detail(span_id)
    assert detail["paper_id"] == registration.paper_id
    assert detail["parse_id"].startswith("dp-")

    with database.connection() as connection, connection:
        questions = [
            ("q-fact", "fact", '{"paper":"Phase One Paper","claim_contains":"tested"}'),
            (
                "q-table",
                "table_fact",
                '{"paper":"Phase One Paper","claim_contains":"0.95","source_kind":"table"}',
            ),
            (
                "q-qualifier",
                "qualifier",
                '{"paper":"Phase One Paper","claim_contains":"accuracy","hedge_contains":"reported"}',
            ),
        ]
        for question_id, kind, expected in questions:
            connection.execute(
                """
                INSERT INTO golden_questions (
                  question_id, question, expected_json, kind, labels_version
                ) VALUES (?, ?, ?, ?, 'phase1-v1')
                """,
                (question_id, question_id, expected, kind),
            )
    evaluation = Phase1GoldenHarness(database).run(code_version="test")
    assert evaluation["metrics"] == {
        "total": 3,
        "passed": 3,
        "failed": 0,
        "pass_rate": 1.0,
        "kinds": ["fact", "table_fact", "qualifier"],
    }

    with TestClient(create_app(settings)) as client:
        assert "Upload papers" in client.get("/upload").text
        ask_page = client.get("/ask")
        library_page = client.get("/library")
        paper_page = client.get(f"/library/{registration.paper_id}")
        evidence_page = client.get(f"/evidence/{span_id}")
        assert 'class="inline-evidence"' in ask_page.text
        assert "<summary>Show evidence</summary>" in ask_page.text
        assert "Show evidence 1" not in ask_page.text
        assert "/api/evidence/" in ask_page.text
        assert "Open original PDF at page" in ask_page.text
        assert 'target="_blank"' in ask_page.text
        assert 'href="/evidence/' not in ask_page.text
        assert "Phase One Paper" in library_page.text
        assert "library-scroll-position" in library_page.text
        assert "class='paper-link'" in library_page.text
        assert "Navigation summary" in paper_page.text
        assert f"paper-scroll-position:{registration.paper_id}" in paper_page.text
        assert "class='evidence-link'" in paper_page.text
        assert "← Back to library" in paper_page.text
        assert "Evidence inspector" in evidence_page.text
        assert "← Back to paper" in evidence_page.text
        assert f'href="/library/{registration.paper_id}"' in evidence_page.text
        assert (
            client.get(f"/api/lookup?paper={registration.paper_id}").status_code == 200
        )
        assert client.get(f"/api/evidence/{span_id}").json()["span_id"] == span_id
        pdf_response = client.get(f"/library/{registration.paper_id}/pdf")
        assert pdf_response.status_code == 200
        assert pdf_response.headers["content-disposition"].startswith("inline;")
        download_response = client.get(
            f"/library/{registration.paper_id}/pdf?download=true"
        )
        assert download_response.headers["content-disposition"].startswith(
            "attachment;"
        )
        viewer = client.get(f"/library/{registration.paper_id}/pdf/view?page=1")
        page_image = client.get(f"/library/{registration.paper_id}/pdf/pages/1.png")
        assert viewer.status_code == 200
        assert "Page 1 of 1" in viewer.text
        assert f"/library/{registration.paper_id}/pdf/pages/1.png" in viewer.text
        assert page_image.status_code == 200
        assert page_image.headers["content-type"] == "image/png"
        assert page_image.content.startswith(b"\x89PNG")
        assert client.post("/api/evaluations/phase1").json()["metrics"]["passed"] == 3

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status FROM pipeline_runs WHERE run_id = ?", (registration.run_id,)
        ).fetchone()
        generation = connection.execute(
            "SELECT * FROM index_generations WHERE run_id = ?", (registration.run_id,)
        ).fetchone()
        tables = connection.execute(
            "SELECT cells_json, extraction_status FROM parsed_tables"
        ).fetchone()
        telemetry = connection.execute(
            """
            SELECT step_name, status FROM stage_telemetry
            WHERE run_id = ? ORDER BY step_name
            """,
            (registration.run_id,),
        ).fetchall()
        retrieval_records = connection.execute(
            """
            SELECT record_kind, verification_status, status
            FROM retrieval_records WHERE run_id = ?
            """,
            (registration.run_id,),
        ).fetchall()
        refresh = connection.execute(
            "SELECT status FROM retrieval_refresh_queue WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
    assert run["status"] == "active"
    assert generation["status"] == "active"
    assert (settings.data_dir.resolve() / generation["index_path"]).is_file()
    assert tables["extraction_status"] == "structured"
    assert "Accuracy" in tables["cells_json"]
    assert {row["step_name"] for row in telemetry} == {
        "I1_parse",
        "I2_extract",
        "I3_verify",
        "I6_activate",
    }
    assert all(row["status"] == "completed" for row in telemetry)
    assert {
        "verified_claim",
        "table_cell",
        "study_attribute",
        "verified_summary",
        "navigation_summary",
    }.issubset({row["record_kind"] for row in retrieval_records})
    assert all(row["status"] == "active" for row in retrieval_records)
    assert refresh["status"] == "pending"


def test_numeric_mismatch_fails_before_contextual_verification(
    database: Database, settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="numeric mismatch")),
        filename="numeric-mismatch.pdf",
        content_type="application/pdf",
        title="Numeric mismatch",
    )
    verifier = RecordingVerifier()
    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="numeric-gate-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(settings, transport=grobid_transport()),
            ),
            "I2_extract": I2ExtractHandler(
                database, settings, MismatchedNumericExtractor()
            ),
            "I3_verify": I3VerifyHandler(database, settings, verifier),
        },
    )
    worker.run_once()
    worker.run_once()
    worker.run_once()

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, error_code FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        numeric_result = connection.execute(
            """
            SELECT vr.verdict, vr.reason, vr.details_json
            FROM verification_results vr
            JOIN claims c ON c.claim_id = vr.target_id
            WHERE c.claim_kind = 'key_result'
            """
        ).fetchone()

    assert tuple(run) == ("failed", "verification_blocked")
    assert numeric_result["verdict"] == "failed"
    assert "numeric values" in numeric_result["reason"]
    assert json.loads(numeric_result["details_json"])["numeric_validation"][
        "status"
    ] == "missing"
    assert not any("accuracy" in statement.lower() for statement in verifier.statements)


def test_phase2_corpus_index_builds_and_fuses_active_retrieval_channels(
    database: Database, settings
) -> None:
    registration, _worker = run_i1_i2_i3_i6(database, settings)
    configured = settings.model_copy(update={"embedding_model": "test-bge-m3"})
    embeddings = FixtureEmbeddingProvider()

    built = CorpusIndexBuilder(database, configured, embeddings).build()
    result = CorpusRetrievalService(database, configured, embeddings).search(
        "What accuracy result did the paper report?"
    )
    coverage = CorpusCoverageService(
        CorpusRetrievalService(database, configured, embeddings),
        configured,
        FixtureRelevanceProvider(),
    )
    relevant = coverage.check("What accuracy result did the paper report?")
    unrelated = coverage.check("What does this say about photosynthesis?")

    assert built["backend"] == "lancedb"
    assert built["embedding_dimension"] == 4
    assert built["chunk_count"] >= 1
    assert built["summary_count"] == 2
    assert built["evidence_record_count"] >= 3
    assert result["strategy"] == "corpus_hybrid_rrf_v1"
    assert result["generation_current"] is True
    assert result["active_corpus_papers"] == 1
    assert result["candidates"][0]["paper_id"] == registration.paper_id
    assert relevant["judged_relevant_count"] == 1
    assert relevant["selected_candidates"][0]["paper_id"] == registration.paper_id
    assert unrelated["retrieved_candidate_count"] == 1
    assert unrelated["judged_relevant_count"] == 0
    assert unrelated["selected_candidates"] == []
    nominated = {item["channel"] for item in result["candidates"][0]["channels"]}
    assert {"chunk_dense", "summary_dense", "structured_claim"}.issubset(nominated)
    with database.connection() as connection:
        generation = connection.execute(
            "SELECT status, embedding_model, embedding_dimension FROM corpus_index_generations"
        ).fetchone()
    assert tuple(generation) == ("active", "test-bge-m3", 4)

    with TestClient(
        create_app(
            configured,
            embedding_provider=embeddings,
            relevance_provider=FixtureRelevanceProvider(),
        )
    ) as client:
        preview = client.get(
            "/api/retrieval/preview",
            params={"q": "What accuracy result did the paper report?"},
        )
        coverage_preview = client.get(
            "/api/retrieval/coverage",
            params={"q": "What accuracy result did the paper report?"},
        )
    assert preview.status_code == 200
    assert preview.json()["candidates"][0]["paper_id"] == registration.paper_id
    assert coverage_preview.status_code == 200
    assert coverage_preview.json()["judged_relevant_count"] == 1

    with database.connection() as connection, connection:
        connection.execute(
            """
            UPDATE papers
            SET status = 'tombstoned', tombstoned_at = '2026-07-20T00:00:00Z',
                tombstone_reason = 'retrieval boundary test'
            WHERE paper_id = ?
            """,
            (registration.paper_id,),
        )
    after_tombstone = CorpusRetrievalService(database, configured, embeddings).search(
        "What accuracy result did the paper report?"
    )
    assert after_tombstone["generation_current"] is False
    assert after_tombstone["active_corpus_papers"] == 0
    assert after_tombstone["candidates"] == []


def test_single_paper_upload_to_cited_answer_and_abstention_loop(
    database: Database, settings
) -> None:
    registration, _worker = run_i1_i2_i3_i6(database, settings)
    provider = TrialAnswerProvider()
    service = AskService(database, settings, provider)

    supported = service.ask(
        paper=registration.paper_id,
        question="What did the authors test?",
    )
    table = service.ask(
        paper=registration.paper_id,
        question="What accuracy was reported?",
    )
    qualified = service.ask(
        paper=registration.paper_id,
        question="How was the accuracy qualified?",
    )
    plain_language = service.ask(
        paper=registration.paper_id,
        question="What approach did the paper use?",
    )
    typo_tolerant = service.ask(
        paper=registration.paper_id,
        question="What systme was used?",
    )
    abstained = service.ask(
        paper=registration.paper_id,
        question="What was the sample size?",
    )

    assert supported["answer_text"] == "The authors tested the system."
    assert supported["answer_claims"][0]["citations"][0]["span_id"].startswith("sp-")
    assert table["answer_text"] == "The paper reported an accuracy of 0.95."
    table_span_id = table["answer_claims"][0]["citations"][0]["span_id"]
    assert (
        LookupService(database).evidence_detail(table_span_id)["source_kind"] == "table"
    )
    assert qualified["answer_text"] == "The paper reported an accuracy of 0.95."
    assert plain_language["answer_text"] == "The authors tested the system."
    assert typo_tolerant["answer_text"] == "The authors tested the system."
    assert abstained["abstained"] is True
    assert abstained["answer_claims"] == []
    assert len(provider.questions) == 5

    detail = service.query_detail(table["query_run_id"])
    assert detail["paper_id"] == registration.paper_id
    assert detail["retrieval"]["strategy"] == "single_paper_plain_language_v2"
    assert detail["answer_claims"][0]["citations"][0]["span_id"] == table_span_id

    with database.connection() as connection:
        query_rows = connection.execute(
            """
            SELECT status, paper_id, document_version_id, extraction_id,
                   abstained, reviewer_status
            FROM query_runs ORDER BY created_at, query_run_id
            """
        ).fetchall()
        mappings = connection.execute("SELECT count(*) FROM answer_claims").fetchone()[
            0
        ]
        query_pipeline_rows = connection.execute(
            "SELECT status FROM pipeline_runs WHERE run_kind = 'query'"
        ).fetchall()
    assert len(query_rows) == 6
    assert all(row["status"] == "completed" for row in query_rows)
    assert all(row["paper_id"] == registration.paper_id for row in query_rows)
    assert all(row["document_version_id"] for row in query_rows)
    assert all(row["extraction_id"] for row in query_rows)
    assert [row["abstained"] for row in query_rows].count(1) == 1
    assert all(row["reviewer_status"] == "unreviewed_trial" for row in query_rows)
    assert mappings == 5
    assert all(row["status"] == "completed" for row in query_pipeline_rows)

    api_provider = TrialAnswerProvider()
    with TestClient(create_app(settings, answer_provider=api_provider)) as client:
        ask_page = client.get("/ask").text
        assert "Ask verified papers" in ask_page
        assert 'id="ask-submit"' in ask_page
        assert "form.querySelector('#ask-submit')" in ask_page
        response = client.post(
            "/api/ask",
            json={
                "paper": registration.paper_id,
                "question": "What accuracy was reported?",
            },
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["abstained"] is False
        assert payload["answer_claims"][0]["citations"][0]["span_id"]
        persisted = client.get(f"/api/query-runs/{payload['query_run_id']}")
    assert persisted.status_code == 200
    assert persisted.json()["retrieval"]["corpus_boundary"] == "one_active_paper"


def test_human_feedback_becomes_reviewable_fixture_not_runtime_authority(
    database: Database, settings
) -> None:
    registration, _worker = run_i1_i2_i3_i6(database, settings)
    answer = AskService(database, settings, TrialAnswerProvider()).ask(
        paper=registration.paper_id,
        question="What accuracy was reported?",
    )
    answer_claim = answer["answer_claims"][0]
    feedback = HumanFeedbackService(database)

    submitted = feedback.submit_answer_claim(
        query_run_id=answer["query_run_id"],
        answer_claim_key=answer_claim["answer_claim_key"],
        verdict="partially_supported",
        reason="The value is supported, but its qualifier needs review.",
        labels_version="human-feedback-test-v1",
    )
    candidates = feedback.list_candidates()
    decided = feedback.decide_candidate(
        submitted["fixture_candidate_id"],
        status="accepted",
    )

    assert submitted["runtime_policy_changed"] is False
    assert len(candidates) == 1
    assert candidates[0]["fixture"]["expected_verdict"] == "partially_supported"
    assert decided["status"] == "accepted"
    assert decided["runtime_policy_changed"] is False
    with database.connection() as connection:
        reviewer_verdict = connection.execute(
            """
            SELECT DISTINCT reviewer_verdict FROM answer_claims
            WHERE query_run_id = ? AND answer_claim_key = ?
            """,
            (answer["query_run_id"], answer_claim["answer_claim_key"]),
        ).fetchone()[0]
        accepted = connection.execute(
            """
            SELECT count(*) FROM evaluation_fixture_candidates
            WHERE status = 'accepted'
            """
        ).fetchone()[0]
    assert reviewer_verdict == "partially_supported"
    assert accepted == 1


def test_multi_paper_ask_synthesizes_only_selected_verified_ledgers(
    database: Database, settings
) -> None:
    first, _ = run_i1_i2_i3_i6(database, settings)
    second, _ = run_i1_i2_i3_i6(
        database,
        settings,
        marker="phase two paper",
        title="Second Verified Paper",
        doi="10.1000/phase2",
    )
    coverage = {
        "strategy": "corpus_coverage_v1",
        "corpus_index_generation_id": "corpus-generation-test",
        "active_corpus_papers": 2,
        "selected_count": 2,
        "selected_candidates": [
            {"paper_id": first.paper_id, "title": "Phase One Paper"},
            {"paper_id": second.paper_id, "title": "Second Verified Paper"},
        ],
    }

    result = AskService(database, settings, CrossPaperAnswerProvider()).ask_corpus(
        question="What approach did these papers use?",
        coverage=coverage,
    )

    assert result["abstained"] is False
    assert {paper["paper_id"] for paper in result["papers"]} == {
        first.paper_id,
        second.paper_id,
    }
    assert len(result["answer_claims"]) == 2
    cited_papers = {
        LookupService(database).evidence_detail(item["citations"][0]["span_id"])[
            "paper_id"
        ]
        for item in result["answer_claims"]
    }
    assert cited_papers == {first.paper_id, second.paper_id}
    assert result["retrieval"]["corpus_boundary"] == ("coverage_selected_active_papers")

    with database.connection() as connection:
        query = connection.execute(
            """
            SELECT route, status, paper_id, document_version_id, extraction_id,
                   coverage_json
            FROM query_runs WHERE query_run_id = ?
            """,
            (result["query_run_id"],),
        ).fetchone()
        step = connection.execute(
            """
            SELECT step_name, status FROM pipeline_steps
            WHERE run_id = ?
            """,
            (result["pipeline_run_id"],),
        ).fetchone()
    assert tuple(query[:5]) == ("synthesis", "completed", None, None, None)
    assert json.loads(query["coverage_json"])["selected_count"] == 2
    assert tuple(step) == ("Q_synthesis_answer", "completed")

    with TestClient(create_app(settings)) as client:
        page = client.get("/ask")
    assert page.status_code == 200
    assert "All active papers (multi-paper)" in page.text
    assert "/api/ask/corpus" in page.text


def test_answer_cannot_cite_outside_retrieved_verified_ledger(
    database: Database, settings
) -> None:
    registration, _worker = run_i1_i2_i3_i6(database, settings)

    with pytest.raises(AnswerValidationError, match="outside the retrieved"):
        AskService(database, settings, InvalidCitationProvider()).ask(
            paper=registration.paper_id,
            question="What did the authors test?",
        )

    with database.connection() as connection:
        query = connection.execute(
            "SELECT status FROM query_runs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        run = connection.execute(
            """
            SELECT status, error_code FROM pipeline_runs
            WHERE run_kind = 'query' ORDER BY updated_at DESC LIMIT 1
            """
        ).fetchone()
        mappings = connection.execute("SELECT count(*) FROM answer_claims").fetchone()[
            0
        ]
    assert query["status"] == "failed"
    assert tuple(run) == ("failed", "answer_validation_failed")
    assert mappings == 0


def test_invalid_local_model_output_becomes_a_safe_guided_abstention(
    database: Database, settings
) -> None:
    registration, _worker = run_i1_i2_i3_i6(database, settings)

    result = AskService(database, settings, InvalidOutputProvider()).ask(
        paper=registration.paper_id,
        question="What approach did the paper use?",
    )

    assert result["abstained"] is True
    assert result["answer_claims"] == []
    assert "did not produce a safely cited answer" in result["answer_text"]
    assert "raw model contract details" not in result["answer_text"]
    assert result["retrieval"]["answer_resolution"] == "invalid_model_output_abstained"
    detail = AskService(database, settings, InvalidOutputProvider()).query_detail(
        result["query_run_id"]
    )
    assert detail["status"] == "completed"
    assert detail["abstained"] is True


def test_failed_verification_can_be_explicitly_excluded_and_requeued(
    database: Database, settings
) -> None:
    registration, worker = run_i1_i2_i3_i6(database, settings, include_bad_claim=True)
    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, error_code FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        failed = connection.execute(
            "SELECT claim_id FROM claims WHERE verification_status = 'failed'"
        ).fetchone()
        failed_span = connection.execute(
            """
            SELECT ce.span_id FROM claim_evidence ce
            JOIN claims c ON c.claim_id = ce.claim_id
            WHERE c.verification_status = 'failed' LIMIT 1
            """
        ).fetchone()
    assert tuple(run) == ("failed", "verification_blocked")
    assert failed is not None
    assert failed_span is not None

    with TestClient(create_app(settings)) as client:
        help_response = client.get(f"/help?run={registration.run_id}")
        diagnostic_evidence = client.get(
            f"/help/runs/{registration.run_id}/evidence/{failed_span['span_id']}"
        )
        active_evidence = client.get(f"/evidence/{failed_span['span_id']}")
        assert help_response.status_code == 200
        assert "Failed verification items" in help_response.text
        assert diagnostic_evidence.status_code == 200
        assert "Not verified · not active evidence" in diagnostic_evidence.text
        assert active_evidence.status_code == 404
        replacement = client.post(f"/api/runs/{registration.run_id}/retry-extraction")
        assert replacement.status_code == 201
        assert replacement.json()["current_step"] == "I2_extract"
        replacement_run_id = replacement.json()["run_id"]
        response = client.post(
            f"/api/runs/{registration.run_id}/exclude-failed",
            data={"reason": "Known extraction noise"},
        )
        assert response.status_code == 200
        assert response.json()["excluded_fields"] == 1

    with database.connection() as connection, connection:
        connection.execute(
            "UPDATE pipeline_runs SET status = 'cancelled' WHERE run_id = ?",
            (replacement_run_id,),
        )

    worker.run_once()
    worker.run_once()
    assert (
        LookupService(database).lookup(registration.paper_id)["paper"]["status"]
        == "active"
    )
    with database.connection() as connection:
        excluded = connection.execute(
            "SELECT count(*) FROM field_exclusions WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()[0]
    assert excluded == 1


def test_failed_verification_can_retry_same_extraction_with_a_new_audit_attempt(
    database: Database, settings
) -> None:
    registration, _worker = run_i1_i2_i3_i6(database, settings, include_bad_claim=True)
    with database.connection() as connection:
        extraction_id = connection.execute(
            "SELECT extraction_id FROM extractions WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()[0]
        first_attempt_count = connection.execute(
            "SELECT count(*) FROM verification_results WHERE extraction_id = ?",
            (extraction_id,),
        ).fetchone()[0]

    with TestClient(create_app(settings)) as client:
        response = client.post(f"/api/runs/{registration.run_id}/retry-verification")
    assert response.status_code == 200
    assert response.json()["reused_extraction"] is True

    class AcceptAllVerifier:
        def verify(self, **_kwargs) -> VerificationDecision:
            return VerificationDecision(
                faithfulness="clean",
                context="clean",
                hedge="clean",
                reason="The supplied evidence directly supports the target.",
            )

    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="verification-retry-worker",
        handlers={
            "I3_verify": I3VerifyHandler(database, settings, AcceptAllVerifier()),
            "I6_activate": I6ActivationHandler(database, settings),
        },
    )
    worker.run_once()
    worker.run_once()

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        extraction_ids = connection.execute(
            "SELECT DISTINCT extraction_id FROM verification_results WHERE extraction_id = ?",
            (extraction_id,),
        ).fetchall()
        attempts = connection.execute(
            "SELECT count(*) FROM verification_results WHERE extraction_id = ?",
            (extraction_id,),
        ).fetchone()[0]
        event = connection.execute(
            """
            SELECT details_json FROM pipeline_run_events
            WHERE run_id = ? AND event_type = 'requeued'
              AND details_json LIKE '%\"reused_extraction\":true%'
            """,
            (registration.run_id,),
        ).fetchone()
    assert run["status"] == "active"
    assert len(extraction_ids) == 1
    assert attempts > first_attempt_count
    assert json.loads(event["details_json"])["reused_extraction"] is True


def test_excluded_claim_can_be_manually_reviewed_as_a_new_audited_revision(
    database: Database, settings
) -> None:
    registration, worker = run_i1_i2_i3_i6(database, settings, include_bad_claim=True)
    with database.connection() as connection:
        excluded_source = connection.execute(
            "SELECT claim_id FROM claims WHERE verification_status = 'failed'"
        ).fetchone()
    assert excluded_source is not None

    with TestClient(create_app(settings)) as client:
        excluded = client.post(
            f"/api/runs/{registration.run_id}/exclude-failed",
            data={"reason": "Hold for personal evidence review"},
        )
    assert excluded.status_code == 200
    worker.run_once()
    worker.run_once()

    with TestClient(create_app(settings)) as client:
        queue = client.get("/review")
        corrected = client.post(
            f"/api/reviews/claims/{excluded_source['claim_id']}",
            data={
                "proposed_claim_kind": "method",
                "proposed_claim_text": "The authors tested the system.",
                "reason": "The exact sentence directly states that the system was tested.",
                "confirm": "true",
            },
        )
        lookup = client.get(f"/api/lookup?paper={registration.paper_id}")

    assert queue.status_code == 200
    assert "Review claims" in queue.text
    assert "Archive and decision log" in queue.text
    assert 'href="/archive"' in queue.text
    assert '<details class="card"' not in queue.text
    assert "A limitation was reported." in queue.text
    assert queue.text.count('class="review-form claim-decision-form"') == 1
    assert queue.text.count('<input type="hidden" name="reason">') == 1
    assert "The evidence supports the complete claim" in queue.text
    assert "This is a duplicate or garbage extraction" in queue.text
    assert 'class="other-reason-details" hidden' in queue.text
    assert 'name="reason_other"' in queue.text
    assert "Accept reviewed claim" in queue.text
    assert "Reject and archive" in queue.text
    assert "Completely false or garbage extraction?" not in queue.text
    assert corrected.status_code == 200
    corrected_id = corrected.json()["claim_id"]
    correction_id = corrected.json()["correction_id"]
    claims = lookup.json()["claims"]
    reviewed = next(item for item in claims if item["claim_id"] == corrected_id)
    assert reviewed["claim_kind"] == "method"
    assert reviewed["claim_text"] == "The authors tested the system."
    assert reviewed["verification_status"] == "qualified"

    with database.connection() as connection:
        original = connection.execute(
            "SELECT verification_status FROM claims WHERE claim_id = ?",
            (excluded_source["claim_id"],),
        ).fetchone()
        revision = connection.execute(
            "SELECT predecessor_claim_id FROM claims WHERE claim_id = ?",
            (corrected_id,),
        ).fetchone()
        correction = connection.execute(
            """
            SELECT status, evidence_span_id, decided_at FROM corrections
            WHERE target_type = 'claim' AND target_id = ?
            """,
            (excluded_source["claim_id"],),
        ).fetchone()
        active_indexes = connection.execute(
            """
            SELECT index_path FROM index_generations
            WHERE paper_id = ? AND status = 'active'
            """,
            (registration.paper_id,),
        ).fetchall()
    assert original["verification_status"] == "excluded"
    assert revision["predecessor_claim_id"] == excluded_source["claim_id"]
    assert correction["status"] == "edited"
    assert correction["evidence_span_id"]
    assert correction["decided_at"]
    assert len(active_indexes) == 1
    index_payload = json.loads(
        (settings.data_dir.resolve() / active_indexes[0]["index_path"]).read_text(
            encoding="utf-8"
        )
    )
    assert any(item["claim_id"] == corrected_id for item in index_payload["claims"])

    with TestClient(create_app(settings)) as client:
        archive = client.get("/archive")
        revoked = client.post(
            f"/api/reviews/{correction_id}/revoke",
            data={"reason": "Return this item to the queue for another source check."},
        )
        reopened_queue = client.get("/review")
        lookup_after_revoke = client.get(f"/api/lookup?paper={registration.paper_id}")
    assert "accepted with edits" in archive.text
    assert "Why are you reopening this item?" in archive.text
    assert "I want to re-check the source" in archive.text
    assert "The prior decision was mistaken" in archive.text
    assert "New context changed my decision" in archive.text
    assert 'class="other-reason-details" hidden' in archive.text
    assert "/pdf/view?page=" in archive.text
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "reversed"
    assert "A limitation was reported." in reopened_queue.text
    assert all(
        item["claim_id"] != corrected_id
        for item in lookup_after_revoke.json()["claims"]
    )
    with database.connection() as connection:
        reversed_correction = connection.execute(
            "SELECT status FROM corrections WHERE correction_id = ?",
            (correction_id,),
        ).fetchone()
        reversed_revision = connection.execute(
            "SELECT verification_status FROM claims WHERE claim_id = ?",
            (corrected_id,),
        ).fetchone()
        current_index = connection.execute(
            """
            SELECT index_path FROM index_generations
            WHERE paper_id = ? AND status = 'active'
            """,
            (registration.paper_id,),
        ).fetchone()
    assert reversed_correction["status"] == "reversed"
    assert reversed_revision["verification_status"] == "excluded"
    revoked_index_payload = json.loads(
        (settings.data_dir.resolve() / current_index["index_path"]).read_text(
            encoding="utf-8"
        )
    )
    assert all(
        item["claim_id"] != corrected_id for item in revoked_index_payload["claims"]
    )

    review_service = ManualReviewService(database, settings)
    pending_after_revoke = review_service.list_pending()
    assert [item["claim_id"] for item in pending_after_revoke] == [
        excluded_source["claim_id"]
    ]
    with pytest.raises(ReviewError, match="not an excluded claim"):
        review_service.approve_claim(
            corrected_id,
            proposed_claim_kind="method",
            proposed_claim_text="The authors tested the system.",
            reason="A reviewed successor must never become a second queue root.",
        )

    with TestClient(create_app(settings)) as client:
        accepted_again = client.post(
            f"/api/reviews/claims/{excluded_source['claim_id']}",
            data={
                "proposed_claim_kind": "method",
                "proposed_claim_text": "The authors tested the system.",
                "reason": "The source was checked again and supports this wording.",
                "confirm": "true",
            },
        )
        consolidated_archive = client.get("/archive")
    assert accepted_again.status_code == 200
    accepted_again_id = accepted_again.json()["claim_id"]
    assert "Archive and decision log (1)" in consolidated_archive.text
    assert consolidated_archive.text.count('class="card archive-item"') == 1
    archive_items = review_service.list_archive()
    assert len(archive_items) == 1
    assert [event["action"] for event in archive_items[0]["events"]] == [
        "edited",
        "reversed",
        "edited",
    ]
    with database.connection() as connection:
        active_lineage_claims = connection.execute(
            """
            SELECT claim_id FROM claims
            WHERE lineage_id = (
              SELECT lineage_id FROM claims WHERE claim_id = ?
            ) AND verification_status IN ('verified','qualified')
            """,
            (excluded_source["claim_id"],),
        ).fetchall()
    assert [row["claim_id"] for row in active_lineage_claims] == [accepted_again_id]


def test_lookup_rejects_pending_or_unknown_papers(database: Database) -> None:
    try:
        LookupService(database).lookup("missing")
    except PaperNotFound:
        pass
    else:
        raise AssertionError("missing paper should not resolve")


def test_garbage_claim_can_be_rejected_archived_and_reopened(
    database: Database, settings
) -> None:
    registration, worker = run_i1_i2_i3_i6(database, settings, include_bad_claim=True)
    with database.connection() as connection:
        source = connection.execute(
            "SELECT claim_id FROM claims WHERE verification_status = 'failed'"
        ).fetchone()
    assert source is not None
    with TestClient(create_app(settings)) as client:
        excluded = client.post(
            f"/api/runs/{registration.run_id}/exclude-failed",
            data={"reason": "Hold for personal evidence review"},
        )
    assert excluded.status_code == 200
    worker.run_once()
    worker.run_once()

    with TestClient(create_app(settings)) as client:
        rejected = client.post(
            f"/api/reviews/claims/{source['claim_id']}/reject",
            data={
                "reason": "The extraction is completely false and should not be used."
            },
        )
        archived_page = client.get("/archive")
        queue_page = client.get("/review")
    assert rejected.status_code == 200
    correction_id = rejected.json()["correction_id"]
    assert "rejected as bad extraction" in archived_page.text
    assert "No excluded claims need review" in queue_page.text

    with TestClient(create_app(settings)) as client:
        reopened = client.post(
            f"/api/reviews/{correction_id}/revoke",
            data={"reason": "Reopen this item for a second review."},
        )
        queue_page = client.get("/review")
    assert reopened.status_code == 200
    assert reopened.json()["revoked_claim_id"] is None
    assert "A limitation was reported." in queue_page.text
    with database.connection() as connection:
        decision = connection.execute(
            "SELECT status FROM corrections WHERE correction_id = ?",
            (correction_id,),
        ).fetchone()
        actions = [
            row["action"]
            for row in connection.execute(
                """
                SELECT action FROM correction_events
                WHERE correction_id = ? ORDER BY created_at, event_id
                """,
                (correction_id,),
            )
        ]
    assert decision["status"] == "reversed"
    assert actions == ["rejected", "reversed"]


def test_review_reason_summary_uses_complete_concise_sentences() -> None:
    summary = ManualReviewService._concise_verifier_reason(
        "The quote supports the sample size. It does not support the lambda-expression detail. "
        "The value and scope are otherwise supported, but this legacy record was cut",
        faithfulness="contradicted",
        context="clean",
        hedge="clean",
    )

    assert summary == "It does not support the lambda-expression detail."
    table_summary = ManualReviewService._concise_verifier_reason(
        "The source contains a result table. The values are listed, but the evidence does not "
        "specify which of the",
        faithfulness="insufficient_evidence",
        context="clean",
        hedge="clean",
    )
    assert table_summary == (
        "Automatic verification could not unambiguously map the table values to their headers."
    )


def test_openai_compatible_provider_envelopes(settings) -> None:
    extraction_json = ModelExtractionPayload(
        navigation_summary="summary",
        claims=[
            ModelClaimProposal(
                claim_kind="method",
                claim_text="Tested.",
                evidence=[EvidenceSelection(evidence_id="evidence-1")],
            )
        ],
    ).model_dump_json()
    verification_json = VerificationDecision(
        faithfulness="clean", context="qualified", hedge="qualified", reason="scope"
    ).model_dump_json()
    answer_json = json.dumps(
        {
            "abstained": False,
            "abstention_reason": None,
            "answer_claims": [
                {
                    "statement": "Tested.",
                    "citations": [{"citation_key": "citation-1"}],
                }
            ],
        }
    )

    request_bodies: list[dict[str, object]] = []

    def transport(request: httpx.Request) -> httpx.Response:
        body = request.read()
        request_bodies.append(json.loads(body))
        if b"single_paper_grounded_answer" in body:
            content = answer_json
        elif b"source_context_verification" in body:
            content = verification_json
        else:
            content = extraction_json
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    configured = settings.model_copy(
        update={
            "extraction_model": "local-model",
            "verification_model": "local-verifier",
            "answer_model": "local-answer",
        }
    )
    mock = httpx.MockTransport(transport)
    extracted = OpenAICompatibleExtractionProvider(configured, transport=mock).extract(
        ExtractionDocument(
            paper_id="p-1",
            document_version_id="dv-1",
            parse_id="dp-1",
            title="Paper",
            chunks=[{"source_id": "ch-1", "text": "Tested."}],
            tables=[],
        )
    )
    decision = OpenAICompatibleVerificationProvider(configured, transport=mock).verify(
        target_type="claim", statement="Tested.", hedges="", evidence=[]
    )
    answer = OpenAICompatibleAnswerProvider(configured, transport=mock).answer(
        question="What was tested?",
        paper={"paper_id": "p-1", "title": "Paper"},
        ledger=[
            {
                "claim_id": "cl-1",
                "claim_text": "Tested.",
                "evidence": [{"span_id": "sp-1", "quote_text": "Tested."}],
            }
        ],
    )
    assert extracted.claims[0].claim_text == "Tested."
    assert extracted.claims[0].evidence[0].source_id == "ch-1"
    assert decision.final_status == "qualified"
    assert answer.answer_claims[0].citations[0].span_id == "sp-1"
    extraction_request = next(
        body
        for body in request_bodies
        if body.get("response_format", {}).get("json_schema", {}).get("name")
        == "verified_literature_extraction"
    )
    assert extraction_request["max_tokens"] == 2048
    assert extraction_request["response_format"]["json_schema"]["schema"]["$defs"][
        "EvidenceSelection"
    ]["properties"]["evidence_id"]["enum"] == ["evidence-1"]
    assert "ch-1" not in extraction_request["messages"][1]["content"]
    verification_request = next(
        body
        for body in request_bodies
        if body.get("response_format", {}).get("json_schema", {}).get("name")
        == "source_context_verification"
    )
    assert verification_request["max_tokens"] == 512
    assert (
        verification_request["response_format"]["json_schema"]["schema"]["properties"][
            "reason"
        ]["maxLength"]
        == 240
    )
    assert (
        verification_request["response_format"]["json_schema"]["schema"]["properties"][
            "reason"
        ]["minLength"]
        == 1
    )
    assert (
        "one direct, complete reason sentence under 240 characters"
        in (verification_request["messages"][1]["content"])
    )
    verification_prompt = verification_request["messages"][1]["content"]
    assert (
        "faithfulness=clean when the statement is directly stated"
        in verification_prompt
    )
    assert "The reason must agree with the labels" in verification_prompt
    assert "use exactly: Directly supported." in verification_prompt
    assert (
        "preserved in either the statement text or the hedges field"
        in verification_prompt
    )
    assert (
        "directly stated or fully entailed"
        in verification_request["response_format"]["json_schema"]["schema"][
            "properties"
        ]["faithfulness"]["description"]
    )
    answer_request = next(
        body
        for body in request_bodies
        if body.get("response_format", {}).get("json_schema", {}).get("name")
        == "single_paper_grounded_answer"
    )
    assert answer_request["max_tokens"] == 768
    assert answer_request["response_format"]["json_schema"]["schema"]["$defs"][
        "ModelCitationReference"
    ]["properties"]["citation_key"]["enum"] == ["citation-1"]
