from __future__ import annotations

import json
from collections import Counter
from io import BytesIO

import httpx
from conftest import make_pdf
from test_parsing import VALID_TEI, grobid_transport
from test_phase1_vertical import FixtureEmbeddingProvider, FixtureExtractor

from verified_rag.activation import I6ActivationHandler
from verified_rag.evidence_objects import I3EvidenceFidelityHandler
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
    build_model_evidence_units,
    discover_extraction_candidates,
    resolve_evidence,
)
from verified_rag.parser_first import I2ParserFirstHandler
from verified_rag.parsing import GrobidClient, I1ParseHandler
from verified_rag.retrieval import CorpusIndexBuilder
from verified_rag.uploads import UploadService
from verified_rag.verification import (
    I3VerifyHandler,
    VerificationDecision,
    VerificationUnavailable,
    _verification_context,
)
from verified_rag.worker import (
    PipelineWorker,
    RunClaim,
    StepOutcome,
    WorkerRepository,
)


def test_parser_first_i2_activates_and_indexes_without_model_or_claims(
    database, settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="parser first")),
        filename="parser-first.pdf",
        content_type="application/pdf",
        title="Parser First Paper",
    )

    def semantic_must_not_run(_claim):
        raise AssertionError("Normal ingestion must not run semantic enrichment")

    worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="parser-first-worker",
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

    worker.run_once()
    worker.run_once()
    worker.run_once()
    worker.run_once()

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        extraction = connection.execute(
            """
            SELECT extraction_id, extraction_mode, navigation_summary
            FROM extractions WHERE run_id = ?
            """,
            (registration.run_id,),
        ).fetchone()
        claim_count = connection.execute(
            "SELECT count(*) FROM claims WHERE extraction_id = ?",
            (extraction["extraction_id"],),
        ).fetchone()[0]
        verification_step = connection.execute(
            """
            SELECT status FROM pipeline_steps
            WHERE run_id = ? AND step_name = 'I3_verify'
            """,
            (registration.run_id,),
        ).fetchone()
        evidence_states = {
            row["verification_state"]: row["count"]
            for row in connection.execute(
                """
                SELECT verification_state, count(*) AS count
                FROM current_evidence_objects
                WHERE extraction_id = ?
                GROUP BY verification_state
                """,
                (extraction["extraction_id"],),
            )
        }

    assert tuple(run) == ("active", None)
    assert extraction["extraction_mode"] == "parser_grounded"
    assert extraction["navigation_summary"] is None
    assert claim_count == 0
    assert verification_step["status"] == "completed"
    assert evidence_states["accepted"] > 0
    assert "admitted" not in evidence_states

    built = CorpusIndexBuilder(
        database,
        settings,
        FixtureEmbeddingProvider(),
    ).build()
    assert built["chunk_count"] > 0
    assert built["summary_count"] == 1
    assert built["source_record_count"] > 0
    assert built["evidence_record_count"] == 0


def test_parser_first_i2_routes_explicit_reextraction_to_semantic_enrichment(
    database, settings
) -> None:
    received: list[str] = []

    def semantic_enrichment(claim: RunClaim) -> StepOutcome:
        received.append(claim.run_id)
        return StepOutcome(next_step="I3_verify")

    claim = RunClaim(
        run_id="r-semantic",
        paper_id="p-semantic",
        document_version_id="dv-semantic",
        run_kind="re_extraction",
        current_step="I2_extract",
        config_version="cfg-semantic",
        owner="test",
        lease_expires_at="2099-01-01T00:00:00+00:00",
    )
    outcome = I2ParserFirstHandler(
        database,
        settings,
        semantic_enrichment,
    )(claim)

    assert received == ["r-semantic"]
    assert outcome.next_step == "I3_verify"


def test_verification_context_includes_bounded_adjacent_immutable_chunks() -> None:
    sources = {
        "previous": EvidenceSource(
            source_id="previous",
            source_kind="text",
            text="Table 2: MapTask results",
            page_start=4,
            page_end=4,
            section="Results",
            char_start=0,
            bbox_json="[]",
            source_ordinal=1,
        ),
        "selected": EvidenceSource(
            source_id="selected",
            source_kind="text",
            text="Julia + W2V 61.67%",
            page_start=4,
            page_end=4,
            section="Results",
            char_start=25,
            bbox_json="[]",
            source_ordinal=2,
        ),
        "following": EvidenceSource(
            source_id="following",
            source_kind="text",
            text="The best result used both features.",
            page_start=4,
            page_end=4,
            section="Results",
            char_start=45,
            bbox_json="[]",
            source_ordinal=3,
        ),
    }

    context = _verification_context(sources["selected"], sources)

    assert "Table 2: MapTask results" in context
    assert "Julia + W2V 61.67%" in context
    assert "The best result used both features." in context
    assert context.index("Table 2") < context.index("Julia + W2V")
    assert context.index("Julia + W2V") < context.index("The best result")
    assert len(context) <= 12_000


def test_table_evidence_units_repeat_caption_and_row_column_headers() -> None:
    units, _aliases = build_model_evidence_units(
        ExtractionDocument(
            paper_id="p-test",
            document_version_id="dv-test",
            parse_id="dp-test",
            title="Table context",
            chunks=[],
            tables=[
                {
                    "source_id": "tb-test",
                    "caption": "Thirty-day outcomes",
                    "page_start": 2,
                    "page_end": 2,
                    "text": "Group | Mortality | Treatment | 5.0% | Control | 8.4%",
                    "cells": [
                        {"row": 0, "column": 0, "text": "Group", "role": "head"},
                        {"row": 0, "column": 1, "text": "Mortality", "role": "head"},
                        {"row": 1, "column": 0, "text": "Treatment"},
                        {"row": 1, "column": 1, "text": "5.0%"},
                        {"row": 2, "column": 0, "text": "Control"},
                        {"row": 2, "column": 1, "text": "8.4%"},
                    ],
                }
            ],
        )
    )
    value = next(unit for unit in units if unit["text"] == "5.0%")
    assert value["table_cell"]["headers"] == {
        "caption": "Thirty-day outcomes",
        "column_headers": ["Mortality"],
        "row_headers": ["Treatment"],
    }


def test_candidate_discovery_builds_only_exact_source_literal_claims() -> None:
    units, aliases = build_model_evidence_units(
        ExtractionDocument(
            paper_id="p-test",
            document_version_id="dv-test",
            parse_id="dp-test",
            title="Candidate routing",
            chunks=[
                {
                    "source_id": "ch-methods",
                    "section": "Methods",
                    "page_start": 2,
                    "page_end": 2,
                    "text": (
                        "The study used stochastic gradient optimization. "
                        "Background material is provided next."
                    ),
                }
            ],
            tables=[],
        )
    )

    plan = discover_extraction_candidates(units, aliases)

    assert len(plan.deterministic_claims) == 1
    claim = plan.deterministic_claims[0]
    assert claim.claim_kind == "method"
    assert claim.claim_text == "The study used stochastic gradient optimization."
    assert claim.evidence[0].quote_text == claim.claim_text
    assert claim.evidence[0].source_id == "ch-methods"
    assert claim.evidence[0].source_offset_start == 0
    assert plan.ignored_aliases == ("evidence-2",)
    assert plan.model_request_required is False


def test_candidate_discovery_routes_kind_conflicts_and_numeric_tables_to_model() -> None:
    units, aliases = build_model_evidence_units(
        ExtractionDocument(
            paper_id="p-test",
            document_version_id="dv-test",
            parse_id="dp-test",
            title="Ambiguity routing",
            chunks=[
                {
                    "source_id": "ch-ambiguous",
                    "section": "Methods and data",
                    "page_start": 3,
                    "page_end": 3,
                    "text": "We used the benchmark dataset for training.",
                }
            ],
            tables=[
                {
                    "source_id": "tb-ambiguous",
                    "caption": "Accuracy",
                    "page_start": 4,
                    "page_end": 4,
                    "text": "Model | Score | Adam | 94.1%",
                    "cells": [
                        {"row": 0, "column": 0, "text": "Model", "role": "head"},
                        {"row": 0, "column": 1, "text": "Score", "role": "head"},
                        {"row": 1, "column": 0, "text": "Adam"},
                        {"row": 1, "column": 1, "text": "94.1%"},
                    ],
                }
            ],
        )
    )

    plan = discover_extraction_candidates(units, aliases)

    assert plan.deterministic_claims == ()
    assert "evidence-1" in plan.ambiguous_aliases
    assert "evidence-5" in plan.ambiguous_aliases
    assert plan.model_request_required is True
    assert plan.manifest()["model_request_count"] == 1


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


def test_extraction_batches_evidence_units_and_merges_results(settings) -> None:
    requests: list[dict[str, object]] = []

    def transport(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read())
        requests.append(body)
        allowed = body["response_format"]["json_schema"]["schema"]["$defs"][
            "EvidenceSelection"
        ]["properties"]["evidence_id"]["enum"]
        selected = allowed[0]
        content = ModelExtractionPayload(
            claims=[
                ModelClaimProposal(
                    claim_kind="method",
                    claim_text=f"Supported by {selected}.",
                    evidence=[EvidenceSelection(evidence_id=selected)],
                )
            ]
        ).model_dump_json()
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    configured = settings.model_copy(
        update={
            "extraction_model": "small-local-model",
            "extraction_evidence_batch_size": 2,
        }
    )
    extracted = OpenAICompatibleExtractionProvider(
        configured, transport=httpx.MockTransport(transport)
    ).extract(
        ExtractionDocument(
            paper_id="p-test",
            document_version_id="dv-test",
            parse_id="dp-test",
            title="Batched evidence",
            chunks=[
                {
                    "source_id": "ch-batched",
                    "section": "Methods",
                    "page_start": 1,
                    "page_end": 1,
                    "text": "First method. Second method. Third method.",
                }
            ],
            tables=[],
        )
    )

    assert len(requests) == 2
    assert len(extracted.claims) == 2
    assert [
        request["response_format"]["json_schema"]["schema"]["$defs"][
            "EvidenceSelection"
        ]["properties"]["evidence_id"]["enum"]
        for request in requests
    ] == [["evidence-1", "evidence-2"], ["evidence-3"]]
    assert [claim.evidence[0].quote_text for claim in extracted.claims] == [
        "First method.",
        "Third method.",
    ]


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


def test_verification_checkpoints_reuse_stable_batch_keys_after_target_filtering(
    database, settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="checkpoint target filtering")),
        filename="checkpoint-target-filtering.pdf",
        content_type="application/pdf",
        title="Checkpoint target filtering",
    )
    handler = I3VerifyHandler(database, settings, _BatchOnlyVerifier())
    first = [
        ("batch-a", [0], [{"target": "a"}], ["claim-a"]),
        ("batch-b", [1], [{"target": "b"}], ["claim-b"]),
    ]
    handler._prepare_batch_checkpoints(registration.run_id, first)

    handler._prepare_batch_checkpoints(registration.run_id, [first[1]])

    with database.connection() as connection:
        rows = connection.execute(
            """
            SELECT batch_key, ordinal FROM verification_batch_checkpoints
            WHERE run_id = ? ORDER BY ordinal
            """,
            (registration.run_id,),
        ).fetchall()
    assert [tuple(row) for row in rows] == [("batch-a", 0), ("batch-b", 1)]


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


def test_i3_fails_context_only_claim_without_violating_verified_claim_trigger(
    database, settings
) -> None:
    registration = UploadService(database, settings).register_pdf(
        BytesIO(make_pdf(marker="context only evidence")),
        filename="context-only.pdf",
        content_type="application/pdf",
        title="Context-only evidence paper",
    )
    setup_worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="context-only-setup",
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

    with database.connection() as connection, connection:
        claim_id = connection.execute(
            """
            SELECT c.claim_id FROM claims c JOIN extractions e USING (extraction_id)
            WHERE e.run_id = ? ORDER BY c.claim_id LIMIT 1
            """,
            (registration.run_id,),
        ).fetchone()[0]
        connection.execute(
            "UPDATE claim_evidence SET evidence_role = 'context' WHERE claim_id = ?",
            (claim_id,),
        )

    verifier = _BatchOnlyVerifier()
    verification_worker = PipelineWorker(
        WorkerRepository(database, settings),
        owner="context-only-verifier",
        handlers={"I3_verify": I3VerifyHandler(database, settings, verifier)},
    )
    verification_worker.run_once()

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, current_step, error_code FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        claim_status = connection.execute(
            "SELECT verification_status FROM claims WHERE claim_id = ?", (claim_id,)
        ).fetchone()[0]
        reason = connection.execute(
            """
            SELECT reason FROM verification_results
            WHERE target_type = 'claim' AND target_id = ? ORDER BY attempt DESC LIMIT 1
            """,
            (claim_id,),
        ).fetchone()[0]

    assert tuple(run) == ("failed", "I3_verify", "verification_blocked")
    assert claim_status == "failed"
    assert "no evidence with a supporting or qualifying role" in reason
    assert len(verifier.requests) == 2


class _FailSecondVerificationBatch:
    def __init__(self) -> None:
        self.batch_sizes: list[int] = []

    def verify(self, **_kwargs):
        raise AssertionError("I3 should use the provider's batch interface")

    def verify_batch(
        self, requests: list[dict[str, object]]
    ) -> list[VerificationDecision]:
        self.batch_sizes.append(len(requests))
        if len(self.batch_sizes) == 2:
            raise VerificationUnavailable("simulated verifier interruption")
        return [
            VerificationDecision(
                faithfulness="clean",
                context="clean",
                hedge="clean",
                reason="Directly supported.",
            )
            for _request in requests
        ]


def test_i3_resumes_from_completed_verification_batch_checkpoint(
    database, settings
) -> None:
    configured = settings.model_copy(update={"verification_batch_size": 2})
    registration = UploadService(database, configured).register_pdf(
        BytesIO(make_pdf(marker="verification checkpoint")),
        filename="verification-checkpoint.pdf",
        content_type="application/pdf",
        title="Verification checkpoint paper",
    )
    setup_worker = PipelineWorker(
        WorkerRepository(database, configured),
        owner="verification-checkpoint-setup",
        handlers={
            "I1_parse": I1ParseHandler(
                database,
                configured,
                client=GrobidClient(configured, transport=grobid_transport()),
            ),
            "I2_extract": I2ExtractHandler(database, configured, FixtureExtractor()),
        },
    )
    setup_worker.run_once()
    setup_worker.run_once()

    interrupted = _FailSecondVerificationBatch()
    first_worker = PipelineWorker(
        WorkerRepository(database, configured),
        owner="verification-checkpoint-first",
        handlers={"I3_verify": I3VerifyHandler(database, configured, interrupted)},
    )
    first_worker.run_once()
    assert interrupted.batch_sizes == [2, 1]

    resumed = _BatchOnlyVerifier()
    second_worker = PipelineWorker(
        WorkerRepository(database, configured),
        owner="verification-checkpoint-second",
        handlers={"I3_verify": I3VerifyHandler(database, configured, resumed)},
    )
    second_worker.run_once()

    with database.connection() as connection:
        run = connection.execute(
            "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
            (registration.run_id,),
        ).fetchone()
        checkpoints = connection.execute(
            """
            SELECT ordinal, status, attempt_count FROM verification_batch_checkpoints
            WHERE run_id = ? ORDER BY ordinal
            """,
            (registration.run_id,),
        ).fetchall()
    assert tuple(run) == ("queued", "I6_activate")
    assert len(resumed.requests) == 1
    assert [tuple(row) for row in checkpoints] == [
        (0, "completed", 1),
        (1, "completed", 2),
    ]
