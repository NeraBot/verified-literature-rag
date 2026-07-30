CREATE TABLE phase2_evaluation_runs (
  phase2_evaluation_run_id TEXT PRIMARY KEY,
  suite_id TEXT NOT NULL,
  labels_version TEXT NOT NULL,
  split TEXT NOT NULL CHECK (split IN ('development','promotion')),
  parser_validation_status TEXT NOT NULL CHECK (
    parser_validation_status IN ('pending','passed','failed')
  ),
  suite_sha256 TEXT NOT NULL,
  observations_sha256 TEXT NOT NULL,
  report_sha256 TEXT NOT NULL,
  suite_json TEXT NOT NULL CHECK (json_valid(suite_json)),
  observations_json TEXT NOT NULL CHECK (json_valid(observations_json)),
  report_json TEXT NOT NULL CHECK (json_valid(report_json)),
  status TEXT NOT NULL CHECK (status IN ('passed','failed')),
  alpha_eligible INTEGER NOT NULL CHECK (alpha_eligible IN (0,1)),
  production_promotion_eligible INTEGER NOT NULL CHECK (
    production_promotion_eligible IN (0,1)
  ),
  created_at TEXT NOT NULL,
  finished_at TEXT NOT NULL
);

CREATE INDEX phase2_evaluation_runs_by_finished
ON phase2_evaluation_runs(finished_at, phase2_evaluation_run_id);

CREATE TRIGGER phase2_evaluation_runs_immutable_update
BEFORE UPDATE ON phase2_evaluation_runs
BEGIN
  SELECT RAISE(ABORT, 'phase2 evaluation history is immutable');
END;

CREATE TRIGGER phase2_evaluation_runs_immutable_delete
BEFORE DELETE ON phase2_evaluation_runs
BEGIN
  SELECT RAISE(ABORT, 'phase2 evaluation history is immutable');
END;
