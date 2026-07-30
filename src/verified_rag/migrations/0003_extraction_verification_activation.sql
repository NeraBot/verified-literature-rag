CREATE TABLE verification_results (
  verification_id TEXT PRIMARY KEY,
  extraction_id TEXT NOT NULL REFERENCES extractions(extraction_id),
  target_type TEXT NOT NULL CHECK (target_type IN ('claim','study_attribute')),
  target_id TEXT NOT NULL,
  attempt INTEGER NOT NULL CHECK (attempt > 0),
  span_id TEXT REFERENCES evidence_spans(span_id),
  existence_ok INTEGER NOT NULL CHECK (existence_ok IN (0,1)),
  anchoring_ok INTEGER NOT NULL CHECK (anchoring_ok IN (0,1)),
  faithfulness_status TEXT NOT NULL CHECK (
    faithfulness_status IN ('clean','qualified','contradicted','insufficient_evidence','not_checked')
  ),
  context_status TEXT NOT NULL CHECK (
    context_status IN ('clean','qualified','contradicted','insufficient_evidence','not_checked')
  ),
  hedge_status TEXT NOT NULL CHECK (
    hedge_status IN ('clean','qualified','missing','not_applicable','not_checked')
  ),
  verdict TEXT NOT NULL CHECK (
    verdict IN ('verified','qualified','failed','excluded')
  ),
  reason TEXT,
  model_config_version TEXT NOT NULL REFERENCES config_versions(config_version),
  details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
  created_at TEXT NOT NULL,
  UNIQUE (target_type, target_id, attempt)
);

CREATE INDEX verification_results_by_extraction
  ON verification_results(extraction_id, target_type, target_id, attempt);

CREATE TABLE field_exclusions (
  exclusion_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  target_type TEXT NOT NULL CHECK (target_type IN ('claim','study_attribute')),
  target_id TEXT NOT NULL,
  reason TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (target_type, target_id)
);

CREATE TABLE index_generations (
  index_generation_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL UNIQUE REFERENCES pipeline_runs(run_id),
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  document_version_id TEXT NOT NULL REFERENCES document_versions(document_version_id),
  extraction_id TEXT NOT NULL REFERENCES extractions(extraction_id),
  index_path TEXT NOT NULL UNIQUE,
  checksum TEXT NOT NULL CHECK (length(checksum) = 64),
  manifest_json TEXT NOT NULL CHECK (json_valid(manifest_json)),
  status TEXT NOT NULL CHECK (status IN ('staged','active','abandoned')),
  created_at TEXT NOT NULL,
  activated_at TEXT
);

CREATE INDEX index_generations_by_paper
  ON index_generations(paper_id, status, created_at);

ALTER TABLE evidence_spans
  ADD COLUMN source_locator_kind TEXT CHECK (source_locator_kind IN ('chunk','table'));

ALTER TABLE evidence_spans
  ADD COLUMN source_locator_id TEXT;

CREATE TRIGGER evidence_span_source_matches_parse_insert
BEFORE INSERT ON evidence_spans
FOR EACH ROW
WHEN NEW.source_locator_kind IS NULL OR NEW.source_locator_id IS NULL OR NOT EXISTS (
  SELECT 1 FROM document_chunks c
  WHERE NEW.source_locator_kind = 'chunk'
    AND c.chunk_id = NEW.source_locator_id
    AND c.parse_id = NEW.parse_id
    AND c.document_version_id = NEW.document_version_id
  UNION ALL
  SELECT 1 FROM parsed_tables t
  WHERE NEW.source_locator_kind = 'table'
    AND t.table_id = NEW.source_locator_id
    AND t.parse_id = NEW.parse_id
    AND t.document_version_id = NEW.document_version_id
)
BEGIN
  SELECT RAISE(ABORT, 'evidence span source must belong to its immutable parse');
END;

CREATE TRIGGER verified_claim_requires_evidence_update
BEFORE UPDATE OF verification_status ON claims
FOR EACH ROW
WHEN NEW.verification_status IN ('verified','qualified') AND NOT EXISTS (
  SELECT 1 FROM claim_evidence ce
  WHERE ce.claim_id = NEW.claim_id
    AND ce.evidence_role IN ('supports','qualifies')
)
BEGIN
  SELECT RAISE(ABORT, 'verified claim requires supporting evidence');
END;
