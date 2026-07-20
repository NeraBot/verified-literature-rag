from __future__ import annotations

import json
from collections import Counter
from io import BytesIO

import httpx

from conftest import make_pdf
from test_parsing import VALID_TEI, grobid_transport
from test_phase1_vertical import FixtureExtractor
from verified_rag.extraction import (
    ClaimProposal,
    EvidenceProposal,
    EvidenceSelection,
    EvidenceSource,
    ExtractionDocument,
    ExtractionOutputInvalid,
    ExtractionPayload,
    I2ExtractHandler,
    ModelClaimProposal,
    ModelExtractionPayload,
    OpenAICompatibleExtractionProvider,
    resolve_evidence,
)
from verified_rag.parsing import GrobidClient, I1ParseHandler
from verified_rag.uploads import UploadService
from verified_rag.worker import PipelineWorker, WorkerRepository
from verified_rag.verification import I3VerifyHandler, VerificationDecision


def test_model_selects_an_exact_sentence_alias_without_copying_or_ambiguity(
    settings,
) -> None:
    model_payload = ModelExtractionPayload(
        claims=[
            ModelClaimProposal(
                claim_kind="method",
                claim_text="The repeated procedure was used.",
                evidence=[EvidenceSelection(evidence_id="evidence-2")],
            )
        ]
    ).model_dump_json()
    requests: list[dict[str, object]] = []

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.read()))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": model_payload}}]}
        )

    configured = settings.model_copy(update={"extraction_model": "small-local-model"})
    source_text = "Repeated procedure. Repeated procedure."
    extracted = OpenAICompatibleExtractionProvider(
        configured, transport=httpx.MockTransport(transport)
    ).extract(
        ExtractionDocument(
            paper_id="p-test",
            document_version_id="dv-test",
            parse_id="dp-test",
            title="Repeated evidence",
            chunks=[
                {
                    "source_id": "ch-private-durable-id",
                    "section": "Methods",
                    "page_start": 1,
                    "page_end": 1,
                    "text": source_text,
                }
            ],
            tables=[],
        )
    )
    proposal = extracted.claims[0].evidence[0]
    resolved = resolve_evidence(
        proposal,
        {
            "ch-private-durable-id": EvidenceSource(
                source_id="ch-private-durable-id",
                source_kind="text",
                text=source_text,
                page_start=1,
                page_end=1,
                section="Methods",
                char_start=100,
                bbox_json='[{"page":1}]',
            )
        },
    )

    assert proposal.quote_text == "Repeated procedure."
    assert proposal.source_offset_start == source_text.rfind("Repeated")
    assert resolved.char_start == 100 + source_text.rfind("Repeated")
    prompt = requests[0]["messages"][1]["content"]
    assert "evidence-2" in prompt
    assert "ch-private-durable-id" not in prompt


class _FailOneSectionOnce:
    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()

    def extract(self, document: ExtractionDocument) -> ExtractionPayload:
        source = (document.chunks or document.tables)[0]
        section = str(source.get("section") or source.get("caption"))
        self.calls[section] += 1
        if section == "Results" and self.calls[section] == 1:
            raise ExtractionOutputInvalid("temporary malformed output for Results")
        text = str(source["text"])
        return ExtractionPayload(
            navigation_summary=f"Summary for {section}.",
            claims=[
                ClaimProposal(
                    claim_kind=("key_result" if section == "Results" else "method"),
                    claim_text=f"Supported statement from {section}.",
                    evidence=[
                        EvidenceProposal(
                            source_id=str(source["source_id"]), quote_text=text
                        )
                    ],
                )
            ],
        )


def test_failed_section_retries_without_repeating_completed_sections(
    database, settings
) -> None:
    second_section = b"""
      <div>
        <head coords="1,40,300,120,14">Results</head>
        <p coords="1,40,330,500,40"><s coords="1,40,330,500,20">We observed improved speed.</s></p>
      </div>
    """
    tei = VALID_TEI.replace(b"</div>", b"</div>" + second_section, 1)
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="section checkpoint")),
        filename="section-checkpoint.pdf",
        content_type="application/pdf",
        title="Section checkpoint paper",
    )
    provider = _FailOneSectionOnce()
    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="section-worker",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(settings, transport=grobid_transport(tei)),
            ),
            "I2_extract": I2ExtractHandler(database, settings, provider),
        },
    )

    worker.run_once()
    worker.run_once()
    with database.connection() as connection:
        first_status = connection.execute(
            "SELECT status, error_code FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
    assert tuple(first_status) == ("retrying", "extraction_output_invalid")

    worker.run_once()
    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        checkpoints = connection.execute(
            """
            SELECT section, status, attempt_count
            FROM extraction_unit_checkpoints
            WHERE run_id = ? ORDER BY ordinal
            """,
            (registration.run_id,),
        ).fetchall()
        claim_count = connection.execute(
            """
            SELECT count(*) FROM claims c JOIN extractions e USING (extraction_id)
            WHERE e.run_id = ?
            """,
            (registration.run_id,),
        ).fetchone()[0]

    assert tuple(run) == ("queued", "I3_verify")
    assert all(row["status"] == "completed" for row in checkpoints)
    attempts = {row["section"]: row["attempt_count"] for row in checkpoints}
    assert attempts["Methods"] == 1
    assert attempts["Results"] == 2
    assert provider.calls["Methods"] == 1
    assert provider.calls["Results"] == 2
    assert claim_count == len(checkpoints)


class _BatchOnlyVerifier:
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []

    def verify(self, **_kwargs):
        raise AssertionError("I3 should use the provider's batch interface")

    def verify_batch(
        self, requests: list[dict[str, object]]
    ) -> list[VerificationDecision]:
        self.requests.extend(requests)
        return [
            VerificationDecision(
                faithfulness="clean",
                context="clean",
                hedge="clean",
                reason="The target is directly supported.",
            )
            for _request in requests
        ]


def test_i3_batches_model_checks_after_deterministic_anchor_validation(
    database, settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="batch verification")),
        filename="batch-verification.pdf",
        content_type="application/pdf",
        title="Batch verification paper",
    )
    setup_worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="batch-setup",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                settings,
                client=GrobidClient(settings, transport=grobid_transport()),
            ),
            "I2_extract": I2ExtractHandler(database, settings, FixtureExtractor()),
        },
    )
    setup_worker.run_once()
    setup_worker.run_once()

    verifier = _BatchOnlyVerifier()
    verification_worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="batch-verifier",
        handlers={"I3_verify": I3VerifyHandler(database, settings, verifier)},
    )
    verification_worker.run_once()

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
    assert tuple(run) == ("queued", "I6_activate")
    assert len(verifier.requests) == 3
