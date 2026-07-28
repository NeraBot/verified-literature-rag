CREATE TABLE answer_review_runs (
  answer_review_run_id TEXT PRIMARY KEY,
  query_run_id TEXT NOT NULL REFERENCES query_runs(query_run_id),
  policy_version TEXT NOT NULL,
  status TEXT NOT NULL CHECK (
    status IN ('passed','needs_review','blocked')
  ),
  source_final_answer_manifest_sha256 TEXT NOT NULL,
  source_ledger_manifest_sha256 TEXT,
  issue_count INTEGER NOT NULL CHECK (issue_count >= 0),
  review_manifest_json TEXT NOT NULL CHECK (json_valid(review_manifest_json)),
  created_at TEXT NOT NULL
);

CREATE INDEX answer_review_runs_by_query
  ON answer_review_runs(query_run_id, created_at);

CREATE TABLE answer_statement_reviews (
  answer_review_run_id TEXT NOT NULL
    REFERENCES answer_review_runs(answer_review_run_id),
  answer_claim_key TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK (
    verdict IN ('supported','needs_review','blocked')
  ),
  issue_codes_json TEXT NOT NULL CHECK (json_valid(issue_codes_json)),
  statement_snapshot_json TEXT NOT NULL CHECK (json_valid(statement_snapshot_json)),
  created_at TEXT NOT NULL,
  PRIMARY KEY (answer_review_run_id, answer_claim_key)
);

CREATE TABLE answer_revisions (
  answer_revision_id TEXT PRIMARY KEY,
  query_run_id TEXT NOT NULL REFERENCES query_runs(query_run_id),
  answer_review_run_id TEXT NOT NULL
    REFERENCES answer_review_runs(answer_review_run_id),
  parent_answer_revision_id TEXT REFERENCES answer_revisions(answer_revision_id),
  status TEXT NOT NULL CHECK (status IN ('accepted')),
  source_final_answer_manifest_sha256 TEXT NOT NULL,
  source_ledger_manifest_sha256 TEXT,
  answer_text TEXT NOT NULL,
  answer_json TEXT NOT NULL CHECK (json_valid(answer_json)),
  revision_manifest_json TEXT NOT NULL CHECK (json_valid(revision_manifest_json)),
  reason TEXT NOT NULL,
  accepted_by TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX answer_revisions_by_query
  ON answer_revisions(query_run_id, created_at);

CREATE TRIGGER answer_review_runs_immutable_update
BEFORE UPDATE ON answer_review_runs
BEGIN
  SELECT RAISE(ABORT, 'answer review history is immutable');
END;

CREATE TRIGGER answer_review_runs_immutable_delete
BEFORE DELETE ON answer_review_runs
BEGIN
  SELECT RAISE(ABORT, 'answer review history is immutable');
END;

CREATE TRIGGER answer_statement_reviews_immutable_update
BEFORE UPDATE ON answer_statement_reviews
BEGIN
  SELECT RAISE(ABORT, 'answer statement review history is immutable');
END;

CREATE TRIGGER answer_statement_reviews_immutable_delete
BEFORE DELETE ON answer_statement_reviews
BEGIN
  SELECT RAISE(ABORT, 'answer statement review history is immutable');
END;

CREATE TRIGGER answer_revisions_immutable_update
BEFORE UPDATE ON answer_revisions
BEGIN
  SELECT RAISE(ABORT, 'answer revision history is immutable');
END;

CREATE TRIGGER answer_revisions_immutable_delete
BEFORE DELETE ON answer_revisions
BEGIN
  SELECT RAISE(ABORT, 'answer revision history is immutable');
END;
