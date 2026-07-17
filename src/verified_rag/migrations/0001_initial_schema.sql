CREATE TABLE config_versions (
  config_version TEXT PRIMARY KEY,
  parser_json TEXT NOT NULL CHECK (json_valid(parser_json)),
  extraction_model_json TEXT NOT NULL CHECK (json_valid(extraction_model_json)),
  reviewer_model_json TEXT NOT NULL CHECK (json_valid(reviewer_model_json)),
  prompt_versions_json TEXT NOT NULL CHECK (json_valid(prompt_versions_json)),
  embedding_json TEXT NOT NULL CHECK (json_valid(embedding_json)),
  retrieval_json TEXT NOT NULL CHECK (json_valid(retrieval_json)),
  chunking_json TEXT NOT NULL CHECK (json_valid(chunking_json)),
  created_at TEXT NOT NULL
);

CREATE TABLE configuration_state (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  active_config_version TEXT NOT NULL REFERENCES config_versions(config_version),
  updated_at TEXT NOT NULL
);

CREATE TABLE papers (
  paper_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  authors_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(authors_json)),
  aliases_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(aliases_json)),
  doi TEXT,
  abstract_text TEXT,
  year INTEGER CHECK (year IS NULL OR year BETWEEN 1000 AND 9999),
  venue TEXT,
  pub_date TEXT,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','active','tombstoned')),
  active_run_id TEXT,
  created_at TEXT NOT NULL,
  ingested_at TEXT,
  tombstoned_at TEXT,
  tombstone_reason TEXT,
  CHECK (
    (status = 'tombstoned' AND tombstoned_at IS NOT NULL AND tombstone_reason IS NOT NULL)
    OR status <> 'tombstoned'
  ),
  FOREIGN KEY (active_run_id, paper_id) REFERENCES pipeline_runs(run_id, paper_id)
);

CREATE UNIQUE INDEX unique_paper_doi
  ON papers(lower(doi)) WHERE doi IS NOT NULL;
CREATE INDEX papers_by_status ON papers(status, created_at);

CREATE TABLE document_versions (
  document_version_id TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  source_sha256 TEXT NOT NULL UNIQUE CHECK (length(source_sha256) = 64),
  original_filename TEXT NOT NULL,
  pdf_path TEXT NOT NULL UNIQUE,
  page_count INTEGER CHECK (page_count IS NULL OR page_count > 0),
  parse_method TEXT,
  parser_version TEXT,
  ocr_version TEXT,
  page_map_json TEXT CHECK (page_map_json IS NULL OR json_valid(page_map_json)),
  created_at TEXT NOT NULL,
  UNIQUE (document_version_id, paper_id)
);

CREATE INDEX document_versions_by_paper
  ON document_versions(paper_id, created_at);

CREATE TABLE pipeline_runs (
  run_id TEXT PRIMARY KEY,
  paper_id TEXT REFERENCES papers(paper_id),
  document_version_id TEXT,
  run_kind TEXT NOT NULL CHECK (
    run_kind IN ('ingestion','re_extraction','query','evaluation','maintenance')
  ),
  status TEXT NOT NULL CHECK (
    status IN (
      'queued','running','retrying','paused','recovery_required','staged',
      'active','completed','failed','cancelled'
    )
  ),
  current_step TEXT,
  config_version TEXT NOT NULL REFERENCES config_versions(config_version),
  started_at TEXT,
  updated_at TEXT NOT NULL,
  finished_at TEXT,
  error_code TEXT,
  error_message TEXT,
  retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
  lease_owner TEXT,
  lease_expires_at TEXT,
  pause_requested INTEGER NOT NULL DEFAULT 0 CHECK (pause_requested IN (0,1)),
  cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0,1)),
  CHECK (
    (paper_id IS NOT NULL AND document_version_id IS NOT NULL)
    OR run_kind IN ('query','evaluation','maintenance')
  ),
  UNIQUE (run_id, paper_id),
  UNIQUE (run_id, paper_id, document_version_id),
  FOREIGN KEY (document_version_id, paper_id)
    REFERENCES document_versions(document_version_id, paper_id)
);

CREATE INDEX pipeline_runs_queue
  ON pipeline_runs(status, updated_at, run_kind);
CREATE INDEX pipeline_runs_by_paper
  ON pipeline_runs(paper_id, updated_at);

CREATE TABLE pipeline_steps (
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  step_name TEXT NOT NULL,
  status TEXT NOT NULL CHECK (
    status IN ('queued','running','retrying','paused','completed','failed','cancelled','skipped')
  ),
  attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt > 0),
  progress_current INTEGER CHECK (progress_current IS NULL OR progress_current >= 0),
  progress_total INTEGER CHECK (progress_total IS NULL OR progress_total >= 0),
  artifact_manifest_json TEXT CHECK (
    artifact_manifest_json IS NULL OR json_valid(artifact_manifest_json)
  ),
  started_at TEXT,
  finished_at TEXT,
  error_message TEXT,
  PRIMARY KEY (run_id, step_name, attempt),
  CHECK (
    progress_current IS NULL OR progress_total IS NULL OR progress_current <= progress_total
  )
);

CREATE TABLE run_artifacts (
  artifact_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  artifact_kind TEXT NOT NULL,
  store_kind TEXT NOT NULL CHECK (store_kind IN ('sqlite','filesystem','index')),
  artifact_uri TEXT NOT NULL,
  checksum TEXT,
  status TEXT NOT NULL CHECK (status IN ('staged','verified','active','abandoned')),
  metadata_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata_json)),
  created_at TEXT NOT NULL,
  UNIQUE (run_id, artifact_kind, artifact_uri)
);

CREATE TABLE extractions (
  extraction_id TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  document_version_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  model_config_version TEXT NOT NULL REFERENCES config_versions(config_version),
  navigation_summary TEXT,
  is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0,1)),
  created_at TEXT NOT NULL,
  UNIQUE (run_id),
  UNIQUE (extraction_id, paper_id),
  FOREIGN KEY (document_version_id, paper_id)
    REFERENCES document_versions(document_version_id, paper_id),
  FOREIGN KEY (run_id, paper_id, document_version_id)
    REFERENCES pipeline_runs(run_id, paper_id, document_version_id)
);

CREATE UNIQUE INDEX one_current_extraction_per_paper
  ON extractions(paper_id) WHERE is_current = 1;

CREATE TABLE claims (
  claim_id TEXT PRIMARY KEY,
  lineage_id TEXT NOT NULL,
  predecessor_claim_id TEXT REFERENCES claims(claim_id),
  extraction_id TEXT NOT NULL,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  claim_kind TEXT NOT NULL CHECK (
    claim_kind IN ('problem','method','dataset','limitation','key_result')
  ),
  claim_text TEXT NOT NULL,
  population TEXT,
  intervention_or_system TEXT,
  outcome TEXT,
  metric TEXT,
  value_json TEXT CHECK (value_json IS NULL OR json_valid(value_json)),
  unit TEXT,
  conditions_json TEXT CHECK (conditions_json IS NULL OR json_valid(conditions_json)),
  hedges TEXT NOT NULL,
  verification_status TEXT NOT NULL CHECK (
    verification_status IN ('proposed','verified','qualified','failed','excluded')
  ),
  verified_at TEXT,
  created_at TEXT NOT NULL,
  CHECK (predecessor_claim_id IS NULL OR predecessor_claim_id <> claim_id),
  CHECK (verification_status <> 'verified' OR verified_at IS NOT NULL),
  UNIQUE (claim_id, paper_id),
  FOREIGN KEY (extraction_id, paper_id)
    REFERENCES extractions(extraction_id, paper_id)
);

CREATE INDEX claims_by_lineage ON claims(lineage_id, extraction_id);
CREATE INDEX claims_by_paper_kind ON claims(paper_id, claim_kind, verification_status);

CREATE TABLE evidence_spans (
  span_id TEXT PRIMARY KEY,
  document_version_id TEXT NOT NULL REFERENCES document_versions(document_version_id),
  chunk_id TEXT NOT NULL,
  quote_text TEXT NOT NULL,
  normalized_quote_hash TEXT NOT NULL,
  page_start INTEGER NOT NULL CHECK (page_start > 0),
  page_end INTEGER NOT NULL CHECK (page_end >= page_start),
  section TEXT,
  char_start INTEGER CHECK (char_start IS NULL OR char_start >= 0),
  char_end INTEGER CHECK (char_end IS NULL OR char_end >= 0),
  bbox_json TEXT CHECK (bbox_json IS NULL OR json_valid(bbox_json)),
  source_kind TEXT NOT NULL CHECK (
    source_kind IN ('text','table','figure','ocr','caption','footnote')
  ),
  table_cell_json TEXT CHECK (table_cell_json IS NULL OR json_valid(table_cell_json)),
  created_at TEXT NOT NULL,
  CHECK (char_start IS NULL OR char_end IS NULL OR char_end >= char_start)
);

CREATE INDEX evidence_by_document_page
  ON evidence_spans(document_version_id, page_start, page_end);

CREATE TABLE claim_evidence (
  claim_id TEXT NOT NULL REFERENCES claims(claim_id),
  span_id TEXT NOT NULL REFERENCES evidence_spans(span_id),
  evidence_role TEXT NOT NULL DEFAULT 'supports'
    CHECK (evidence_role IN ('supports','qualifies','contradicts','context')),
  context_span_ids_json TEXT CHECK (
    context_span_ids_json IS NULL OR json_valid(context_span_ids_json)
  ),
  PRIMARY KEY (claim_id, span_id, evidence_role)
);

CREATE TRIGGER claim_evidence_same_document_insert
BEFORE INSERT ON claim_evidence
FOR EACH ROW
WHEN (
  SELECT e.document_version_id
  FROM claims c JOIN extractions e ON e.extraction_id = c.extraction_id
  WHERE c.claim_id = NEW.claim_id
) <> (
  SELECT document_version_id FROM evidence_spans WHERE span_id = NEW.span_id
)
BEGIN
  SELECT RAISE(ABORT, 'claim evidence must use the claim extraction document version');
END;

CREATE TRIGGER claim_evidence_same_document_update
BEFORE UPDATE OF claim_id, span_id ON claim_evidence
FOR EACH ROW
WHEN (
  SELECT e.document_version_id
  FROM claims c JOIN extractions e ON e.extraction_id = c.extraction_id
  WHERE c.claim_id = NEW.claim_id
) <> (
  SELECT document_version_id FROM evidence_spans WHERE span_id = NEW.span_id
)
BEGIN
  SELECT RAISE(ABORT, 'claim evidence must use the claim extraction document version');
END;

CREATE TABLE study_attributes (
  attribute_id TEXT PRIMARY KEY,
  extraction_id TEXT NOT NULL,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  name TEXT NOT NULL,
  value_json TEXT NOT NULL CHECK (json_valid(value_json)),
  span_id TEXT REFERENCES evidence_spans(span_id),
  verification_status TEXT NOT NULL CHECK (
    verification_status IN ('proposed','verified','qualified','failed','excluded')
  ),
  created_at TEXT NOT NULL,
  UNIQUE (extraction_id, name),
  CHECK (verification_status <> 'verified' OR span_id IS NOT NULL),
  FOREIGN KEY (extraction_id, paper_id)
    REFERENCES extractions(extraction_id, paper_id)
);

CREATE TRIGGER study_attribute_same_document_insert
BEFORE INSERT ON study_attributes
FOR EACH ROW
WHEN NEW.span_id IS NOT NULL AND (
  SELECT document_version_id FROM extractions WHERE extraction_id = NEW.extraction_id
) <> (
  SELECT document_version_id FROM evidence_spans WHERE span_id = NEW.span_id
)
BEGIN
  SELECT RAISE(ABORT, 'study attribute evidence must use the extraction document version');
END;

CREATE TRIGGER study_attribute_same_document_update
BEFORE UPDATE OF extraction_id, span_id ON study_attributes
FOR EACH ROW
WHEN NEW.span_id IS NOT NULL AND (
  SELECT document_version_id FROM extractions WHERE extraction_id = NEW.extraction_id
) <> (
  SELECT document_version_id FROM evidence_spans WHERE span_id = NEW.span_id
)
BEGIN
  SELECT RAISE(ABORT, 'study attribute evidence must use the extraction document version');
END;

CREATE TABLE links (
  link_id TEXT PRIMARY KEY,
  from_paper TEXT NOT NULL REFERENCES papers(paper_id),
  to_paper TEXT NOT NULL REFERENCES papers(paper_id),
  source_claim_id TEXT,
  target_claim_id TEXT,
  relation TEXT NOT NULL CHECK (
    relation IN ('cites','extends','contradicts','replicates','same_group')
  ),
  evidence_span_id TEXT REFERENCES evidence_spans(span_id),
  classification_explanation TEXT,
  confidence REAL CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
  status TEXT NOT NULL DEFAULT 'staged'
    CHECK (status IN ('staged','active','inactive','disputed')),
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  created_at TEXT NOT NULL,
  UNIQUE (from_paper, to_paper, relation, source_claim_id, target_claim_id, run_id),
  CHECK (from_paper <> to_paper OR relation = 'same_group'),
  FOREIGN KEY (source_claim_id, from_paper) REFERENCES claims(claim_id, paper_id),
  FOREIGN KEY (target_claim_id, to_paper) REFERENCES claims(claim_id, paper_id)
);

CREATE TABLE contradictions (
  contradiction_id TEXT PRIMARY KEY,
  type TEXT NOT NULL CHECK (
    type IN ('conditions_differ','superseded','quality_gap','genuine','insufficient_information')
  ),
  adjudication TEXT NOT NULL,
  evidence_weights_json TEXT CHECK (
    evidence_weights_json IS NULL OR json_valid(evidence_weights_json)
  ),
  status TEXT NOT NULL CHECK (
    status IN ('auto_resolved','pending_user','user_resolved','open_disagreement','reopened')
  ),
  user_stance TEXT,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  created_at TEXT NOT NULL,
  resolved_at TEXT
);

CREATE TABLE contradiction_claims (
  contradiction_id TEXT NOT NULL REFERENCES contradictions(contradiction_id),
  claim_id TEXT NOT NULL REFERENCES claims(claim_id),
  role TEXT NOT NULL,
  PRIMARY KEY (contradiction_id, claim_id)
);

CREATE TABLE contradiction_evidence (
  contradiction_id TEXT NOT NULL REFERENCES contradictions(contradiction_id),
  span_id TEXT NOT NULL REFERENCES evidence_spans(span_id),
  purpose TEXT NOT NULL,
  PRIMARY KEY (contradiction_id, span_id, purpose)
);

CREATE TABLE corrections (
  correction_id TEXT PRIMARY KEY,
  target_type TEXT NOT NULL CHECK (target_type IN ('claim','study_attribute')),
  target_id TEXT NOT NULL,
  base_extraction_id TEXT REFERENCES extractions(extraction_id),
  original_json TEXT NOT NULL CHECK (json_valid(original_json)),
  proposed_json TEXT NOT NULL CHECK (json_valid(proposed_json)),
  evidence_span_id TEXT REFERENCES evidence_spans(span_id),
  source_of_error TEXT NOT NULL CHECK (
    source_of_error IN ('extraction','retrieval','synthesis_only','user')
  ),
  flagged_by TEXT NOT NULL,
  reason_tag TEXT,
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','approved','edited','rejected','reversed','stale')),
  created_at TEXT NOT NULL,
  decided_at TEXT
);

CREATE TABLE correction_events (
  event_id TEXT PRIMARY KEY,
  correction_id TEXT NOT NULL REFERENCES corrections(correction_id),
  action TEXT NOT NULL,
  value_json TEXT CHECK (value_json IS NULL OR json_valid(value_json)),
  reason TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE query_runs (
  query_run_id TEXT PRIMARY KEY,
  pipeline_run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  question TEXT NOT NULL,
  route TEXT NOT NULL CHECK (route IN ('lookup','synthesis')),
  status TEXT NOT NULL,
  config_version TEXT NOT NULL REFERENCES config_versions(config_version),
  answer_text TEXT,
  reviewer_status TEXT,
  coverage_json TEXT CHECK (coverage_json IS NULL OR json_valid(coverage_json)),
  created_at TEXT NOT NULL,
  stale_at TEXT,
  stale_reason TEXT,
  UNIQUE (pipeline_run_id)
);

CREATE TABLE answer_claims (
  query_run_id TEXT NOT NULL REFERENCES query_runs(query_run_id),
  answer_claim_key TEXT NOT NULL,
  claim_id TEXT NOT NULL REFERENCES claims(claim_id),
  span_id TEXT NOT NULL REFERENCES evidence_spans(span_id),
  reviewer_verdict TEXT CHECK (
    reviewer_verdict IS NULL OR reviewer_verdict IN (
      'supported','partially_supported','unsupported','contradicted'
    )
  ),
  PRIMARY KEY (query_run_id, answer_claim_key, claim_id, span_id)
);

CREATE TABLE pattern_log (
  pattern_event_id TEXT PRIMARY KEY,
  reason_tag TEXT NOT NULL,
  occurred_at TEXT NOT NULL,
  correction_id TEXT REFERENCES corrections(correction_id),
  notes TEXT
);

CREATE INDEX pattern_log_by_reason ON pattern_log(reason_tag, occurred_at);

CREATE TABLE golden_questions (
  question_id TEXT PRIMARY KEY,
  question TEXT NOT NULL,
  expected_json TEXT NOT NULL CHECK (json_valid(expected_json)),
  kind TEXT NOT NULL CHECK (
    kind IN ('fact','table_fact','qualifier','recall','citation','contradiction','negative')
  ),
  labels_version TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1))
);

CREATE TABLE evaluation_runs (
  evaluation_run_id TEXT PRIMARY KEY,
  pipeline_run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  labels_version TEXT NOT NULL,
  corpus_snapshot_json TEXT NOT NULL CHECK (json_valid(corpus_snapshot_json)),
  config_version TEXT NOT NULL REFERENCES config_versions(config_version),
  code_version TEXT,
  metrics_json TEXT CHECK (metrics_json IS NULL OR json_valid(metrics_json)),
  created_at TEXT NOT NULL,
  finished_at TEXT,
  UNIQUE (pipeline_run_id)
);

CREATE TABLE evaluation_results (
  evaluation_run_id TEXT NOT NULL REFERENCES evaluation_runs(evaluation_run_id),
  question_id TEXT NOT NULL REFERENCES golden_questions(question_id),
  status TEXT NOT NULL CHECK (status IN ('passed','failed','error','skipped')),
  result_json TEXT NOT NULL CHECK (json_valid(result_json)),
  PRIMARY KEY (evaluation_run_id, question_id)
);
