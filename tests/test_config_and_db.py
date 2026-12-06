from __future__ import annotations

import json
import sqlite3

import pytest
from pydantic import SecretStr, ValidationError

from verified_rag.config import Settings
from verified_rag.db import Database
from verified_rag.ids import new_id
from verified_rag.policy import stage_policy_fingerprint
from verified_rag.providers import (
    ProviderPolicyError,
    model_endpoint,
    provider_provenance,
)


def test_initialize_is_idempotent_and_seeds_active_config(database: Database) -> None:
    database.initialize()
    with database.connection() as connection:
        migration = connection.execute(
            "SELECT version, name FROM schema_migrations"
        ).fetchall()
        state = connection.execute(
            """
            SELECT cs.active_config_version, cv.config_version
            FROM configuration_state cs
            JOIN config_versions cv ON cv.config_version = cs.active_config_version
            WHERE cs.singleton = 1
            """
        ).fetchone()
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    assert [(row["version"], row["name"]) for row in migration] == [
        (1, "0001_initial_schema.sql"),
        (2, "0002_worker_and_parsing.sql"),
        (3, "0003_extraction_verification_activation.sql"),
        (4, "0004_single_paper_ask.sql"),
        (5, "0005_cancellation_events.sql"),
        (6, "0006_corpus_retrieval_index.sql"),
        (7, "0007_extraction_unit_checkpoints.sql"),
        (8, "0008_verification_batch_checkpoints.sql"),
        (9, "0009_immutable_parser_components.sql"),
        (10, "0010_tei_fidelity.sql"),
        (11, "0011_full_m35_utilization.sql"),
        (12, "0012_resilient_review_acceleration.sql"),
        (13, "0013_answer_review_revisions.sql"),
        (14, "0014_phase2_evaluation_activation.sql"),
        (15, "0015_access_equity_profiles.sql"),
        (16, "0016_parser_review_object_kinds.sql"),
        (17, "0017_parser_review_actions.sql"),
        (18, "0018_extraction_request_telemetry.sql"),
        (19, "0019_parser_first_ingestion.sql"),
        (20, "0020_evidence_first_realignment.sql"),
        (21, "0021_evidence_first_alpha_promotion.sql"),
        (22, "0022_contextual_atomic_ledger.sql"),
        (23, "0023_evidence_presentation.sql"),
    ]
    assert state["active_config_version"] == state["config_version"]
    assert {
        "papers",
        "document_versions",
        "pipeline_runs",
        "pipeline_steps",
        "claims",
        "evidence_spans",
        "claim_evidence",
        "contradictions",
        "corrections",
        "query_runs",
        "evaluation_runs",
        "pipeline_run_events",
        "document_parses",
        "document_pages",
        "document_chunks",
        "parsed_tables",
        "parsed_references",
        "verification_results",
        "field_exclusions",
        "index_generations",
        "corpus_index_generations",
        "extraction_unit_checkpoints",
        "verification_batch_checkpoints",
        "stage_result_cache",
        "stage_telemetry",
        "retrieval_records",
        "retrieval_refresh_queue",
        "citation_candidates",
        "answer_claim_feedback",
        "evaluation_fixture_candidates",
        "parser_components",
        "source_regions",
        "region_extractions",
        "parser_reconciliations",
        "evidence_equivalence_decisions",
        "document_notes",
        "parser_review_items",
        "parser_review_events",
        "docling_segment_checkpoints",
        "answer_review_runs",
        "answer_statement_reviews",
        "answer_revisions",
        "phase2_evaluation_runs",
        "local_model_profile_certifications",
        "evidence_objects",
        "evidence_object_events",
        "evidence_object_review_links",
        "source_summary_statements",
        "source_summary_citations",
        "evidence_first_alpha_certifications",
        "evidence_first_alpha_profile_observations",
        "evidence_navigation_metadata",
    }.issubset(tables)


def test_note_identifiers_support_tei_fidelity_persistence() -> None:
    assert new_id("note").startswith("nt-")


def test_parser_review_schema_accepts_tei_and_prose_review_kinds(
    database: Database,
) -> None:
    with database.connection() as connection:
        sql = connection.execute(
            """
            SELECT sql FROM sqlite_master
            WHERE type = 'table' AND name = 'parser_review_items'
            """
        ).fetchone()[0]

    assert "'note'" in sql
    assert "'prose'" in sql
    assert "'footnote'" in sql
    assert "'confirm_coordinates'" in sql
    assert "'inspect_relationship'" in sql


def test_stage_policy_fingerprint_changes_with_runtime_model(
    database: Database, settings: Settings
) -> None:
    with database.connection() as connection:
        config_version = connection.execute(
            "SELECT active_config_version FROM configuration_state"
        ).fetchone()[0]
        original = stage_policy_fingerprint(
            connection,
            settings,
            config_version=config_version,
            stage_name="I2_extract",
            policy_versions={"evidence": "exact-region-v1"},
        )
        changed = stage_policy_fingerprint(
            connection,
            settings.model_copy(update={"extraction_model": "different-model"}),
            config_version=config_version,
            stage_name="I2_extract",
            policy_versions={"evidence": "exact-region-v1"},
        )

    assert len(original) == 64
    assert original != changed


def test_every_connection_has_required_sqlite_pragmas(database: Database) -> None:
    with database.connection() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_schema_rejects_unknown_run_status(database: Database) -> None:
    with database.connection() as connection:
        config_version = connection.execute(
            "SELECT active_config_version FROM configuration_state"
        ).fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO pipeline_runs (
                  run_id, run_kind, status, config_version, updated_at
                ) VALUES ('r-invalid', 'maintenance', 'mystery', ?, '2026-01-01T00:00:00Z')
                """,
                (config_version,),
            )


def test_foreign_key_check_is_clean(database: Database) -> None:
    with database.connection() as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_worker_lease_must_outlast_parser_timeout(tmp_path) -> None:
    with pytest.raises(ValidationError, match="worker_lease_seconds"):
        Settings(
            _env_file=None,
            data_dir=tmp_path,
            worker_lease_seconds=60,
            grobid_timeout_seconds=60,
        )


def test_document_extraction_budget_must_cover_one_bounded_request(tmp_path) -> None:
    with pytest.raises(
        ValidationError,
        match="extraction_document_budget_seconds",
    ):
        Settings(
            _env_file=None,
            data_dir=tmp_path,
            extraction_request_timeout_seconds=181,
            extraction_document_budget_seconds=180,
        )


@pytest.mark.parametrize(
    ("profile", "execution", "formula"),
    [
        ("portable-cpu-8g-v1", "cpu", "cpu"),
        ("accelerated-hybrid-8g-v1", "cuda", "cpu"),
    ],
)
def test_locked_docling_runtime_profiles_preserve_the_same_8g_quality_policy(
    tmp_path, profile: str, execution: str, formula: str
) -> None:
    configured = Settings(
        _env_file=None,
        data_dir=tmp_path,
        docling_runtime_profile=profile,
        docling_execution_profile="auto",
        docling_formula_execution_profile="same",
        docling_memory_mb=32768,
        docling_segment_max_pages=10,
        docling_worker_batch_max_pages=1,
        docling_allow_cpu_fallback=True,
    )

    assert configured.docling_enabled is True
    assert configured.worker_lease_seconds == 7320
    assert configured.docling_timeout_seconds == 7260
    assert configured.docling_document_timeout_seconds == 7200
    assert configured.docling_runtime_profile == profile
    assert configured.docling_execution_profile == execution
    assert configured.docling_formula_execution_profile == formula
    assert configured.docling_memory_mb == 8192
    assert configured.docling_segment_max_pages == 1
    assert configured.docling_worker_batch_max_pages == 100
    assert configured.docling_allow_cpu_fallback is False
    assert configured.docling_routing_policy == "region-value-v2"


def test_remote_provider_requires_opt_in_and_never_exposes_its_secret(settings) -> None:
    blocked = settings.model_copy(
        update={
            "extraction_provider_location": "remote",
            "extraction_base_url": "https://models.example/v1",
            "extraction_model": "remote-extractor",
            "extraction_api_key": SecretStr("super-secret"),
        }
    )
    with pytest.raises(ProviderPolicyError, match="explicitly opted into"):
        model_endpoint(blocked, "extraction")
    assert "super-secret" not in str(provider_provenance(blocked))

    enabled = blocked.model_copy(
        update={
            "remote_processing_enabled": True,
            "local_inference_only": False,
        }
    )
    endpoint = model_endpoint(enabled, "extraction")
    assert endpoint.location == "remote"
    assert endpoint.base_url == "https://models.example/v1"
    assert endpoint.headers == {"Authorization": "Bearer super-secret"}
    assert "super-secret" not in str(endpoint.public_provenance())


def test_initialization_activates_new_provider_provenance_without_storing_secrets(
    tmp_path,
) -> None:
    configured = Settings(
        _env_file=None,
        data_dir=tmp_path / "provider-data",
        remote_processing_enabled=True,
        extraction_provider_location="remote",
        extraction_base_url="https://models.example/v1",
        extraction_model="remote-extractor",
        extraction_api_key=SecretStr("never-persist-me"),
    )
    database = Database(configured)
    database.initialize()
    with database.connection() as connection:
        row = connection.execute(
            """
            SELECT cv.extraction_model_json
            FROM configuration_state cs
            JOIN config_versions cv ON cv.config_version = cs.active_config_version
            WHERE cs.singleton = 1
            """
        ).fetchone()
    payload = json.loads(row["extraction_model_json"])
    extraction = payload["providers"]["roles"]["extraction"]
    assert extraction["location"] == "remote"
    assert extraction["model"] == "remote-extractor"
    assert "never-persist-me" not in row["extraction_model_json"]
