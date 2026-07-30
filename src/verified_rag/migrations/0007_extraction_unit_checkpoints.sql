CREATE TABLE extraction_unit_checkpoints (
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  unit_key TEXT NOT NULL,
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  section TEXT,
  source_ids_json TEXT NOT NULL CHECK (json_valid(source_ids_json)),
  source_digest TEXT NOT NULL CHECK (length(source_digest) = 64),
  status TEXT NOT NULL CHECK (status IN ('pending','running','completed','failed')),
  attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
  payload_json TEXT CHECK (payload_json IS NULL OR json_valid(payload_json)),
  error_code TEXT,
  error_message TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  PRIMARY KEY (run_id, unit_key),
  UNIQUE (run_id, ordinal)
);

CREATE INDEX extraction_units_by_run_status
ON extraction_unit_checkpoints(run_id, status, ordinal);
