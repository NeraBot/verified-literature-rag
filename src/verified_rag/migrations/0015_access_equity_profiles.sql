CREATE TABLE local_model_profile_certifications (
  certification_id TEXT PRIMARY KEY,
  profile_id TEXT NOT NULL,
  model TEXT NOT NULL,
  artifact_digest TEXT NOT NULL,
  profile_manifest_json TEXT NOT NULL CHECK (json_valid(profile_manifest_json)),
  evaluation_report_json TEXT NOT NULL CHECK (json_valid(evaluation_report_json)),
  passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
  created_at TEXT NOT NULL,
  UNIQUE(profile_id, artifact_digest)
);

CREATE INDEX idx_local_model_profile_certifications_lookup
  ON local_model_profile_certifications(profile_id, model, passed, created_at);
