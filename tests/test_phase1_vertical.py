from __future__ import annotations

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
    EvidenceProposal,
    ExtractionDocument,
    ExtractionPayload,
    I2ExtractHandler,
    OpenAICompatibleExtractionProvider,
)
from verified_rag.goldens import Phase1GoldenHarness
from verified_rag.lookup import LookupService, PaperNotFound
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
        chunk_id = str(document.chunks[0]["source_id"])
        table_id = str(document.tables[0]["source_id"])
        claims = [
            ClaimProposal(
                claim_kind="method",
                claim_text="The authors tested the system.",
                hedges="",
                evidence=[EvidenceProposal(source_id=chunk_id, quote_text="We tested the system.")],
            ),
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
            ),
        ]
        if self.include_bad_claim:
            claims.append(
                ClaimProposal(
                    claim_kind="limitation",
                    claim_text="A limitation was reported.",
                    hedges="",
                    evidence=[EvidenceProposal(source_id=chunk_id, quote_text="Not in source")],
                )
            )
        return ExtractionPayload(
            navigation_summary="A compact test paper.",
            claims=claims,
            study_attributes=[
                AttributeProposal(
                    name="validation",
                    value="system test",
                    evidence=EvidenceProposal(
                        source_id=chunk_id, quote_text="We tested the system."
                    ),
                )
            ],
        )


class CleanVerifier:
    def verify(self, **kwargs) -> VerificationDecision:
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


class InvalidCitationProvider:
    def answer(self, *, question, paper, ledger) -> AnswerDraft:
        return AnswerDraft(
            answer_claims=[
                AnswerClaimDraft(
                    statement="This must not be accepted.",
                    citations=[CitationReference(claim_id="cl-outside", span_id="sp-outside")],
                )
            ]
        )


def run_i1_i2_i3_i6(
    database: Database,
    settings,
    *,
    include_bad_claim: bool = False,
):
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="phase one")),
        filename="phase-one.pdf",
        content_type="application/pdf",
        title="Phase One Paper",
        authors=["Ada Lovelace"],
        doi="10.1000/phase1",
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
                database, settings, FixtureExtractor(include_bad_claim=include_bad_claim)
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


def test_complete_phase1_pipeline_lookup_goldens_and_ui(database: Database, settings) -> None:
    registration, _worker = run_i1_i2_i3_i6(database, settings)
    lookup = LookupService(database).lookup("10.1000/phase1")

    assert lookup["paper"]["status"] == "active"
    assert {claim["claim_kind"] for claim in lookup["claims"]} == {"method", "key_result"}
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
            ("q-table", "table_fact", '{"paper":"Phase One Paper","claim_contains":"0.95","source_kind":"table"}'),
            ("q-qualifier", "qualifier", '{"paper":"Phase One Paper","claim_contains":"accuracy","hedge_contains":"reported"}'),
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
        assert "Phase One Paper" in client.get("/library").text
        assert "Navigation summary" in client.get(f"/library/{registration.paper_id}").text
        assert "Evidence inspector" in client.get(f"/evidence/{span_id}").text
        assert client.get(f"/api/lookup?paper={registration.paper_id}").status_code == 200
        assert client.get(f"/api/evidence/{span_id}").json()["span_id"] == span_id
        assert client.get(f"/library/{registration.paper_id}/pdf").status_code == 200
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
    assert run["status"] == "active"
    assert generation["status"] == "active"
    assert (settings.data_dir.resolve() / generation["index_path"]).is_file()
    assert tables["extraction_status"] == "structured"
    assert "Accuracy" in tables["cells_json"]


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
    abstained = service.ask(
        paper=registration.paper_id,
        question="What was the sample size?",
    )

    assert supported["answer_text"] == "The authors tested the system."
    assert supported["answer_claims"][0]["citations"][0]["span_id"].startswith("sp-")
    assert table["answer_text"] == "The paper reported an accuracy of 0.95."
    table_span_id = table["answer_claims"][0]["citations"][0]["span_id"]
    assert LookupService(database).evidence_detail(table_span_id)["source_kind"] == "table"
    assert qualified["answer_text"] == "The paper reported an accuracy of 0.95."
    assert abstained["abstained"] is True
    assert abstained["answer_claims"] == []
    assert len(provider.questions) == 3

    detail = service.query_detail(table["query_run_id"])
    assert detail["paper_id"] == registration.paper_id
    assert detail["retrieval"]["strategy"] == "single_paper_lexical_v1"
    assert detail["answer_claims"][0]["citations"][0]["span_id"] == table_span_id

    with database.connection() as connection:
        query_rows = connection.execute(
            """
            SELECT status, paper_id, document_version_id, extraction_id,
                   abstained, reviewer_status
            FROM query_runs ORDER BY created_at, query_run_id
            """
        ).fetchall()
        mappings = connection.execute("SELECT count(*) FROM answer_claims").fetchone()[0]
        query_pipeline_rows = connection.execute(
            "SELECT status FROM pipeline_runs WHERE run_kind = 'query'"
        ).fetchall()
    assert len(query_rows) == 4
    assert all(row["status"] == "completed" for row in query_rows)
    assert all(row["paper_id"] == registration.paper_id for row in query_rows)
    assert all(row["document_version_id"] for row in query_rows)
    assert all(row["extraction_id"] for row in query_rows)
    assert [row["abstained"] for row in query_rows].count(1) == 1
    assert all(row["reviewer_status"] == "unreviewed_trial" for row in query_rows)
    assert mappings == 3
    assert all(row["status"] == "completed" for row in query_pipeline_rows)

    api_provider = TrialAnswerProvider()
    with TestClient(create_app(settings, answer_provider=api_provider)) as client:
        assert "Ask one verified paper" in client.get("/ask").text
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
        mappings = connection.execute("SELECT count(*) FROM answer_claims").fetchone()[0]
    assert query["status"] == "failed"
    assert tuple(run) == ("failed", "answer_validation_failed")
    assert mappings == 0


def test_failed_verification_can_be_explicitly_excluded_and_requeued(
    database: Database, settings
) -> None:
    registration, worker = run_i1_i2_i3_i6(
        database, settings, include_bad_claim=True
    )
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
        replacement = client.post(
            f"/api/runs/{registration.run_id}/retry-extraction"
        )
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
    assert LookupService(database).lookup(registration.paper_id)["paper"]["status"] == "active"
    with database.connection() as connection:
        excluded = connection.execute(
            "SELECT count(*) FROM field_exclusions WHERE run_id = ?", (registration.run_id,)
        ).fetchone()[0]
    assert excluded == 1


def test_lookup_rejects_pending_or_unknown_papers(database: Database) -> None:
    try:
        LookupService(database).lookup("missing")
    except PaperNotFound:
        pass
    else:
        raise AssertionError("missing paper should not resolve")


def test_openai_compatible_provider_envelopes(settings) -> None:
    extraction_json = ExtractionPayload(
        navigation_summary="summary",
        claims=[
            ClaimProposal(
                claim_kind="method",
                claim_text="Tested.",
                evidence=[EvidenceProposal(source_id="ch-1", quote_text="Tested.")],
            )
        ],
    ).model_dump_json()
    verification_json = VerificationDecision(
        faithfulness="clean", context="qualified", hedge="qualified", reason="scope"
    ).model_dump_json()
    answer_json = AnswerDraft(
        answer_claims=[
            AnswerClaimDraft(
                statement="Tested.",
                citations=[CitationReference(claim_id="cl-1", span_id="sp-1")],
            )
        ]
    ).model_dump_json()

    def transport(request: httpx.Request) -> httpx.Response:
        body = request.read()
        if b"single_paper_grounded_answer" in body:
            content = answer_json
        elif b"source_context_verification" in body:
            content = verification_json
        else:
            content = extraction_json
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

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
    assert decision.final_status == "qualified"
    assert answer.answer_claims[0].citations[0].span_id == "sp-1"
