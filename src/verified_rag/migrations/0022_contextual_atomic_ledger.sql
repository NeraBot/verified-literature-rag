ALTER TABLE source_summary_statements
  ADD COLUMN summary_mode TEXT NOT NULL DEFAULT 'source_excerpt'
  CHECK (summary_mode IN ('contextual_paraphrase','source_excerpt'));

ALTER TABLE source_summary_citations
  ADD COLUMN supporting_quote TEXT;

CREATE INDEX source_summary_statements_by_mode
  ON source_summary_statements(summary_mode, query_run_id);
