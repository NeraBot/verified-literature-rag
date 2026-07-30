from __future__ import annotations

import hashlib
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
    EvidenceSource,
    load_evidence_sources,
    normalize_evidence_text,
)
from verified_rag.ids import new_id
from verified_rag.model_profiles import (
    adaptive_setting,
    role_max_output_tokens,
)
from verified_rag.numeric_validation import verify_numeric_value
from verified_rag.policy import (
    sha256_json,
    stage_cache_key,
    stage_policy_fingerprint,
)
from verified_rag.providers import (
    ProviderPolicyError,
    model_endpoint,
    normalize_ollama_optional_strings,
    structured_chat_completion,
)
from verified_rag.worker import (
    PermanentStepFailure,
    RetryableStepFailure,
    RunClaim,
    StepOutcome,
)

VERIFICATION_RUBRIC = (
    "Use these labels literally. faithfulness=clean when the statement is directly stated "
    "or fully entailed by the evidence; qualified when it is supported but needs a material "
    "non-fatal qualification; contradicted only when the source conflicts with it; and "
    "insufficient_evidence only when the source does not establish it. context=clean when "
    "the statement preserves the source's subject, population, conditions, comparison, and "
    "scope; qualified when a missing context detail changes interpretation without making the "
    "statement false; contradicted only when context materially reverses or changes the claim; "
    "and insufficient_evidence only when the supplied context cannot decide. hedge=clean when "
    "material hedging is preserved in either the statement text or the hedges field, qualified "
    "for a minor hedge issue, missing when a material "
    "hedge was omitted, and not_applicable when neither statement nor source is hedged. An exact "
    "or meaning-preserving quotation should normally be clean/clean, even when it describes the "
    "paper's aim or method. Parsed academic text may split one sentence across adjacent chunks "
    "or place a table caption immediately after its table values; treat labeled adjacent chunks "
    "as continuous source order when they complete the selected evidence. The reason must agree "
    "with the labels: never choose contradicted or "
    "insufficient_evidence while saying the target is directly stated, quoted, or fully supported."
)
VERIFICATION_CHECKPOINT_POLICY = "checkpoint-fingerprint-v1"
VERIFICATION_EVIDENCE_POLICY = "deterministic-evidence-v2"


_VERIFICATION_CONTEXT_MAX_CHARS = 12_000
_VERIFICATION_NEIGHBOR_MAX_CHARS = 2_000


def _verification_context(
    selected: EvidenceSource,
    sources: dict[str, EvidenceSource],
) -> str:
    """Return bounded immutable context without changing the selected evidence source."""
    if selected.source_kind != "text":
        return selected.text[:_VERIFICATION_CONTEXT_MAX_CHARS]

    text_sources = sorted(
        (source for source in sources.values() if source.source_kind == "text"),
        key=lambda source: (source.source_ordinal, source.source_id),
    )
    try:
        selected_index = next(
            index
            for index, source in enumerate(text_sources)
            if source.source_id == selected.source_id
        )
    except StopIteration:
        return selected.text[:_VERIFICATION_CONTEXT_MAX_CHARS]

    sections: list[str] = []
    if selected_index > 0:
        preceding = text_sources[selected_index - 1].text
        sections.append(
            "[PRECEDING IMMUTABLE CHUNK]\n"
            + preceding[-_VERIFICATION_NEIGHBOR_MAX_CHARS:]
        )
    sections.append("[SELECTED IMMUTABLE SOURCE]\n" + selected.text)
    if selected_index + 1 < len(text_sources):
        following = text_sources[selected_index + 1].text
        sections.append(
            "[FOLLOWING IMMUTABLE CHUNK]\n"
            + following[:_VERIFICATION_NEIGHBOR_MAX_CHARS]
        )
    context = "\n\n".join(sections)
    if len(context) <= _VERIFICATION_CONTEXT_MAX_CHARS:
        return context

    # The selected source has priority. Neighbors are context only and may be trimmed.
    selected_section = "[SELECTED IMMUTABLE SOURCE]\n" + selected.text
    if len(selected_section) >= _VERIFICATION_CONTEXT_MAX_CHARS:
        return selected_section[:_VERIFICATION_CONTEXT_MAX_CHARS]
    remaining = _VERIFICATION_CONTEXT_MAX_CHARS - len(selected_section) - 4
    before_budget = remaining // 2
    after_budget = remaining - before_budget
    bounded: list[str] = []
    if selected_index > 0 and before_budget > 0:
        preceding = text_sources[selected_index - 1].text
        bounded.append("[PRECEDING CHUNK TAIL]\n" + preceding[-before_budget:])
    bounded.append(selected_section)
    if selected_index + 1 < len(text_sources) and after_budget > 0:
        following = text_sources[selected_index + 1].text
        bounded.append("[FOLLOWING CHUNK HEAD]\n" + following[:after_budget])
    return "\n\n".join(bounded)[:_VERIFICATION_CONTEXT_MAX_CHARS]


class VerificationDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    faithfulness: Literal[
        "clean", "qualified", "contradicted", "insufficient_evidence"
    ] = Field(
        description=(
            "Whether the statement itself is supported: clean=directly stated or fully "
            "entailed; qualified=supported with a material non-fatal qualification; "
            "contradicted=the source conflicts; insufficient_evidence=the source does not "
            "establish it."
        )
    )
    context: Literal["clean", "qualified", "contradicted", "insufficient_evidence"] = (
        Field(
            description=(
                "Whether subject, population, conditions, comparison, and scope are preserved: "
                "clean=preserved; qualified=a material non-fatal detail is missing; "
                "contradicted=context reverses or materially changes the claim; "
                "insufficient_evidence=the supplied context cannot decide."
            )
        )
    )
    hedge: Literal["clean", "qualified", "missing", "not_applicable"] = Field(
        description=(
            "Whether uncertainty language is preserved: clean=material hedges preserved in "
            "the statement text or hedges field; "
            "qualified=minor hedge issue; missing=material hedge omitted; "
            "not_applicable=no hedge is present or needed."
        )
    )
    reason: str = Field(
        min_length=1,
        max_length=240,
        description=(
            "One concise sentence consistent with the labels. Use exactly 'Directly supported.' "
            "when faithfulness and context are clean and no material hedge is missing."
        ),
    )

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


class VerificationRetryError(ValueError):
    pass


def requeue_failed_verification(database: Database, run_id: str) -> dict[str, object]:
    """Retry I3 against the same claims and spans while retaining prior decisions."""

    now = utc_now()
    with database.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            run = connection.execute(
                "SELECT status, current_step FROM pipeline_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if run is None:
                raise VerificationRetryError("Run not found")
            if run["status"] != "failed" or run["current_step"] != "I3_verify":
                raise VerificationRetryError(
                    "Only a run blocked at verification can retry verification."
                )
            failed_count = connection.execute(
                """
                SELECT
                  (SELECT count(*) FROM claims c JOIN extractions e
                    ON e.extraction_id = c.extraction_id
                    WHERE e.run_id = ? AND c.verification_status = 'failed')
                  +
                  (SELECT count(*) FROM study_attributes a JOIN extractions e
                    ON e.extraction_id = a.extraction_id
                    WHERE e.run_id = ? AND a.verification_status = 'failed')
                """,
                (run_id, run_id),
            ).fetchone()[0]
            if failed_count == 0:
                raise VerificationRetryError(
                    "No failed verification fields are available to retry."
                )
            connection.execute(
                """
                UPDATE pipeline_runs SET status = 'queued', retry_count = 0,
                  error_code = NULL, error_message = NULL, finished_at = NULL,
                  lease_owner = NULL, lease_expires_at = NULL, updated_at = ?
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            connection.execute(
                """
                DELETE FROM stage_result_cache
                WHERE stage_name = 'I3_verify'
                  AND source_digest IN (
                    SELECT request_digest
                    FROM verification_batch_checkpoints
                    WHERE run_id = ? AND request_digest IS NOT NULL
                  )
                """,
                (run_id,),
            )
            connection.execute(
                "DELETE FROM verification_batch_checkpoints WHERE run_id = ?",
                (run_id,),
            )
            connection.execute(
                """
                INSERT INTO pipeline_run_events (
                  event_id, run_id, event_type, from_status, to_status,
                  details_json, created_at
                ) VALUES (?, ?, 'requeued', 'failed', 'queued', ?, ?)
                """,
                (
                    new_id("event"),
                    run_id,
                    canonical_json(
                        {
                            "step": "I3_verify",
                            "failed_fields": failed_count,
                            "reused_extraction": True,
                        }
                    ),
                    now,
                ),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return {
        "run_id": run_id,
        "status": "queued",
        "current_step": "I3_verify",
        "failed_fields": failed_count,
        "reused_extraction": True,
    }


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
            "and whether material hedges were captured. Do not infer support. "
            f"{VERIFICATION_RUBRIC} Give one direct, "
            "complete reason sentence under 240 characters. State only the decisive mismatch or "
            "qualification; do not restate the full claim or evidence. When the target is clean, "
            "use exactly: Directly supported.\n"
            + canonical_json(
                {"statement": statement, "hedges": hedges, "evidence": evidence}
            )
        )
        try:
            completion = structured_chat_completion(
                settings=self.settings,
                endpoint=endpoint,
                messages=[
                    {"role": "system", "content": DOCUMENT_BOUNDARY},
                    {"role": "user", "content": prompt},
                ],
                response_schema=VerificationDecision.model_json_schema(),
                schema_name="source_context_verification",
                max_output_tokens=role_max_output_tokens(
                    self.settings, "verification"
                ),
                transport=self.transport,
            )
            body = completion.envelope
            content = body["choices"][0]["message"]["content"]
            if content is None or (
                isinstance(content, str) and not content.strip()
            ):
                raise VerificationRejected(
                    "Verification model returned no final payload "
                    f"(finish_reason={body['choices'][0].get('finish_reason')}, "
                    f"usage={body.get('usage')})."
                )
            payload = json.loads(content) if isinstance(content, str) else content
            if completion.protocol == "ollama_native_chat":
                payload = normalize_ollama_optional_strings(payload)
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
        batch_size = adaptive_setting(self.settings, "verification_batch_size")
        for start in range(0, len(requests), batch_size):
            decisions.extend(
                self._verify_batch(
                    requests[start : start + batch_size]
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
            "and hedges. Do not infer support. "
            f"{VERIFICATION_RUBRIC} Return exactly one concise decision per target_key; "
            "each reason must be one direct sentence under 240 characters. For every clean target, "
            "use exactly: Directly supported.\n"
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
            completion = structured_chat_completion(
                settings=self.settings,
                endpoint=endpoint,
                messages=[
                    {"role": "system", "content": DOCUMENT_BOUNDARY},
                    {"role": "user", "content": prompt},
                ],
                response_schema=schema,
                schema_name="source_context_verification_batch",
                max_output_tokens=role_max_output_tokens(
                    self.settings, "verification"
                ),
                transport=self.transport,
            )
            envelope = completion.envelope
            content = envelope["choices"][0]["message"]["content"]
            if content is None or (
                isinstance(content, str) and not content.strip()
            ):
                raise VerificationRejected(
                    "Verification model returned no final batch payload "
                    f"(finish_reason={envelope['choices'][0].get('finish_reason')}, "
                    f"usage={envelope.get('usage')})."
                )
            payload = json.loads(content) if isinstance(content, str) else content
            if completion.protocol == "ollama_native_chat":
                payload = normalize_ollama_optional_strings(payload)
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
            policy_fingerprint = stage_policy_fingerprint(
                connection,
                self.settings,
                config_version=claim.config_version,
                stage_name="I3_verify",
                policy_versions={
                    "checkpoint": VERIFICATION_CHECKPOINT_POLICY,
                    "document_boundary_sha256": hashlib.sha256(
                        DOCUMENT_BOUNDARY.encode("utf-8")
                    ).hexdigest(),
                    "evidence": VERIFICATION_EVIDENCE_POLICY,
                    "numeric": "numeric-local-v2",
                    "rubric_sha256": hashlib.sha256(
                        VERIFICATION_RUBRIC.encode("utf-8")
                    ).hexdigest(),
                    "schema_sha256": sha256_json(
                        BatchVerificationPayload.model_json_schema()
                    ),
                },
            )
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
                        structured_value=(
                            json.loads(row["value_json"])
                            if row["value_json"] is not None
                            else None
                        ),
                        unit=row["unit"],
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
                        structured_value=json.loads(row["value_json"]),
                        unit=None,
                        spans=[span] if span is not None else [],
                        sources=sources,
                        attempt=attempt,
                    )
                )
                if deferred and len(deferred.requests) > previous_requests:
                    model_write_positions.append(len(writes) - 1)

            if deferred:
                batch_size = adaptive_setting(
                    self.settings, "verification_batch_size"
                )
                batch_specs = []
                for start in range(0, len(deferred.requests), batch_size):
                    positions = model_write_positions[start : start + batch_size]
                    requests = deferred.requests[start : start + batch_size]
                    target_ids = [writes[position].target_id for position in positions]
                    batch_key = hashlib.sha256(
                        canonical_json(target_ids).encode("utf-8")
                    ).hexdigest()
                    request_digest = sha256_json(requests)
                    batch_specs.append(
                        (
                            batch_key,
                            positions,
                            requests,
                            target_ids,
                            request_digest,
                        )
                    )
                self._prepare_batch_checkpoints(
                    claim.run_id,
                    batch_specs,
                    policy_fingerprint=policy_fingerprint,
                )
                for ordinal, (
                    batch_key,
                    positions,
                    requests,
                    _target_ids,
                    request_digest,
                ) in enumerate(batch_specs):
                    decisions = self._load_completed_batch(claim.run_id, batch_key)
                    if decisions is None:
                        if self._cancel_requested(claim.run_id):
                            raise VerificationRejected(
                                "Verification cancelled at a batch checkpoint."
                            )
                        self._mark_batch_running(claim.run_id, batch_key)
                        try:
                            cache_key = stage_cache_key(
                                stage_name="I3_verify",
                                source_digest=request_digest,
                                policy_fingerprint=policy_fingerprint,
                            )
                            decisions = self._load_cached_decisions(
                                cache_key=cache_key,
                                request_digest=request_digest,
                                policy_fingerprint=policy_fingerprint,
                                expected_count=len(positions),
                            )
                            if decisions is None:
                                decisions = batch_method(requests)
                            if len(decisions) != len(positions):
                                raise VerificationRejected(
                                    "Verification provider returned an incomplete decision batch."
                                )
                            self._complete_batch(claim.run_id, batch_key, decisions)
                            self._cache_decisions(
                                cache_key=cache_key,
                                request_digest=request_digest,
                                policy_fingerprint=policy_fingerprint,
                                decisions=decisions,
                            )
                        except Exception as exc:
                            self._fail_batch(claim.run_id, batch_key, exc)
                            raise
                    for position, decision in zip(positions, decisions, strict=True):
                        writes[position] = replace(
                            writes[position],
                            faithfulness_status=decision.faithfulness,
                            context_status=decision.context,
                            hedge_status=decision.hedge,
                            verdict=decision.final_status,
                            reason=decision.reason,
                        )
                    self._update_batch_progress(
                        claim.run_id, ordinal + 1, len(batch_specs)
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
                "policy_fingerprint": policy_fingerprint,
            },
            persist=persist,
        )

    def _prepare_batch_checkpoints(
        self,
        run_id: str,
        batch_specs: list[tuple],
        *,
        policy_fingerprint: str | None = None,
    ) -> None:
        now = utc_now()
        effective_policy = policy_fingerprint or ("0" * 64)
        with self.database.connection() as connection, connection:
            for ordinal, spec in enumerate(batch_specs):
                batch_key, _positions, requests, target_ids = spec[:4]
                request_digest = (
                    str(spec[4]) if len(spec) > 4 else sha256_json(requests)
                )
                existing = connection.execute(
                    """
                    SELECT batch_key, target_ids_json, request_digest,
                           policy_fingerprint
                    FROM verification_batch_checkpoints
                    WHERE run_id = ? AND batch_key = ?
                    """,
                    (run_id, batch_key),
                ).fetchone()
                encoded_targets = canonical_json(target_ids)
                if existing is not None:
                    if existing["target_ids_json"] != encoded_targets:
                        raise VerificationRejected(
                            "Verification targets changed after checkpoint creation."
                        )
                    if (
                        existing["request_digest"] != request_digest
                        or existing["policy_fingerprint"] != effective_policy
                    ):
                        raise VerificationRejected(
                            "The verification request, model, prompt, schema, or policy "
                            "changed after checkpoint creation."
                        )
                    continue
                ordinal_owner = connection.execute(
                    """
                    SELECT batch_key FROM verification_batch_checkpoints
                    WHERE run_id = ? AND ordinal = ?
                    """,
                    (run_id, ordinal),
                ).fetchone()
                if ordinal_owner is not None:
                    raise VerificationRejected(
                        "Verification batch layout changed after checkpoint creation."
                    )
                connection.execute(
                    """
                    INSERT INTO verification_batch_checkpoints (
                      run_id, batch_key, ordinal, target_ids_json, status,
                      attempt_count, created_at, updated_at, request_digest,
                      policy_fingerprint
                    ) VALUES (?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        batch_key,
                        ordinal,
                        encoded_targets,
                        now,
                        now,
                        request_digest,
                        effective_policy,
                    ),
                )

    def _load_cached_decisions(
        self,
        *,
        cache_key: str,
        request_digest: str,
        policy_fingerprint: str,
        expected_count: int,
    ) -> list[VerificationDecision] | None:
        with self.database.connection() as connection, connection:
            row = connection.execute(
                """
                SELECT payload_json FROM stage_result_cache
                WHERE cache_key = ? AND stage_name = 'I3_verify'
                  AND source_digest = ? AND policy_fingerprint = ?
                """,
                (cache_key, request_digest, policy_fingerprint),
            ).fetchone()
            if row is None:
                return None
            try:
                values = json.loads(row["payload_json"])
                decisions = [
                    VerificationDecision.model_validate(value)
                    for value in values
                ]
                if len(decisions) != expected_count:
                    raise ValueError("cached decision count changed")
            except (TypeError, ValueError):
                connection.execute(
                    "DELETE FROM stage_result_cache WHERE cache_key = ?",
                    (cache_key,),
                )
                return None
            connection.execute(
                """
                UPDATE stage_result_cache
                SET hit_count = hit_count + 1, last_used_at = ?
                WHERE cache_key = ?
                """,
                (utc_now(), cache_key),
            )
            return decisions

    def _cache_decisions(
        self,
        *,
        cache_key: str,
        request_digest: str,
        policy_fingerprint: str,
        decisions: list[VerificationDecision],
    ) -> None:
        now = utc_now()
        payload = canonical_json(
            [decision.model_dump(mode="json") for decision in decisions]
        )
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO stage_result_cache (
                  cache_key, stage_name, source_digest, policy_fingerprint,
                  payload_json, hit_count, created_at, last_used_at
                ) VALUES (?, 'I3_verify', ?, ?, ?, 0, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                  payload_json = excluded.payload_json,
                  last_used_at = excluded.last_used_at
                """,
                (
                    cache_key,
                    request_digest,
                    policy_fingerprint,
                    payload,
                    now,
                    now,
                ),
            )

    def _load_completed_batch(
        self, run_id: str, batch_key: str
    ) -> list[VerificationDecision] | None:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT status, decisions_json FROM verification_batch_checkpoints
                WHERE run_id = ? AND batch_key = ?
                """,
                (run_id, batch_key),
            ).fetchone()
        if row is None or row["status"] != "completed":
            return None
        try:
            payload = json.loads(row["decisions_json"])
            return [VerificationDecision.model_validate(item) for item in payload]
        except (TypeError, ValueError) as exc:
            raise VerificationRejected(
                "A completed verification checkpoint is invalid."
            ) from exc

    def _mark_batch_running(self, run_id: str, batch_key: str) -> None:
        now = utc_now()
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE verification_batch_checkpoints
                SET status = 'running', attempt_count = attempt_count + 1,
                  error_code = NULL, error_message = NULL, updated_at = ?
                WHERE run_id = ? AND batch_key = ? AND status != 'completed'
                """,
                (now, run_id, batch_key),
            )

    def _complete_batch(
        self,
        run_id: str,
        batch_key: str,
        decisions: list[VerificationDecision],
    ) -> None:
        now = utc_now()
        payload = canonical_json([decision.model_dump() for decision in decisions])
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE verification_batch_checkpoints
                SET status = 'completed', decisions_json = ?, error_code = NULL,
                  error_message = NULL, updated_at = ?, completed_at = ?
                WHERE run_id = ? AND batch_key = ?
                """,
                (payload, now, now, run_id, batch_key),
            )

    def _fail_batch(self, run_id: str, batch_key: str, error: Exception) -> None:
        now = utc_now()
        error_code = getattr(error, "code", error.__class__.__name__)
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE verification_batch_checkpoints
                SET status = 'failed', error_code = ?, error_message = ?, updated_at = ?
                WHERE run_id = ? AND batch_key = ?
                """,
                (str(error_code), str(error), now, run_id, batch_key),
            )

    def _update_batch_progress(self, run_id: str, completed: int, total: int) -> None:
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                UPDATE pipeline_steps SET progress_current = ?, progress_total = ?
                WHERE rowid = (
                  SELECT rowid FROM pipeline_steps
                  WHERE run_id = ? AND step_name = 'I3_verify' AND status = 'running'
                  ORDER BY attempt DESC LIMIT 1
                )
                """,
                (completed, total, run_id),
            )

    def _cancel_requested(self, run_id: str) -> bool:
        with self.database.connection() as connection:
            row = connection.execute(
                "SELECT cancel_requested FROM pipeline_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return bool(row and row["cancel_requested"])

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
        structured_value: object,
        unit: str | None,
        spans: list[sqlite3.Row],
        sources: dict[str, EvidenceSource],
        attempt: int,
    ) -> VerificationWrite:
        evidence: list[dict[str, object]] = []

        def evidence_role(span: sqlite3.Row) -> str:
            # Study attributes reference a span directly, so they have no
            # claim_evidence row; that direct span is supporting by definition.
            return (
                str(span["evidence_role"])
                # sqlite3.Row membership checks values, not column names.
                if "evidence_role" in span.keys()  # noqa: SIM118
                else "supports"
            )

        supporting_spans = [
            span for span in spans if evidence_role(span) in {"supports", "qualifies"}
        ]
        existence_ok = bool(supporting_spans)
        verbatim_ok = bool(supporting_spans)
        anchoring_ok = bool(supporting_spans)
        for span in spans:
            source = sources.get(span["source_locator_id"])
            role = evidence_role(span)
            supporting = role in {"supports", "qualifies"}
            if source is None:
                if supporting:
                    existence_ok = False
                    anchoring_ok = False
                continue
            quote_exists = normalize_evidence_text(
                span["quote_text"]
            ) in normalize_evidence_text(source.text)
            if supporting:
                verbatim_ok = verbatim_ok and quote_exists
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
            if supporting:
                anchoring_ok = anchoring_ok and span_anchored
            evidence.append(
                {
                    "span_id": span["span_id"],
                    "quote": span["quote_text"],
                    "evidence_role": role,
                    "surrounding_source": _verification_context(source, sources),
                    "page_start": span["page_start"],
                    "page_end": span["page_end"],
                    "section": span["section"],
                    "source_kind": span["source_kind"],
                    "table_cell": json.loads(span["table_cell_json"])
                    if span["table_cell_json"]
                    else None,
                }
            )
        numeric_report = verify_numeric_value(
            structured_value,
            (
                str(span["quote_text"])
                for span in supporting_spans
            ),
            unit=unit,
        )
        numeric_ok = numeric_report.passed
        existence_ok = existence_ok and numeric_ok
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
                if not supporting_spans:
                    failures.append(
                        "claim has no evidence with a supporting or qualifying role"
                    )
                elif not verbatim_ok:
                    failures.append(
                        "verbatim supporting evidence does not exist in its parsed source"
                    )
                if not numeric_ok:
                    failures.append(
                        "one or more structured numeric values do not occur in the cited supporting evidence"
                    )
            if not anchoring_ok:
                failures.append("evidence lacks a valid original-page anchor")
            reason = "; ".join(failures)
        return VerificationWrite(
            target_type=target_type,
            target_id=target_id,
            extraction_id=extraction_id,
            span_id=(
                supporting_spans[0]["span_id"]
                if supporting_spans
                else (spans[0]["span_id"] if spans else None)
            ),
            attempt=attempt,
            existence_ok=existence_ok,
            anchoring_ok=anchoring_ok,
            faithfulness_status=faithfulness,
            context_status=context,
            hedge_status=hedge,
            verdict=verdict,
            reason=reason,
            details={
                "evidence_count": len(evidence),
                "numeric_validation": numeric_report.as_dict(),
            },
        )
