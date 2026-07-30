from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping

from verified_rag.config import Settings, canonical_json
from verified_rag.model_profiles import (
    adaptive_setting,
    extraction_claim_passes,
    profile_provenance,
    role_max_output_tokens,
    role_model,
)

POLICY_MANIFEST_VERSION = "m3.5-utilization-v1"


def sha256_json(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def stage_policy_manifest(
    connection: sqlite3.Connection,
    settings: Settings,
    *,
    config_version: str,
    stage_name: str,
    policy_versions: Mapping[str, str],
) -> dict[str, object]:
    row = connection.execute(
        "SELECT * FROM config_versions WHERE config_version = ?",
        (config_version,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Unknown configuration version: {config_version}")

    if stage_name == "I2_extract":
        runtime = {
            "model": role_model(settings, "extraction"),
            "provider_location": settings.extraction_provider_location,
            "max_output_tokens": role_max_output_tokens(settings, "extraction"),
            "unit_max_chars": adaptive_setting(
                settings, "extraction_unit_max_chars"
            ),
            "evidence_batch_size": adaptive_setting(
                settings, "extraction_evidence_batch_size"
            ),
            "claim_passes": extraction_claim_passes(settings),
            "generation_profile": profile_provenance(settings),
        }
        config_fields = {
            "model": json.loads(row["extraction_model_json"]),
            "prompts": json.loads(row["prompt_versions_json"]),
            "chunking": json.loads(row["chunking_json"]),
        }
    elif stage_name == "I3_verify":
        runtime = {
            "model": role_model(settings, "verification"),
            "provider_location": settings.verification_provider_location,
            "max_output_tokens": role_max_output_tokens(
                settings, "verification"
            ),
            "batch_size": adaptive_setting(
                settings, "verification_batch_size"
            ),
            "generation_profile": profile_provenance(settings),
        }
        config_fields = {
            "model": json.loads(row["reviewer_model_json"]),
            "prompts": json.loads(row["prompt_versions_json"]),
        }
    elif stage_name == "I1_parse":
        runtime = {
            "docling_enabled": settings.docling_enabled,
            "routing_policy": settings.docling_routing_policy,
            "neighbor_pages": settings.docling_neighbor_pages,
            "max_routed_pages": settings.docling_max_routed_pages,
        }
        config_fields = {"parser": json.loads(row["parser_json"])}
    else:
        runtime = {}
        config_fields = {}

    return {
        "manifest_version": POLICY_MANIFEST_VERSION,
        "stage_name": stage_name,
        "config_version": config_version,
        "config": config_fields,
        "runtime": runtime,
        "policies": dict(sorted(policy_versions.items())),
    }


def stage_policy_fingerprint(
    connection: sqlite3.Connection,
    settings: Settings,
    *,
    config_version: str,
    stage_name: str,
    policy_versions: Mapping[str, str],
) -> str:
    return sha256_json(
        stage_policy_manifest(
            connection,
            settings,
            config_version=config_version,
            stage_name=stage_name,
            policy_versions=policy_versions,
        )
    )

def stage_cache_key(
    *, stage_name: str, source_digest: str, policy_fingerprint: str
) -> str:
    return sha256_json(
        {
            "stage_name": stage_name,
            "source_digest": source_digest,
            "policy_fingerprint": policy_fingerprint,
        }
    )
