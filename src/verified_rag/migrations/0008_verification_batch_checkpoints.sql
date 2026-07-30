CREATE TABLE verification_batch_checkpoints (
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  batch_key TEXT NOT NULL,
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  target_ids_json TEXT NOT NULL CHECK (json_valid(target_ids_json)),
  status TEXT NOT NULL CHECK (status IN ('pending','running','completed','failed')),
  attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
  decisions_json TEXT CHECK (decisions_json IS NULL OR json_valid(decisions_json)),
  error_code TEXT,
  error_message TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  PRIMARY KEY (run_id, batch_key),
  UNIQUE (run_id, ordinal)
);

CREATE INDEX verification_batches_by_run_status
ON verification_batch_checkpoints(run_id, status, ordinal);
