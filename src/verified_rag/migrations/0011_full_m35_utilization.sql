ALTER TABLE document_versions
  ADD COLUMN pdf_profile_json TEXT NOT NULL DEFAULT '{}'
  CHECK (json_valid(pdf_profile_json));

ALTER TABLE parsed_references
  ADD COLUMN reference_metadata_json TEXT NOT NULL DEFAULT '{}'
  CHECK (json_valid(reference_metadata_json));

ALTER TABLE extraction_unit_checkpoints
  ADD COLUMN policy_fingerprint TEXT
  CHECK (policy_fingerprint IS NULL OR length(policy_fingerprint) = 64);

ALTER TABLE verification_batch_checkpoints
  ADD COLUMN request_digest TEXT
  CHECK (request_digest IS NULL OR length(request_digest) = 64);

ALTER TABLE verification_batch_checkpoints
  ADD COLUMN policy_fingerprint TEXT
  CHECK (policy_fingerprint IS NULL OR length(policy_fingerprint) = 64);

CREATE TABLE stage_result_cache (
  cache_key TEXT PRIMARY KEY CHECK (length(cache_key) = 64),
  stage_name TEXT NOT NULL CHECK (stage_name IN ('I2_extract','I3_verify')),
  source_digest TEXT NOT NULL CHECK (length(source_digest) = 64),
  policy_fingerprint TEXT NOT NULL CHECK (length(policy_fingerprint) = 64),
  payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
  hit_count INTEGER NOT NULL DEFAULT 0 CHECK (hit_count >= 0),
  created_at TEXT NOT NULL,
  last_used_at TEXT NOT NULL,
  UNIQUE (stage_name, source_digest, policy_fingerprint)
);

CREATE INDEX stage_result_cache_by_stage
  ON stage_result_cache(stage_name, last_used_at);

CREATE TABLE stage_telemetry (
  telemetry_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  step_name TEXT NOT NULL,
  attempt INTEGER NOT NULL CHECK (attempt > 0),
  policy_fingerprint TEXT CHECK (
    policy_fingerprint IS NULL OR length(policy_fingerprint) = 64
  ),
  wall_seconds REAL NOT NULL CHECK (wall_seconds >= 0),
  cpu_user_seconds REAL CHECK (cpu_user_seconds IS NULL OR cpu_user_seconds >= 0),
  cpu_kernel_seconds REAL CHECK (cpu_kernel_seconds IS NULL OR cpu_kernel_seconds >= 0),
  peak_memory_bytes INTEGER CHECK (peak_memory_bytes IS NULL OR peak_memory_bytes >= 0),
  read_bytes INTEGER CHECK (read_bytes IS NULL OR read_bytes >= 0),
  write_bytes INTEGER CHECK (write_bytes IS NULL OR write_bytes >= 0),
  routed_pages INTEGER CHECK (routed_pages IS NULL OR routed_pages >= 0),
  artifact_bytes INTEGER CHECK (artifact_bytes IS NULL OR artifact_bytes >= 0),
  status TEXT NOT NULL CHECK (status IN ('completed','failed','cancelled')),
  details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
  created_at TEXT NOT NULL,
  UNIQUE (run_id, step_name, attempt)
);

CREATE INDEX stage_telemetry_by_step
  ON stage_telemetry(step_name, status, created_at);

CREATE TABLE retrieval_records (
  retrieval_record_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  document_version_id TEXT NOT NULL REFERENCES document_versions(document_version_id),
  extraction_id TEXT NOT NULL REFERENCES extractions(extraction_id),
  record_kind TEXT NOT NULL CHECK (
    record_kind IN (
      'verified_claim','table_cell','study_attribute',
      'verified_summary','navigation_summary'
    )
  ),
  source_id TEXT NOT NULL,
  span_id TEXT REFERENCES evidence_spans(span_id),
  verification_status TEXT NOT NULL CHECK (
    verification_status IN ('verified','qualified','unverified')
  ),
  text_content TEXT NOT NULL CHECK (length(trim(text_content)) > 0),
  metadata_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata_json)),
  rank_weight REAL NOT NULL DEFAULT 1 CHECK (rank_weight > 0),
  status TEXT NOT NULL CHECK (status IN ('staged','active','inactive')),
  created_at TEXT NOT NULL,
  UNIQUE (run_id, record_kind, source_id)
);

CREATE INDEX retrieval_records_active
  ON retrieval_records(status, paper_id, record_kind, verification_status);

CREATE TABLE retrieval_refresh_queue (
  refresh_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL UNIQUE REFERENCES pipeline_runs(run_id),
  reason TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','running','completed','failed')),
  corpus_index_generation_id TEXT REFERENCES corpus_index_generations(
    corpus_index_generation_id
  ),
  error_message TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE INDEX retrieval_refresh_queue_status
  ON retrieval_refresh_queue(status, created_at);

CREATE TABLE citation_candidates (
  citation_candidate_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  from_paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  reference_id TEXT NOT NULL REFERENCES parsed_references(reference_id),
  matched_paper_id TEXT REFERENCES papers(paper_id),
  raw_text TEXT NOT NULL,
  doi TEXT,
  title TEXT,
  match_reason TEXT,
  status TEXT NOT NULL CHECK (
    status IN ('unresolved','matched','rejected','activated')
  ),
  created_at TEXT NOT NULL,
  UNIQUE (run_id, reference_id)
);

CREATE INDEX citation_candidates_by_match
  ON citation_candidates(status, matched_paper_id, from_paper_id);

CREATE TABLE answer_claim_feedback (
  feedback_id TEXT PRIMARY KEY,
  query_run_id TEXT NOT NULL REFERENCES query_runs(query_run_id),
  answer_claim_key TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK (
    verdict IN ('supported','partially_supported','unsupported')
  ),
  reason TEXT,
  submitted_by TEXT NOT NULL DEFAULT 'user',
  labels_version TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (query_run_id, answer_claim_key, labels_version)
);

CREATE INDEX answer_claim_feedback_by_verdict
  ON answer_claim_feedback(verdict, created_at);

CREATE TABLE evaluation_fixture_candidates (
  fixture_candidate_id TEXT PRIMARY KEY,
  source_kind TEXT NOT NULL CHECK (
    source_kind IN ('correction','answer_feedback','pattern_log')
  ),
  source_id TEXT NOT NULL,
  labels_version TEXT NOT NULL,
  fixture_json TEXT NOT NULL CHECK (json_valid(fixture_json)),
  status TEXT NOT NULL CHECK (
    status IN ('candidate','accepted','rejected','exported')
  ),
  created_at TEXT NOT NULL,
  UNIQUE (source_kind, source_id, labels_version)
);

CREATE INDEX evaluation_fixture_candidates_by_status
  ON evaluation_fixture_candidates(status, created_at);
