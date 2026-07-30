ALTER TABLE parser_review_events RENAME TO parser_review_events_v16;
ALTER TABLE parser_review_items RENAME TO parser_review_items_v16;

CREATE TABLE parser_review_items (
  review_item_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  parse_id TEXT NOT NULL REFERENCES document_parses(parse_id),
  document_version_id TEXT NOT NULL REFERENCES document_versions(document_version_id),
  source_region_id TEXT REFERENCES source_regions(source_region_id),
  object_kind TEXT NOT NULL CHECK (
    object_kind IN (
      'table','formula','algorithm','figure','chart','metadata','document',
      'prose','note','caption','footnote'
    )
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
      'retry_extraction','confirm_metadata','confirm_coordinates',
      'inspect_relationship'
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

INSERT INTO parser_review_items (
  review_item_id, run_id, parse_id, document_version_id, source_region_id,
  object_kind, object_key, reason_code, severity, status, recommended_action,
  evidence_json, decision_json, reviewer, created_at, decided_at
)
SELECT
  review_item_id, run_id, parse_id, document_version_id, source_region_id,
  object_kind, object_key, reason_code, severity, status, recommended_action,
  evidence_json, decision_json, reviewer, created_at, decided_at
FROM parser_review_items_v16;

INSERT INTO parser_review_events (
  review_event_id, review_item_id, action, value_json, reviewer, created_at
)
SELECT
  review_event_id, review_item_id, action, value_json, reviewer, created_at
FROM parser_review_events_v16;

DROP TABLE parser_review_events_v16;
DROP TABLE parser_review_items_v16;

CREATE INDEX parser_review_items_pending
  ON parser_review_items(status, severity, created_at);

CREATE INDEX parser_review_events_by_item
  ON parser_review_events(review_item_id, created_at);
