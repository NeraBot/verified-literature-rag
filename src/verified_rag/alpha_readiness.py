from __future__ import annotations

import json
import sqlite3
from typing import Any

import httpx

from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.model_profiles import (
    LocalModelManager,
    selected_profile,
    selected_profile_id,
)
from verified_rag.parser_review import ParserReviewService
from verified_rag.providers import ProviderPolicyError, model_endpoint

ALPHA_READINESS_POLICY_VERSION = "alpha-readiness-v4"
REQUIRED_SCHEMA_VERSION = 23


class AlphaReadinessService:
    """Report actionable alpha blockers without mutating application state."""

    def __init__(self, database: Database, settings: Settings):
        self.database = database
        self.settings = settings

    def initialize(self) -> dict[str, object]:
        self.database.initialize()
        return self.status(probe_providers=False)

    def status(self, *, probe_providers: bool = True) -> dict[str, object]:
        checks: list[dict[str, Any]] = []
        warnings: list[dict[str, str]] = []
        review_summary = self._empty_review_summary()
        if not self.database.path.exists():
            checks.append(
                self._check(
                    "database_initialized",
                    False,
                    "Run `verified-rag alpha-init` to create the database.",
                )
            )
            return self._report(
                checks,
                warnings,
                review_summary=review_summary,
            )

        try:
            with self.database.connection() as connection:
                schema_version = connection.execute(
                    "SELECT max(version) FROM schema_migrations"
                ).fetchone()[0]
                integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
                active_papers = connection.execute(
                    "SELECT count(*) FROM papers WHERE status = 'active'"
                ).fetchone()[0]
                active_runs = sorted(
                    row["active_run_id"]
                    for row in connection.execute(
                        """
                        SELECT active_run_id FROM papers
                        WHERE status = 'active' ORDER BY paper_id
                        """
                    )
                )
                active_index_row = connection.execute(
                    """
                    SELECT index_uri, embedding_model, manifest_json
                    FROM corpus_index_generations
                    WHERE status = 'active'
                    """
                ).fetchone()
                passing_evaluation = connection.execute(
                    """
                    SELECT count(*) FROM phase2_evaluation_runs
                    WHERE alpha_eligible = 1
                    """
                ).fetchone()[0]
                accepted_evidence = connection.execute(
                    """
                    SELECT count(*) FROM current_evidence_objects
                    WHERE verification_state = 'accepted'
                    """
                ).fetchone()[0]
                admitted_evidence = connection.execute(
                    """
                    SELECT count(*) FROM current_evidence_objects
                    WHERE verification_state = 'admitted'
                    """
                ).fetchone()[0]
                active_evidence_papers = connection.execute(
                    """
                    SELECT count(DISTINCT current.paper_id)
                    FROM current_evidence_objects current
                    JOIN papers paper ON paper.paper_id = current.paper_id
                    WHERE current.verification_state = 'accepted'
                      AND paper.status = 'active'
                      AND paper.active_run_id = current.run_id
                    """
                ).fetchone()[0]
                passing_alpha_certification = connection.execute(
                    """
                    SELECT count(*)
                    FROM evidence_first_alpha_certifications
                    WHERE passed = 1
                      AND policy_version = 'evidence-first-alpha-promotion-v2'
                    """
                ).fetchone()[0]
                unlinked_pending_reviews = connection.execute(
                    """
                    SELECT count(*)
                    FROM parser_review_items review
                    JOIN papers paper
                      ON paper.active_run_id = review.run_id
                    LEFT JOIN evidence_object_review_links link
                      ON link.review_item_id = review.review_item_id
                    WHERE review.status = 'pending'
                      AND paper.status = 'active'
                      AND link.review_item_id IS NULL
                    """
                ).fetchone()[0]
                failed_runs = connection.execute(
                    """
                    SELECT count(*) FROM pipeline_runs
                    WHERE status = 'failed'
                    """
                ).fetchone()[0]
            review_summary = ParserReviewService(self.database).summary(
                active_only=True
            )
        except sqlite3.Error as exc:
            checks.append(
                self._check("database_readable", False, f"Database error: {exc}")
            )
            return self._report(
                checks,
                warnings,
                review_summary=review_summary,
            )

        active_index = int(active_index_row is not None)
        index_fresh = False
        index_detail = "No active corpus index exists."
        if active_index_row is not None:
            manifest = json.loads(active_index_row["manifest_json"])
            indexed_runs = sorted(manifest.get("active_run_ids", []))
            index_path = (
                self.settings.data_dir.resolve() / active_index_row["index_uri"]
            )
            embedding_matches = (
                active_index_row["embedding_model"]
                == self.settings.embedding_model
            )
            index_fresh = (
                indexed_runs == active_runs
                and index_path.is_dir()
                and embedding_matches
            )
            index_detail = (
                "The active index matches current paper runs and embedding model."
                if index_fresh
                else (
                    "The active index is stale, missing on disk, or uses a "
                    "different embedding model; rebuild it."
                )
            )
        checks.extend(
            [
                self._check(
                    "database_integrity",
                    integrity == "ok",
                    f"SQLite quick_check returned {integrity!r}.",
                    value=integrity,
                ),
                self._check(
                    "schema_current",
                    schema_version >= REQUIRED_SCHEMA_VERSION,
                    "Apply current migrations with `verified-rag alpha-init`.",
                    value=schema_version,
                ),
                self._check(
                    "active_papers",
                    active_papers > 0,
                    "Upload and activate at least one paper.",
                    value=active_papers,
                ),
                self._check(
                    "active_corpus_index",
                    active_index == 1,
                    "Run `verified-rag phase2-rebuild-index` after activation.",
                    value=active_index,
                ),
                self._check(
                    "corpus_index_fresh",
                    active_index == 1 and index_fresh,
                    index_detail,
                    value={
                        "active_run_ids": active_runs,
                        "embedding_model": self.settings.embedding_model,
                    },
                ),
                self._check(
                    "phase2_evaluation",
                    passing_evaluation > 0,
                    "Run the frozen P2.5 suite and obtain an alpha-eligible report.",
                    value=passing_evaluation,
                ),
                self._check(
                    "accepted_evidence_objects",
                    (
                        active_papers > 0
                        and accepted_evidence > 0
                        and active_evidence_papers == active_papers
                    ),
                    (
                        "Every active paper has accepted source evidence."
                        if (
                            active_papers > 0
                            and accepted_evidence > 0
                            and active_evidence_papers == active_papers
                        )
                        else (
                            "Run evidence realignment or complete I2/I3 so every "
                            "active paper has accepted source objects."
                        )
                    ),
                    value={
                        "accepted_object_count": accepted_evidence,
                        "active_paper_count": active_papers,
                        "active_papers_with_evidence": active_evidence_papers,
                    },
                ),
                self._check(
                    "evidence_states_terminal",
                    admitted_evidence == 0,
                    (
                        "No source object remains in the transient admitted state."
                        if admitted_evidence == 0
                        else (
                            "Complete deterministic I3 before alpha use; admitted "
                            "objects are not terminal."
                        )
                    ),
                    value=admitted_evidence,
                ),
                self._check(
                    "parser_reviews_linked_fail_closed",
                    unlinked_pending_reviews == 0,
                    (
                        "Every pending parser review on the active corpus is "
                        "linked to evidence and excluded until resolved."
                        if unlinked_pending_reviews == 0
                        else (
                            "Pending parser reviews are not linked to evidence; "
                            "rerun parser-grounded evidence realignment before "
                            "alpha use."
                        )
                    ),
                    value=unlinked_pending_reviews,
                ),
                self._check(
                    "evidence_first_alpha_certification",
                    passing_alpha_certification > 0,
                    (
                        "A complete evidence-first alpha report is persisted."
                        if passing_alpha_certification > 0
                        else (
                            "Run and certify the v2 evidence-first profile, "
                            "ten-trial stress, multi-paper, recovery, and "
                            "package gates."
                        )
                    ),
                    value=passing_alpha_certification,
                ),
            ]
        )
        profile = selected_profile(self.settings)
        profile_id = selected_profile_id(self.settings)
        checks.append(
            self._check(
                "local_only_inference",
                self.settings.local_inference_only,
                (
                    "Generation and embedding providers are restricted to local loopback."
                    if self.settings.local_inference_only
                    else "Enable VRAG_LOCAL_INFERENCE_ONLY before local alpha use."
                ),
                value=self.settings.local_inference_only,
            )
        )
        checks.append(
            self._check(
                "local_model_profile",
                profile is not None,
                (
                    f"Selected local profile: {profile_id}."
                    if profile is not None
                    else (
                        "Select a P2.6 local model profile; custom role settings "
                        "are not access-equity certified."
                    )
                ),
                value=profile_id,
            )
        )
        if profile is not None:
            inventory = LocalModelManager(self.settings).inventory(
                probe=probe_providers
            )
            matching = next(
                item
                for item in inventory["profiles"]
                if item["profile_id"] == profile.profile_id
            )
            certification = None
            if matching["installed_digest"]:
                with self.database.connection() as connection:
                    certification = connection.execute(
                        """
                        SELECT certification.certification_id,
                               observation.artifact_digest,
                               certification.passed,
                               certification.created_at
                        FROM evidence_first_alpha_profile_observations observation
                        JOIN evidence_first_alpha_certifications certification
                          ON certification.certification_id =
                             observation.certification_id
                        WHERE observation.profile_id = ?
                          AND observation.model = ?
                          AND observation.artifact_digest = ?
                          AND certification.passed = 1
                          AND certification.policy_version =
                              'evidence-first-alpha-promotion-v2'
                        ORDER BY certification.created_at DESC LIMIT 1
                        """,
                        (
                            profile.profile_id,
                            profile.model,
                            matching["installed_digest"],
                        ),
                    ).fetchone()
            checks.extend(
                [
                    self._check(
                        "profile_hardware_compatible",
                        bool(matching["compatible"]),
                        (
                            "Measured system memory satisfies the profile floor."
                            if matching["compatible"]
                            else "Select a smaller profile for this machine."
                        ),
                        value=inventory["hardware"],
                    ),
                    self._check(
                        "profile_model_installed",
                        (
                            bool(matching["installed"])
                            if probe_providers
                            else True
                        ),
                        (
                            f"{profile.model} is installed locally."
                            if matching["installed"]
                            else f"Install {profile.profile_id} before alpha use."
                        ),
                        value={
                            "model": profile.model,
                            "installed": matching["installed"],
                            "provider_reachable": inventory[
                                "provider_reachable"
                            ],
                        },
                    ),
                    self._check(
                        "maximum_reasoning",
                        profile.reasoning_effort == "high",
                        "Every P2.6 profile must retain maximum reasoning.",
                        value=profile.reasoning_effort,
                    ),
                    self._check(
                        "profile_certified",
                        certification is not None,
                        (
                            "The exact model artifact passed the evidence-first "
                            "alpha profile matrix."
                            if certification is not None
                            else (
                                "This profile remains a candidate until its exact "
                                "artifact and the ten-trial stress matrix pass "
                                "the v2 evidence-first alpha policy."
                            )
                        ),
                        value={
                            "registry_status": profile.status,
                            "installed_digest": matching[
                                "installed_digest"
                            ],
                            "certification_id": (
                                certification["certification_id"]
                                if certification is not None
                                else None
                            ),
                        },
                    ),
                ]
            )
        if failed_runs:
            warnings.append(
                {
                    "code": "failed_pipeline_history",
                    "message": (
                        f"{failed_runs} failed pipeline run(s) remain in history; "
                        "review them before inviting alpha users."
                    ),
                }
            )
        checks.append(
            self._check(
                "normal_ingestion_model_free",
                True,
                (
                    "Parser-grounded I2/I3 do not require extraction or "
                    "verification generation providers."
                ),
                value={"required_generation_roles": ["answer"]},
            )
        )
        for role in ("answer", "embedding"):
            try:
                endpoint = model_endpoint(self.settings, role)
                configured = endpoint.model != "unconfigured"
                reachable: bool | None = None
                detail = f"{role} model is not configured."
                if configured:
                    detail = (
                        f"{role} uses {endpoint.model} at {endpoint.base_url}."
                    )
                    if probe_providers:
                        reachable = self._probe(endpoint.base_url, endpoint.headers)
                        detail = (
                            detail
                            if reachable
                            else detail + " Provider did not answer /models."
                        )
                checks.append(
                    self._check(
                        f"provider_{role}",
                        configured and (reachable is not False),
                        detail,
                        value={
                            **endpoint.public_provenance(),
                            "reachable": reachable,
                        },
                    )
                )
            except ProviderPolicyError as exc:
                checks.append(self._check(f"provider_{role}", False, str(exc)))
        warnings.append(
            {
                "code": "parser_unseen_validation_pending",
                "message": (
                    "Alpha use may proceed with disclosure, but production promotion "
                    "remains blocked on checksum-disjoint human parser validation."
                ),
            }
        )
        return self._report(
            checks,
            warnings,
            review_summary=review_summary,
        )

    @staticmethod
    def _probe(base_url: str, headers: dict[str, str]) -> bool:
        try:
            response = httpx.get(
                base_url.rstrip("/") + "/models",
                headers=headers,
                timeout=2.0,
            )
            return response.status_code < 500
        except httpx.HTTPError:
            return False

    @staticmethod
    def _check(
        code: str,
        passed: bool,
        detail: str,
        *,
        value: object | None = None,
    ) -> dict[str, object]:
        return {
            "code": code,
            "status": "passed" if passed else "blocked",
            "detail": detail,
            "value": value,
        }

    @staticmethod
    def _report(
        checks: list[dict[str, Any]],
        warnings: list[dict[str, str]],
        *,
        review_summary: dict[str, object] | None = None,
    ) -> dict[str, object]:
        blockers = [item for item in checks if item["status"] == "blocked"]
        return {
            "format": "verified-rag-alpha-readiness-v4",
            "policy_version": ALPHA_READINESS_POLICY_VERSION,
            "status": "ready" if not blockers else "blocked",
            "checks": checks,
            "blockers": blockers,
            "warnings": warnings,
            "active_corpus_review_summary": (
                review_summary
                if review_summary is not None
                else AlphaReadinessService._empty_review_summary()
            ),
        }

    @staticmethod
    def _empty_review_summary() -> dict[str, object]:
        return {
            "run_id": None,
            "active_only": True,
            "total": 0,
            "pending": 0,
            "needs_review_evidence_objects": 0,
            "linked_pending_tasks": 0,
            "unmaterialized_pending_risks": 0,
            "counts": {},
        }
