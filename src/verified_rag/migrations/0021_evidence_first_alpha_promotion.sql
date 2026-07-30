CREATE TABLE evidence_first_alpha_certifications (
  certification_id TEXT PRIMARY KEY,
  policy_version TEXT NOT NULL,
  report_sha256 TEXT NOT NULL UNIQUE
    CHECK (length(report_sha256) = 64),
  report_json TEXT NOT NULL CHECK (json_valid(report_json)),
  passed INTEGER NOT NULL CHECK (passed IN (0,1)),
  created_at TEXT NOT NULL
);

CREATE TABLE evidence_first_alpha_profile_observations (
  certification_id TEXT NOT NULL
    REFERENCES evidence_first_alpha_certifications(certification_id),
  profile_id TEXT NOT NULL,
  model TEXT NOT NULL,
  artifact_digest TEXT NOT NULL,
  observation_json TEXT NOT NULL CHECK (json_valid(observation_json)),
  PRIMARY KEY (certification_id, profile_id)
);

CREATE INDEX evidence_first_alpha_profile_lookup
  ON evidence_first_alpha_profile_observations(
    profile_id, model, artifact_digest, certification_id
  );
