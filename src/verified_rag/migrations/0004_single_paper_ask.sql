ALTER TABLE query_runs
  ADD COLUMN paper_id TEXT REFERENCES papers(paper_id);

ALTER TABLE query_runs
  ADD COLUMN document_version_id TEXT REFERENCES document_versions(document_version_id);

ALTER TABLE query_runs
  ADD COLUMN extraction_id TEXT REFERENCES extractions(extraction_id);

ALTER TABLE query_runs
  ADD COLUMN retrieval_json TEXT CHECK (retrieval_json IS NULL OR json_valid(retrieval_json));

ALTER TABLE query_runs
  ADD COLUMN abstained INTEGER NOT NULL DEFAULT 0 CHECK (abstained IN (0,1));

ALTER TABLE query_runs
  ADD COLUMN abstention_reason TEXT;

ALTER TABLE answer_claims
  ADD COLUMN statement_text TEXT;

CREATE INDEX query_runs_by_paper_created
  ON query_runs(paper_id, created_at);

CREATE TRIGGER query_run_active_source_insert
BEFORE INSERT ON query_runs
FOR EACH ROW
WHEN NEW.paper_id IS NOT NULL AND NOT EXISTS (
  SELECT 1
  FROM papers p
  JOIN extractions e ON e.extraction_id = NEW.extraction_id
  WHERE p.paper_id = NEW.paper_id
    AND p.status = 'active'
    AND p.active_run_id = e.run_id
    AND e.paper_id = NEW.paper_id
    AND e.document_version_id = NEW.document_version_id
    AND e.is_current = 1
)
BEGIN
  SELECT RAISE(ABORT, 'query run must bind to the current active paper extraction');
END;
