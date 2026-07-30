CREATE TABLE evidence_objects (
  evidence_object_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  document_version_id TEXT NOT NULL REFERENCES document_versions(document_version_id),
  extraction_id TEXT NOT NULL REFERENCES extractions(extraction_id),
  parse_id TEXT NOT NULL REFERENCES document_parses(parse_id),
  object_kind TEXT NOT NULL CHECK (
    object_kind IN (
      'prose','table','formula','figure','chart','caption','footnote',
      'note','algorithm'
    )
  ),
  source_locator_kind TEXT NOT NULL CHECK (
    source_locator_kind IN (
      'chunk','table','note','region_extraction'
    )
  ),
  source_locator_id TEXT NOT NULL,
  source_region_id TEXT REFERENCES source_regions(source_region_id),
  supersedes_evidence_object_id TEXT REFERENCES evidence_objects(evidence_object_id),
  display_text TEXT NOT NULL CHECK (length(trim(display_text)) > 0),
  canonical_payload_json TEXT NOT NULL CHECK (json_valid(canonical_payload_json)),
  content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
  page_start INTEGER CHECK (page_start IS NULL OR page_start > 0),
  page_end INTEGER CHECK (
    page_end IS NULL OR (
      page_start IS NOT NULL AND page_end >= page_start
    )
  ),
  bbox_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(bbox_json)),
  source_authority TEXT NOT NULL DEFAULT 'immutable_i1_parse'
    CHECK (source_authority IN ('immutable_i1_parse','human_correction')),
  created_at TEXT NOT NULL,
  UNIQUE (
    extraction_id, object_kind, source_locator_kind,
    source_locator_id, content_sha256
  )
);

CREATE INDEX evidence_objects_by_parse
  ON evidence_objects(parse_id, object_kind, source_locator_kind);

CREATE INDEX evidence_objects_by_active_source
  ON evidence_objects(paper_id, run_id, extraction_id);

CREATE TABLE evidence_object_events (
  evidence_object_event_id TEXT PRIMARY KEY,
  evidence_object_id TEXT NOT NULL REFERENCES evidence_objects(evidence_object_id),
  state TEXT NOT NULL CHECK (
    state IN ('admitted','accepted','needs_review','quarantined','superseded')
  ),
  reason_code TEXT NOT NULL,
  policy_version TEXT NOT NULL,
  details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
  reviewer TEXT,
  created_at TEXT NOT NULL,
  UNIQUE (evidence_object_id, state, reason_code, policy_version)
);

CREATE INDEX evidence_object_events_latest
  ON evidence_object_events(evidence_object_id, created_at, evidence_object_event_id);

CREATE TABLE evidence_object_review_links (
  evidence_object_id TEXT NOT NULL REFERENCES evidence_objects(evidence_object_id),
  review_item_id TEXT NOT NULL REFERENCES parser_review_items(review_item_id),
  created_at TEXT NOT NULL,
  PRIMARY KEY (evidence_object_id, review_item_id)
);

CREATE VIEW current_evidence_objects AS
SELECT eo.*, latest.state AS verification_state,
       latest.reason_code AS verification_reason_code,
       latest.policy_version AS verification_policy_version,
       latest.reviewer AS verification_reviewer,
       latest.created_at AS verified_at
FROM evidence_objects eo
JOIN evidence_object_events latest
  ON latest.evidence_object_event_id = (
    SELECT event.evidence_object_event_id
    FROM evidence_object_events event
    WHERE event.evidence_object_id = eo.evidence_object_id
    ORDER BY event.rowid DESC
    LIMIT 1
  );

CREATE TRIGGER evidence_objects_are_immutable
BEFORE UPDATE ON evidence_objects
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'evidence objects are immutable; append a new object and event');
END;

CREATE TRIGGER evidence_object_events_are_immutable
BEFORE UPDATE ON evidence_object_events
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'evidence object events are append-only');
END;

CREATE TABLE source_summary_statements (
  query_run_id TEXT NOT NULL REFERENCES query_runs(query_run_id),
  statement_key TEXT NOT NULL,
  statement_text TEXT NOT NULL CHECK (length(trim(statement_text)) > 0),
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  source_fidelity_status TEXT NOT NULL CHECK (
    source_fidelity_status IN ('guard_passed','human_reviewed')
  ),
  created_at TEXT NOT NULL,
  PRIMARY KEY (query_run_id, statement_key)
);

CREATE TABLE source_summary_citations (
  query_run_id TEXT NOT NULL,
  statement_key TEXT NOT NULL,
  evidence_object_id TEXT NOT NULL REFERENCES evidence_objects(evidence_object_id),
  PRIMARY KEY (query_run_id, statement_key, evidence_object_id),
  FOREIGN KEY (query_run_id, statement_key)
    REFERENCES source_summary_statements(query_run_id, statement_key)
);

CREATE INDEX source_summary_citations_by_object
  ON source_summary_citations(evidence_object_id, query_run_id);
