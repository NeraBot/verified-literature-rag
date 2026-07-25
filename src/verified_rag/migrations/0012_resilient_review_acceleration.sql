CREATE TABLE parser_review_items (
  review_item_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  parse_id TEXT NOT NULL REFERENCES document_parses(parse_id),
  document_version_id TEXT NOT NULL REFERENCES document_versions(document_version_id),
  source_region_id TEXT REFERENCES source_regions(source_region_id),
  object_kind TEXT NOT NULL CHECK (
    object_kind IN ('table','formula','figure','chart','metadata','document')
  ),
  object_key TEXT NOT NULL,
  reason_code TEXT NOT NULL,
  severity TEXT NOT NULL CHECK (severity IN ('low','medium','high','critical')),
  status TEXT NOT NULL CHECK (
    status IN ('pending','accepted','edited','rejected','resolved')
  ),
  recommended_action TEXT NOT NULL CHECK (
    recommended_action IN (
      'confirm_selection','compare_payloads','correct_transcription',
      'retry_extraction','confirm_metadata'
    )
  ),
  evidence_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(evidence_json)),
  decision_json TEXT CHECK (
    decision_json IS NULL OR json_valid(decision_json)
  ),
  reviewer TEXT,
  created_at TEXT NOT NULL,
  decided_at TEXT,
  UNIQUE (run_id, object_kind, object_key, reason_code)
);

CREATE INDEX parser_review_items_pending
  ON parser_review_items(status, severity, created_at);

CREATE TABLE parser_review_events (
  review_event_id TEXT PRIMARY KEY,
  review_item_id TEXT NOT NULL REFERENCES parser_review_items(review_item_id),
  action TEXT NOT NULL CHECK (
    action IN ('created','accepted','edited','rejected','resolved','reopened')
  ),
  value_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(value_json)),
  reviewer TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX parser_review_events_by_item
  ON parser_review_events(review_item_id, created_at);

CREATE TABLE docling_segment_checkpoints (
  checkpoint_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  document_version_id TEXT NOT NULL REFERENCES document_versions(document_version_id),
  source_sha256 TEXT NOT NULL CHECK (length(source_sha256) = 64),
  policy_fingerprint TEXT NOT NULL CHECK (length(policy_fingerprint) = 64),
  page_start INTEGER NOT NULL CHECK (page_start > 0),
  page_end INTEGER NOT NULL CHECK (page_end >= page_start),
  status TEXT NOT NULL CHECK (
    status IN ('pending','running','completed','failed','invalidated')
  ),
  attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
  artifact_uri TEXT,
  artifact_sha256 TEXT CHECK (
    artifact_sha256 IS NULL OR length(artifact_sha256) = 64
  ),
  artifact_bytes INTEGER CHECK (artifact_bytes IS NULL OR artifact_bytes >= 0),
  execution_profile TEXT CHECK (
    execution_profile IS NULL OR execution_profile IN ('cpu','cuda')
  ),
  resource_usage_json TEXT NOT NULL DEFAULT '{}' CHECK (
    json_valid(resource_usage_json)
  ),
  error_message TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  UNIQUE (
    run_id, source_sha256, policy_fingerprint, page_start, page_end
  )
);

CREATE INDEX docling_segment_checkpoints_resume
  ON docling_segment_checkpoints(
    run_id, source_sha256, policy_fingerprint, status, page_start
  );
