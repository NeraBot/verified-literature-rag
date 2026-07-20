from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field

from verified_rag.config import Settings, canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.extraction import (
    DOCUMENT_BOUNDARY,
    load_evidence_sources,
    normalize_evidence_text,
)
from verified_rag.ids import new_id
from verified_rag.providers import ProviderPolicyError, model_endpoint
from verified_rag.worker import (
    PermanentStepFailure,
    RetryableStepFailure,
    RunClaim,
    StepOutcome,
)


class VerificationDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    faithfulness: Literal["clean", "qualified", "contradicted", "insufficient_evidence"]
    context: Literal["clean", "qualified", "contradicted", "insufficient_evidence"]
    hedge: Literal["clean", "qualified", "missing", "not_applicable"]
    reason: str = Field(default="", max_length=800)

    @property
    def final_status(self) -> Literal["verified", "qualified", "failed"]:
        if "contradicted" in {self.faithfulness, self.context}:
            return "failed"
        if "insufficient_evidence" in {self.faithfulness, self.context}:
            return "failed"
        if self.hedge == "missing":
            return "failed"
        if "qualified" in {self.faithfulness, self.context, self.hedge}:
            return "qualified"
        return "verified"


class VerificationProvider(Protocol):
    def verify(
        self,
        *,
        target_type: Literal["claim", "study_attribute"],
        statement: str,
        hedges: str,
        evidence: list[dict[str, object]],
    ) -> VerificationDecision: ...


class BatchVerificationDecision(VerificationDecision):
    target_key: str


class BatchVerificationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decisions: list[BatchVerificationDecision]


class VerificationUnavailable(RetryableStepFailure):
    code = "verification_model_unavailable"


class VerificationRejected(PermanentStepFailure):
    code = "verification_output_rejected"


class VerificationBlocked(PermanentStepFailure):
    code = "verification_blocked"


class OpenAICompatibleVerificationProvider:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.settings = settings
        self.transport = transport

    def verify(
        self,
        *,
        target_type: Literal["claim", "study_attribute"],
        statement: str,
        hedges: str,
        evidence: list[dict[str, object]],
    ) -> VerificationDecision:
        try:
            endpoint = model_endpoint(self.settings, "verification")
        except ProviderPolicyError as exc:
            raise VerificationRejected(str(exc)) from exc
        if endpoint.model == "unconfigured":
            raise VerificationRejected(
                "VRAG_VERIFICATION_MODEL or VRAG_EXTRACTION_MODEL must configure a verifier."
            )
        prompt = (
            f"Verify this {target_type} against the verbatim evidence and surrounding source. "
            "Check subject, value, metric, unit, scope, nearby qualifications, table headers, "
            "and whether material hedges were captured. Do not infer support. Give one direct, "
            "complete reason sentence under 240 characters. State only the decisive mismatch or "
            "qualification; do not restate the full claim or evidence.\n"
            + canonical_json(
                {"statement": statement, "hedges": hedges, "evidence": evidence}
            )
        )
        url = endpoint.base_url + "/chat/completions"
        try:
            with httpx.Client(
                timeout=self.settings.llm_timeout_seconds,
                transport=self.transport,
                headers=endpoint.headers,
            ) as client:
                response = client.post(
                    url,
                    json={
                        "model": endpoint.model,
                        "temperature": 0,
                        "max_tokens": self.settings.verification_max_output_tokens,
                        "messages": [
                            {"role": "system", "content": DOCUMENT_BOUNDARY},
                            {"role": "user", "content": prompt},
                        ],
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "source_context_verification",
                                "strict": True,
                                "schema": VerificationDecision.model_json_schema(),
                            },
                        },
                    },
                )
                response.raise_for_status()
                body = response.json()
                content = body["choices"][0]["message"]["content"]
                payload = json.loads(content) if isinstance(content, str) else content
                return VerificationDecision.model_validate(payload)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise VerificationUnavailable(
                f"Verification model is unreachable: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code >= 500:
                raise VerificationUnavailable(
                    f"Verification model returned HTTP {exc.response.status_code}"
                ) from exc
            raise VerificationRejected(
                f"Verification request was rejected: HTTP {exc.response.status_code}"
            ) from exc
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise VerificationRejected(
                f"Verification response was invalid: {exc}"
            ) from exc

    def verify_batch(
        self, requests: list[dict[str, object]]
    ) -> list[VerificationDecision]:
        """Verify bounded groups while preserving one explicit decision per target."""

        decisions: list[VerificationDecision] = []
        for start in range(0, len(requests), self.settings.verification_batch_size):
            decisions.extend(
                self._verify_batch(
                    requests[start : start + self.settings.verification_batch_size]
                )
            )
        return decisions

    def _verify_batch(
        self, requests: list[dict[str, object]]
    ) -> list[VerificationDecision]:
        if not requests:
            return []
        try:
            endpoint = model_endpoint(self.settings, "verification")
        except ProviderPolicyError as exc:
            raise VerificationRejected(str(exc)) from exc
        if endpoint.model == "unconfigured":
            raise VerificationRejected(
                "VRAG_VERIFICATION_MODEL or VRAG_EXTRACTION_MODEL must configure a verifier."
            )
        aliases = [f"target-{index}" for index in range(1, len(requests) + 1)]
        schema = BatchVerificationPayload.model_json_schema()
        schema["$defs"]["BatchVerificationDecision"]["properties"]["target_key"][
            "enum"
        ] = aliases
        prompt = (
            "Verify every target independently against only its verbatim evidence and surrounding "
            "source. Check subject, value, metric, unit, scope, qualifications, table headers, "
            "and hedges. Do not infer support. Return exactly one concise decision per target_key; "
            "each reason must be one direct sentence under 240 characters.\n"
            + canonical_json(
                {
                    "targets": [
                        {"target_key": alias, **request}
                        for alias, request in zip(aliases, requests, strict=True)
                    ]
                }
            )
        )
        try:
            with httpx.Client(
                timeout=self.settings.llm_timeout_seconds,
                transport=self.transport,
                headers=endpoint.headers,
            ) as client:
                response = client.post(
                    endpoint.base_url + "/chat/completions",
                    json={
                        "model": endpoint.model,
                        "temperature": 0,
                        "max_tokens": self.settings.verification_max_output_tokens,
                        "messages": [
                            {"role": "system", "content": DOCUMENT_BOUNDARY},
                            {"role": "user", "content": prompt},
                        ],
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {
                                "name": "source_context_verification_batch",
                                "strict": True,
                                "schema": schema,
                            },
                        },
                    },
                )
                response.raise_for_status()
                envelope = response.json()
            content = envelope["choices"][0]["message"]["content"]
            payload = json.loads(content) if isinstance(content, str) else content
            batch = BatchVerificationPayload.model_validate(payload)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise VerificationUnavailable(
                f"Verification model is unreachable: {exc}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code >= 500:
                raise VerificationUnavailable(
                    f"Verification model returned HTTP {exc.response.status_code}"
                ) from exc
            raise VerificationRejected(
                f"Verification request was rejected: HTTP {exc.response.status_code}"
            ) from exc
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise VerificationRejected(
                f"Verification response was invalid: {exc}"
            ) from exc
        by_alias = {decision.target_key: decision for decision in batch.decisions}
        if len(batch.decisions) != len(aliases) or set(by_alias) != set(aliases):
            raise VerificationRejected(
                "Verification batch must return exactly one decision for every target."
            )
        return [
            VerificationDecision.model_validate(
                by_alias[alias].model_dump(exclude={"target_key"})
            )
            for alias in aliases
        ]


@dataclass(frozen=True)
class VerificationWrite:
    target_type: Literal["claim", "study_attribute"]
    target_id: str
    extraction_id: str
    span_id: str | None
    attempt: int
    existence_ok: bool
    anchoring_ok: bool
    faithfulness_status: str
    context_status: str
    hedge_status: str
    verdict: Literal["verified", "qualified", "failed"]
    reason: str
    details: dict[str, object]


class _DeferredVerificationProvider:
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []

    def verify(
        self,
        *,
        target_type: Literal["claim", "study_attribute"],
        statement: str,
        hedges: str,
        evidence: list[dict[str, object]],
    ) -> VerificationDecision:
        self.requests.append(
            {
                "target_type": target_type,
                "statement": statement,
                "hedges": hedges,
                "evidence": evidence,
            }
        )
        return VerificationDecision(
            faithfulness="clean", context="clean", hedge="clean", reason="deferred"
        )


class I3VerifyHandler:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        provider: VerificationProvider | None = None,
    ):
        self.database = database
        self.settings = settings
        self.provider = provider or OpenAICompatibleVerificationProvider(settings)

    def __call__(self, claim: RunClaim) -> StepOutcome:
        with self.database.connection() as connection:
            extraction = connection.execute(
                """
                SELECT extraction_id, parse_id FROM extractions
                WHERE run_id = ? AND paper_id = ? AND document_version_id = ?
                """,
                (claim.run_id, claim.paper_id, claim.document_version_id),
            ).fetchone()
            if extraction is None:
                raise VerificationRejected("I3 requires the run's staged extraction")
            sources = load_evidence_sources(connection, extraction["parse_id"])
            claim_rows = connection.execute(
                """
                SELECT * FROM claims
                WHERE extraction_id = ? AND verification_status IN ('proposed','failed')
                ORDER BY created_at, claim_id
                """,
                (extraction["extraction_id"],),
            ).fetchall()
            attribute_rows = connection.execute(
                """
                SELECT * FROM study_attributes
                WHERE extraction_id = ? AND verification_status IN ('proposed','failed')
                ORDER BY created_at, attribute_id
                """,
                (extraction["extraction_id"],),
            ).fetchall()
            writes: list[VerificationWrite] = []
            batch_method = getattr(self.provider, "verify_batch", None)
            deferred = (
                _DeferredVerificationProvider() if callable(batch_method) else None
            )
            verification_provider = deferred or self.provider
            model_write_positions: list[int] = []
            for row in claim_rows:
                spans = connection.execute(
                    """
                    SELECT s.*, ce.evidence_role FROM claim_evidence ce
                    JOIN evidence_spans s ON s.span_id = ce.span_id
                    WHERE ce.claim_id = ? ORDER BY s.span_id
                    """,
                    (row["claim_id"],),
                ).fetchall()
                attempt = self._next_attempt(connection, "claim", row["claim_id"])
                previous_requests = len(deferred.requests) if deferred else 0
                writes.append(
                    self._verify_target(
                        provider=verification_provider,
                        target_type="claim",
                        target_id=row["claim_id"],
                        extraction_id=extraction["extraction_id"],
                        statement=row["claim_text"],
                        hedges=row["hedges"],
                        spans=spans,
                        sources=sources,
                        attempt=attempt,
                    )
                )
                if deferred and len(deferred.requests) > previous_requests:
                    model_write_positions.append(len(writes) - 1)
            for row in attribute_rows:
                span = connection.execute(
                    "SELECT * FROM evidence_spans WHERE span_id = ?", (row["span_id"],)
                ).fetchone()
                attempt = self._next_attempt(
                    connection, "study_attribute", row["attribute_id"]
                )
                previous_requests = len(deferred.requests) if deferred else 0
                writes.append(
                    self._verify_target(
                        provider=verification_provider,
                        target_type="study_attribute",
                        target_id=row["attribute_id"],
                        extraction_id=extraction["extraction_id"],
                        statement=f"{row['name']}: {row['value_json']}",
                        hedges="",
                        spans=[span] if span is not None else [],
                        sources=sources,
                        attempt=attempt,
                    )
                )
                if deferred and len(deferred.requests) > previous_requests:
                    model_write_positions.append(len(writes) - 1)

            if deferred:
                decisions = batch_method(deferred.requests)
                if len(decisions) != len(model_write_positions):
                    raise VerificationRejected(
                        "Verification provider returned an incomplete decision batch."
                    )
                for position, decision in zip(
                    model_write_positions, decisions, strict=True
                ):
                    writes[position] = replace(
                        writes[position],
                        faithfulness_status=decision.faithfulness,
                        context_status=decision.context,
                        hedge_status=decision.hedge,
                        verdict=decision.final_status,
                        reason=decision.reason,
                    )

        created_at = utc_now()

        def persist(connection: sqlite3.Connection) -> None:
            for write in writes:
                connection.execute(
                    """
                    INSERT INTO verification_results (
                      verification_id, extraction_id, target_type, target_id, attempt,
                      span_id, existence_ok, anchoring_ok, faithfulness_status,
                      context_status, hedge_status, verdict, reason,
                      model_config_version, details_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("verification"),
                        write.extraction_id,
                        write.target_type,
                        write.target_id,
                        write.attempt,
                        write.span_id,
                        int(write.existence_ok),
                        int(write.anchoring_ok),
                        write.faithfulness_status,
                        write.context_status,
                        write.hedge_status,
                        write.verdict,
                        write.reason,
                        claim.config_version,
                        canonical_json(write.details),
                        created_at,
                    ),
                )
                table = "claims" if write.target_type == "claim" else "study_attributes"
                key = "claim_id" if write.target_type == "claim" else "attribute_id"
                if table == "claims":
                    connection.execute(
                        f"UPDATE {table} SET verification_status = ?, verified_at = ? WHERE {key} = ?",
                        (
                            write.verdict,
                            created_at
                            if write.verdict in {"verified", "qualified"}
                            else None,
                            write.target_id,
                        ),
                    )
                else:
                    connection.execute(
                        f"UPDATE {table} SET verification_status = ? WHERE {key} = ?",
                        (write.verdict, write.target_id),
                    )

        failed = [write for write in writes if write.verdict == "failed"]
        if failed:
            raise VerificationBlocked(
                f"{len(failed)} extracted field(s) failed source verification; "
                "retry with changed extraction settings or explicitly exclude them.",
                persist=persist,
            )
        return StepOutcome(
            next_step="I6_activate",
            target_status="queued",
            artifact_manifest={
                "extraction_id": extraction["extraction_id"],
                "verified_count": sum(write.verdict == "verified" for write in writes),
                "qualified_count": sum(
                    write.verdict == "qualified" for write in writes
                ),
                "failed_count": 0,
            },
            persist=persist,
        )

    @staticmethod
    def _next_attempt(
        connection: sqlite3.Connection, target_type: str, target_id: str
    ) -> int:
        return connection.execute(
            """
            SELECT COALESCE(max(attempt), 0) + 1 FROM verification_results
            WHERE target_type = ? AND target_id = ?
            """,
            (target_type, target_id),
        ).fetchone()[0]

    def _verify_target(
        self,
        *,
        provider: VerificationProvider,
        target_type: Literal["claim", "study_attribute"],
        target_id: str,
        extraction_id: str,
        statement: str,
        hedges: str,
        spans: list[sqlite3.Row],
        sources: dict[str, object],
        attempt: int,
    ) -> VerificationWrite:
        evidence: list[dict[str, object]] = []
        existence_ok = bool(spans)
        anchoring_ok = bool(spans)
        for span in spans:
            source = sources.get(span["source_locator_id"])
            if source is None:
                existence_ok = False
                anchoring_ok = False
                continue
            quote_exists = normalize_evidence_text(
                span["quote_text"]
            ) in normalize_evidence_text(source.text)
            existence_ok = existence_ok and quote_exists
            try:
                boxes = json.loads(span["bbox_json"])
            except (TypeError, json.JSONDecodeError):
                boxes = []
            span_anchored = bool(boxes) and all(
                int(box.get("page", 0)) >= span["page_start"]
                and int(box.get("page", 0)) <= span["page_end"]
                for box in boxes
            )
            anchoring_ok = anchoring_ok and span_anchored
            evidence.append(
                {
                    "span_id": span["span_id"],
                    "quote": span["quote_text"],
                    "surrounding_source": source.text,
                    "page_start": span["page_start"],
                    "page_end": span["page_end"],
                    "section": span["section"],
                    "source_kind": span["source_kind"],
                    "table_cell": json.loads(span["table_cell_json"])
                    if span["table_cell_json"]
                    else None,
                }
            )
        if existence_ok and anchoring_ok:
            decision = provider.verify(
                target_type=target_type,
                statement=statement,
                hedges=hedges,
                evidence=evidence,
            )
            verdict = decision.final_status
            faithfulness = decision.faithfulness
            context = decision.context
            hedge = decision.hedge
            reason = decision.reason
        else:
            verdict = "failed"
            faithfulness = "not_checked"
            context = "not_checked"
            hedge = "not_checked"
            failures = []
            if not existence_ok:
                failures.append("verbatim evidence does not exist in its parsed source")
            if not anchoring_ok:
                failures.append("evidence lacks a valid original-page anchor")
            reason = "; ".join(failures)
        return VerificationWrite(
            target_type=target_type,
            target_id=target_id,
            extraction_id=extraction_id,
            span_id=spans[0]["span_id"] if spans else None,
            attempt=attempt,
            existence_ok=existence_ok,
            anchoring_ok=anchoring_ok,
            faithfulness_status=faithfulness,
            context_status=context,
            hedge_status=hedge,
            verdict=verdict,
            reason=reason,
            details={"evidence_count": len(evidence)},
        )
