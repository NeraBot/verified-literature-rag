from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from verified_rag.ask import AnswerDraft, AskService
from verified_rag.config import canonical_json
from verified_rag.db import Database, utc_now
from verified_rag.ids import new_id

ANSWER_REVIEW_POLICY_VERSION = "answer-review-v1"
ReviewStatus = Literal["passed", "needs_review", "blocked"]


class AnswerReviewError(RuntimeError):
    code = "answer_review_rejected"
    http_status = 409

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class AnswerRevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer_review_run_id: str = Field(min_length=1)
    reason: str = Field(min_length=3, max_length=4000)
    accepted_by: str = Field(default="human", min_length=1, max_length=200)
    draft: AnswerDraft


def _manifest_hash(payload: dict[str, object]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _manifest_without_hash(manifest: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in manifest.items() if key != "manifest_sha256"}


def _manifest_is_valid(manifest: dict[str, object]) -> bool:
    claimed = manifest.get("manifest_sha256")
    return bool(claimed) and claimed == _manifest_hash(_manifest_without_hash(manifest))


def _with_hash(payload: dict[str, object]) -> dict[str, object]:
    return {**payload, "manifest_sha256": _manifest_hash(payload)}


def _issue(
    code: str,
    severity: Literal["needs_review", "blocked"],
    reason: str,
    *,
    answer_claim_key: str | None = None,
) -> dict[str, object]:
    return {
        "code": code,
        "severity": severity,
        "reason": reason,
        "answer_claim_key": answer_claim_key,
    }


class AnswerReviewService:
    """Independently review immutable answer artifacts and append revisions."""

    def __init__(self, database: Database):
        self.database = database

    def review(self, query_run_id: str) -> dict[str, object]:
        source = self._source(query_run_id)
        evaluation = self._evaluate(source, require_persisted_answer=True)
        review_run_id = new_id("answer_review")
        now = utc_now()
        manifest = _with_hash(
            {
                "format": "verified-rag-answer-review-v1",
                "policy_version": ANSWER_REVIEW_POLICY_VERSION,
                "answer_review_run_id": review_run_id,
                "query_run_id": query_run_id,
                "source_final_answer_manifest_sha256": source["final_hash"],
                "source_ledger_manifest_sha256": source["ledger_hash"],
                "status": evaluation["status"],
                "issues": evaluation["issues"],
                "statement_reviews": evaluation["statement_reviews"],
            }
        )
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO answer_review_runs (
                  answer_review_run_id, query_run_id, policy_version, status,
                  source_final_answer_manifest_sha256,
                  source_ledger_manifest_sha256, issue_count,
                  review_manifest_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    review_run_id,
                    query_run_id,
                    ANSWER_REVIEW_POLICY_VERSION,
                    evaluation["status"],
                    source["final_hash"],
                    source["ledger_hash"],
                    len(evaluation["issues"]),
                    canonical_json(manifest),
                    now,
                ),
            )
            for item in evaluation["statement_reviews"]:
                connection.execute(
                    """
                    INSERT INTO answer_statement_reviews (
                      answer_review_run_id, answer_claim_key, verdict,
                      issue_codes_json, statement_snapshot_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        review_run_id,
                        item["answer_claim_key"],
                        item["verdict"],
                        canonical_json(item["issue_codes"]),
                        canonical_json(item["statement"]),
                        now,
                    ),
                )
            connection.execute(
                "UPDATE query_runs SET reviewer_status = ? WHERE query_run_id = ?",
                (f"answer_review_{evaluation['status']}", query_run_id),
            )
        return manifest

    def create_accepted_revision(
        self,
        query_run_id: str,
        request: AnswerRevisionRequest,
    ) -> dict[str, object]:
        source = self._source(query_run_id)
        with self.database.connection() as connection:
            review = connection.execute(
                """
                SELECT * FROM answer_review_runs
                WHERE answer_review_run_id = ? AND query_run_id = ?
                """,
                (request.answer_review_run_id, query_run_id),
            ).fetchone()
            parent = connection.execute(
                """
                SELECT answer_revision_id FROM answer_revisions
                WHERE query_run_id = ? ORDER BY created_at DESC LIMIT 1
                """,
                (query_run_id,),
            ).fetchone()
        if review is None:
            raise AnswerReviewError(
                "The reviewer decision does not belong to this query."
            )
        if (
            review["source_final_answer_manifest_sha256"] != source["final_hash"]
            or review["source_ledger_manifest_sha256"] != source["ledger_hash"]
        ):
            raise AnswerReviewError(
                "The reviewer decision is stale relative to the immutable answer source."
            )
        ledger = list((source["ledger"] or {}).get("synthesis_claims") or [])
        relationships = list(
            (source["ledger"] or {}).get("relationship_candidates") or []
        )
        if not ledger:
            raise AnswerReviewError(
                "Accepted revisions currently require a persisted corpus evidence ledger."
            )
        answer_claims = AskService._validate_and_assemble(
            request.draft,
            ledger,
            relationships=relationships,
        )
        final_manifest = AskService._final_answer_manifest(
            draft=request.draft,
            answer_claims=answer_claims,
            ledger_manifest_sha256=source["ledger_hash"],
        )
        proposed_source = {
            **source,
            "final": final_manifest,
            "final_hash": str(final_manifest["manifest_sha256"]),
            "persisted_claims": [],
        }
        evaluation = self._evaluate(
            proposed_source,
            require_persisted_answer=False,
            require_adjudication_binding=False,
        )
        if evaluation["status"] != "passed":
            codes = ", ".join(
                sorted({str(item["code"]) for item in evaluation["issues"]})
            )
            raise AnswerReviewError(
                f"The proposed revision did not pass independent review: {codes}."
            )

        revision_id = new_id("answer_revision")
        now = utc_now()
        answer_text = (
            request.draft.abstention_reason
            if request.draft.abstained
            else " ".join(str(item["statement"]) for item in answer_claims)
        ) or ""
        answer_json = {
            "abstained": request.draft.abstained,
            "abstention_reason": request.draft.abstention_reason,
            "answer_claims": answer_claims,
        }
        revision_manifest = _with_hash(
            {
                "format": "verified-rag-answer-revision-v1",
                "policy_version": ANSWER_REVIEW_POLICY_VERSION,
                "answer_revision_id": revision_id,
                "query_run_id": query_run_id,
                "answer_review_run_id": request.answer_review_run_id,
                "parent_answer_revision_id": (
                    parent["answer_revision_id"] if parent else None
                ),
                "status": "accepted",
                "source_final_answer_manifest_sha256": source["final_hash"],
                "source_ledger_manifest_sha256": source["ledger_hash"],
                "revised_final_answer_manifest": final_manifest,
                "review_status": evaluation["status"],
                "reason": request.reason,
                "accepted_by": request.accepted_by,
            }
        )
        with self.database.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO answer_revisions (
                  answer_revision_id, query_run_id, answer_review_run_id,
                  parent_answer_revision_id, status,
                  source_final_answer_manifest_sha256,
                  source_ledger_manifest_sha256, answer_text, answer_json,
                  revision_manifest_json, reason, accepted_by, created_at
                ) VALUES (?, ?, ?, ?, 'accepted', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    revision_id,
                    query_run_id,
                    request.answer_review_run_id,
                    parent["answer_revision_id"] if parent else None,
                    source["final_hash"],
                    source["ledger_hash"],
                    answer_text,
                    canonical_json(answer_json),
                    canonical_json(revision_manifest),
                    request.reason,
                    request.accepted_by,
                    now,
                ),
            )
        return revision_manifest

    def history(self, query_run_id: str) -> dict[str, object]:
        with self.database.connection() as connection:
            exists = connection.execute(
                "SELECT 1 FROM query_runs WHERE query_run_id = ?",
                (query_run_id,),
            ).fetchone()
            if exists is None:
                raise KeyError(query_run_id)
            reviews = connection.execute(
                """
                SELECT answer_review_run_id, policy_version, status,
                       source_final_answer_manifest_sha256,
                       source_ledger_manifest_sha256, issue_count,
                       review_manifest_json, created_at
                FROM answer_review_runs WHERE query_run_id = ?
                ORDER BY created_at, answer_review_run_id
                """,
                (query_run_id,),
            ).fetchall()
            revisions = connection.execute(
                """
                SELECT answer_revision_id, answer_review_run_id,
                       parent_answer_revision_id, status, answer_text,
                       revision_manifest_json, reason, accepted_by, created_at
                FROM answer_revisions WHERE query_run_id = ?
                ORDER BY created_at, answer_revision_id
                """,
                (query_run_id,),
            ).fetchall()
        return {
            "reviews": [
                {
                    **{
                        key: value
                        for key, value in dict(row).items()
                        if key != "review_manifest_json"
                    },
                    "review_manifest": json.loads(row["review_manifest_json"]),
                }
                for row in reviews
            ],
            "revisions": [
                {
                    **{
                        key: value
                        for key, value in dict(row).items()
                        if key != "revision_manifest_json"
                    },
                    "revision_manifest": json.loads(row["revision_manifest_json"]),
                }
                for row in revisions
            ],
        }

    def _source(self, query_run_id: str) -> dict[str, object]:
        with self.database.connection() as connection:
            query = connection.execute(
                "SELECT * FROM query_runs WHERE query_run_id = ?",
                (query_run_id,),
            ).fetchone()
            if query is None:
                raise KeyError(query_run_id)
            persisted = connection.execute(
                """
                SELECT answer_claim_key, statement_text, claim_id, span_id
                FROM answer_claims WHERE query_run_id = ?
                ORDER BY answer_claim_key, claim_id, span_id
                """,
                (query_run_id,),
            ).fetchall()
        if query["status"] != "completed":
            raise AnswerReviewError("Only completed query runs can be reviewed.")
        retrieval = json.loads(query["retrieval_json"] or "{}")
        coverage = json.loads(query["coverage_json"] or "{}")
        final = dict(retrieval.get("final_answer_manifest") or {})
        ledger = dict(retrieval.get("evidence_ledger") or {})
        return {
            "query": dict(query),
            "coverage": coverage,
            "retrieval": retrieval,
            "final": final,
            "ledger": ledger,
            "final_hash": str(final.get("manifest_sha256") or "missing"),
            "ledger_hash": (str(ledger.get("manifest_sha256")) if ledger else None),
            "persisted_claims": [dict(row) for row in persisted],
        }

    def _evaluate(
        self,
        source: dict[str, object],
        *,
        require_persisted_answer: bool,
        require_adjudication_binding: bool = True,
    ) -> dict[str, object]:
        final = source["final"]
        ledger = source["ledger"]
        coverage = source["coverage"]
        retrieval = source["retrieval"]
        triple_synthesis = retrieval.get("triple_synthesis") or {}
        adjudication = retrieval.get("synthesis_adjudication") or {}
        issues: list[dict[str, object]] = []
        statements = list(final.get("statements") or [])
        if not final:
            issues.append(
                _issue(
                    "missing_final_answer_manifest",
                    "blocked",
                    "The answer has no immutable final-answer manifest.",
                )
            )
        elif not _manifest_is_valid(final):
            issues.append(
                _issue(
                    "final_answer_manifest_hash_mismatch",
                    "blocked",
                    "The final-answer manifest no longer matches its SHA-256 identity.",
                )
            )
        if ledger and not _manifest_is_valid(ledger):
            issues.append(
                _issue(
                    "evidence_ledger_hash_mismatch",
                    "blocked",
                    "The evidence ledger no longer matches its SHA-256 identity.",
                )
            )
        coverage_manifest = coverage.get("coverage_manifest") or {}
        if coverage_manifest and not _manifest_is_valid(coverage_manifest):
            issues.append(
                _issue(
                    "coverage_manifest_hash_mismatch",
                    "blocked",
                    "The coverage manifest no longer matches its SHA-256 identity.",
                )
            )
        if ledger and final.get("ledger_manifest_sha256") != ledger.get(
            "manifest_sha256"
        ):
            issues.append(
                _issue(
                    "ledger_identity_mismatch",
                    "blocked",
                    "The answer does not bind to the persisted evidence ledger.",
                )
            )
        if (
            require_adjudication_binding
            and source["query"].get("route") == "synthesis"
            and ledger
        ):
            if not triple_synthesis:
                issues.append(
                    _issue(
                        "missing_triple_synthesis_manifest",
                        "blocked",
                        "The corpus answer has no three-pass synthesis manifest.",
                    )
                )
            elif not _manifest_is_valid(triple_synthesis):
                issues.append(
                    _issue(
                        "triple_synthesis_manifest_hash_mismatch",
                        "blocked",
                        "The three-pass synthesis manifest no longer matches its "
                        "SHA-256 identity.",
                    )
                )
            if not adjudication:
                issues.append(
                    _issue(
                        "missing_synthesis_adjudication_manifest",
                        "blocked",
                        "The corpus answer has no ledger-grounded adjudication manifest.",
                    )
                )
            elif not _manifest_is_valid(adjudication):
                issues.append(
                    _issue(
                        "synthesis_adjudication_manifest_hash_mismatch",
                        "blocked",
                        "The synthesis adjudication manifest no longer matches its "
                        "SHA-256 identity.",
                    )
                )
            if triple_synthesis and adjudication:
                if adjudication.get(
                    "candidate_manifest_sha256"
                ) != triple_synthesis.get("manifest_sha256"):
                    issues.append(
                        _issue(
                            "adjudication_candidate_identity_mismatch",
                            "blocked",
                            "The adjudicator is not bound to the persisted candidate set.",
                        )
                    )
                if adjudication.get("ledger_manifest_sha256") != ledger.get(
                    "manifest_sha256"
                ):
                    issues.append(
                        _issue(
                            "adjudication_ledger_identity_mismatch",
                            "blocked",
                            "The adjudicator is not bound to the persisted evidence ledger.",
                        )
                    )
                if adjudication.get(
                    "final_answer_manifest_sha256"
                ) != final.get("manifest_sha256"):
                    issues.append(
                        _issue(
                            "adjudication_answer_identity_mismatch",
                            "blocked",
                            "The persisted final answer differs from the adjudicated answer.",
                        )
                    )
        if not final.get("abstained") and (
            coverage.get("synthesis_eligible") is False
            or (ledger and ledger.get("synthesis_eligible") is False)
        ):
            issues.append(
                _issue(
                    "answered_with_incomplete_coverage",
                    "blocked",
                    "A factual answer was emitted despite a blocking coverage state.",
                )
            )

        ledger_claims = {
            str(item["claim_id"]): item
            for item in (ledger.get("synthesis_claims") or [])
        }
        relationships = {
            str(item["relationship_id"]): item
            for item in (ledger.get("relationship_candidates") or [])
        }
        persisted_by_key: dict[str, list[dict[str, object]]] = {}
        for row in source["persisted_claims"]:
            persisted_by_key.setdefault(str(row["answer_claim_key"]), []).append(row)
        cited_paper_ids: set[str] = set()
        cited_claim_ids: set[str] = set()
        used_relationship_ids: set[str] = set()
        statement_reviews: list[dict[str, object]] = []
        seen_keys: set[str] = set()

        for statement in statements:
            key = str(statement.get("answer_claim_key") or "")
            statement_issues: list[dict[str, object]] = []
            if not key or key in seen_keys:
                statement_issues.append(
                    _issue(
                        "duplicate_or_missing_answer_claim_key",
                        "blocked",
                        "Each answer statement must have one unique stable identity.",
                        answer_claim_key=key or None,
                    )
                )
            seen_keys.add(key)
            citations = sorted(
                statement.get("citations") or [],
                key=lambda item: (str(item.get("claim_id")), str(item.get("span_id"))),
            )
            stable_payload = {
                "statement": str(statement.get("statement") or "").strip(),
                "statement_type": statement.get("statement_type"),
                "qualification": statement.get("qualification"),
                "relationship_id": statement.get("relationship_id"),
                "citations": citations,
            }
            expected_key = (
                "answer-"
                + hashlib.sha256(
                    canonical_json(stable_payload).encode("utf-8")
                ).hexdigest()[:20]
            )
            if key != expected_key:
                statement_issues.append(
                    _issue(
                        "answer_claim_identity_mismatch",
                        "blocked",
                        "The statement content no longer matches its stable identity.",
                        answer_claim_key=key,
                    )
                )
            if require_persisted_answer:
                rows = persisted_by_key.get(key, [])
                persisted_citations = sorted(
                    [
                        {"claim_id": row["claim_id"], "span_id": row["span_id"]}
                        for row in rows
                    ],
                    key=lambda item: (str(item["claim_id"]), str(item["span_id"])),
                )
                if persisted_citations != citations or any(
                    row["statement_text"] != stable_payload["statement"] for row in rows
                ):
                    statement_issues.append(
                        _issue(
                            "persisted_answer_mapping_mismatch",
                            "blocked",
                            "The answer statement and persisted claim/span mappings differ.",
                            answer_claim_key=key,
                        )
                    )

            source_text: list[str] = []
            statement_claim_ids: set[str] = set()
            statement_paper_ids: set[str] = set()
            cited_items: list[dict[str, object]] = []
            for citation in citations:
                claim_id = str(citation.get("claim_id") or "")
                span_id = str(citation.get("span_id") or "")
                statement_claim_ids.add(claim_id)
                cited_claim_ids.add(claim_id)
                ledger_item = ledger_claims.get(claim_id)
                if ledger and (
                    ledger_item is None
                    or span_id
                    not in {
                        str(span["span_id"])
                        for span in ledger_item.get("evidence") or []
                    }
                ):
                    statement_issues.append(
                        _issue(
                            "citation_outside_evidence_ledger",
                            "blocked",
                            "A citation is not a claim/span pair in the bound ledger.",
                            answer_claim_key=key,
                        )
                    )
                active = self._active_citation(claim_id, span_id)
                if active is None:
                    statement_issues.append(
                        _issue(
                            "citation_not_active",
                            "blocked",
                            "A citation no longer resolves through the active verified run.",
                            answer_claim_key=key,
                        )
                    )
                    continue
                cited_items.append(active)
                paper_id = str(active["paper_id"])
                statement_paper_ids.add(paper_id)
                cited_paper_ids.add(paper_id)
                source_text.extend(
                    [str(active["claim_text"]), str(active["quote_text"])]
                )

            lowered_statement = str(stable_payload["statement"]).casefold()
            lowered_source = " ".join(source_text).casefold()
            unsupported_numbers = set(
                re.findall(r"(?<![a-z0-9])[-+]?\d+(?:\.\d+)?%?", lowered_statement)
            ) - set(re.findall(r"(?<![a-z0-9])[-+]?\d+(?:\.\d+)?%?", lowered_source))
            if unsupported_numbers:
                statement_issues.append(
                    _issue(
                        "unsupported_numeric_value",
                        "blocked",
                        "The statement contains a number absent from its cited evidence.",
                        answer_claim_key=key,
                    )
                )
            causal_patterns = (
                r"\bcause\b",
                r"\bcaused\b",
                r"\bcausal\b",
                r"\bleads to\b",
                r"\bled to\b",
                r"\bresults in\b",
                r"\bresulted in\b",
                r"\bproves\b",
            )
            if any(
                re.search(pattern, lowered_statement)
                and not re.search(pattern, lowered_source)
                for pattern in causal_patterns
            ):
                statement_issues.append(
                    _issue(
                        "unsupported_causal_overstatement",
                        "blocked",
                        "The answer adds causal force absent from the cited evidence.",
                        answer_claim_key=key,
                    )
                )
            if len(statement_paper_ids) > 1 and any(
                marker in lowered_statement
                for marker in (
                    "pooled",
                    "combined average",
                    "average across",
                    "mean across",
                    "overall rate",
                )
            ):
                statement_issues.append(
                    _issue(
                        "unsupported_cross_paper_aggregation",
                        "blocked",
                        "The answer introduces an unapproved cross-paper calculation.",
                        answer_claim_key=key,
                    )
                )
            if (
                any(
                    item["verification_status"] == "qualified"
                    or json.loads(item["conditions_json"] or "null")
                    or str(item["hedges"] or "").strip()
                    for item in cited_items
                )
                and not str(statement.get("qualification") or "").strip()
            ):
                statement_issues.append(
                    _issue(
                        "qualification_dropped",
                        "blocked",
                        "A cited qualified claim lost its explicit qualification.",
                        answer_claim_key=key,
                    )
                )

            statement_type = statement.get("statement_type")
            relationship_id = statement.get("relationship_id")
            if statement_type == "paper_finding" and len(statement_paper_ids) > 1:
                statement_issues.append(
                    _issue(
                        "unsupported_cross_paper_comparison",
                        "blocked",
                        "A paper finding combines papers without a relationship candidate.",
                        answer_claim_key=key,
                    )
                )
            elif statement_type != "paper_finding":
                relationship = relationships.get(str(relationship_id))
                if relationship is None:
                    statement_issues.append(
                        _issue(
                            "unknown_relationship",
                            "blocked",
                            "A comparison cites no known deterministic relationship.",
                            answer_claim_key=key,
                        )
                    )
                else:
                    used_relationship_ids.add(str(relationship_id))
                    if statement_claim_ids != {
                        str(item) for item in relationship["claim_ids"]
                    }:
                        statement_issues.append(
                            _issue(
                                "incomplete_relationship_citations",
                                "blocked",
                                "The comparison omits a claim in its relationship candidate.",
                                answer_claim_key=key,
                            )
                        )
                    expected_type = {
                        "cross_paper_agreement": "exact_statement_agreement",
                        "cross_paper_difference": "unresolved_numeric_tension",
                    }.get(str(statement_type))
                    if relationship.get("relationship_type") != expected_type:
                        statement_issues.append(
                            _issue(
                                "unsupported_relationship_assertion",
                                "blocked",
                                "The statement type overstates its relationship candidate.",
                                answer_claim_key=key,
                            )
                        )

            issues.extend(statement_issues)
            verdict: ReviewStatus = (
                "blocked"
                if any(item["severity"] == "blocked" for item in statement_issues)
                else ("needs_review" if statement_issues else "passed")
            )
            statement_reviews.append(
                {
                    "answer_claim_key": key,
                    "verdict": "supported" if verdict == "passed" else verdict,
                    "issue_codes": sorted(
                        {str(item["code"]) for item in statement_issues}
                    ),
                    "statement": statement,
                }
            )

        if require_persisted_answer and set(persisted_by_key) != seen_keys:
            issues.append(
                _issue(
                    "persisted_answer_statement_set_mismatch",
                    "blocked",
                    "The persisted statement set differs from the final manifest.",
                )
            )
        selected_papers = {
            str(item)
            for item in (
                (ledger.get("selected_paper_ids") or [])
                or (source["retrieval"].get("selected_paper_ids") or [])
            )
        }
        missing_papers = sorted(selected_papers - cited_paper_ids)
        if (
            missing_papers
            and not final.get("abstained")
            and ledger.get("synthesis_eligible") is True
        ):
            issues.append(
                _issue(
                    "answer_level_coverage_gap",
                    "needs_review",
                    "The answer omits coverage-selected supported papers: "
                    + ", ".join(missing_papers),
                )
            )
        for relationship in relationships.values():
            if relationship.get("relationship_type") != "unresolved_numeric_tension":
                continue
            relationship_claims = {
                str(item) for item in relationship.get("claim_ids") or []
            }
            if (
                relationship_claims & cited_claim_ids
                and str(relationship["relationship_id"]) not in used_relationship_ids
            ):
                issues.append(
                    _issue(
                        "omitted_numeric_tension",
                        "needs_review",
                        "The answer cites one side of a known numeric tension without "
                        "surfacing the unresolved comparison.",
                    )
                )
        if (
            final.get("abstained")
            and ledger.get("synthesis_eligible") is True
            and ledger_claims
        ):
            issues.append(
                _issue(
                    "answerable_evidence_abstained",
                    "needs_review",
                    "The answer abstained despite a complete supported evidence ledger.",
                )
            )
        status: ReviewStatus
        if any(item["severity"] == "blocked" for item in issues):
            status = "blocked"
        elif issues:
            status = "needs_review"
        else:
            status = "passed"
        return {
            "status": status,
            "issues": issues,
            "statement_reviews": statement_reviews,
        }

    def _active_citation(self, claim_id: str, span_id: str) -> dict[str, object] | None:
        with self.database.connection() as connection:
            row = connection.execute(
                """
                SELECT c.claim_id, c.claim_text, c.verification_status,
                       c.conditions_json, c.hedges, c.paper_id,
                       es.span_id, es.quote_text
                FROM claims c
                JOIN claim_evidence ce ON ce.claim_id = c.claim_id
                JOIN evidence_spans es ON es.span_id = ce.span_id
                JOIN extractions e ON e.extraction_id = c.extraction_id
                JOIN papers p ON p.paper_id = c.paper_id
                WHERE c.claim_id = ? AND es.span_id = ?
                  AND c.verification_status IN ('verified','qualified')
                  AND e.is_current = 1
                  AND p.status = 'active'
                  AND p.active_run_id = e.run_id
                """,
                (claim_id, span_id),
            ).fetchone()
        return dict(row) if row else None
