CREATE TABLE evidence_navigation_metadata (
  evidence_object_id TEXT PRIMARY KEY
    REFERENCES evidence_objects(evidence_object_id) ON DELETE CASCADE,
  card_title TEXT NOT NULL CHECK (length(trim(card_title)) > 0),
  description TEXT,
  description_method TEXT NOT NULL DEFAULT 'omitted'
    CHECK (
      description_method IN (
        'omitted','deterministic','bounded_local_model','human'
      )
    ),
  answer_eligibility TEXT NOT NULL
    CHECK (
      answer_eligibility IN (
        'answer_eligible','context_only','bibliography',
        'excluded_fragment','needs_review'
      )
    ),
  eligibility_reason TEXT NOT NULL,
  duplicate_of_evidence_object_id TEXT
    REFERENCES evidence_objects(evidence_object_id),
  support_evidence_ids_json TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(support_evidence_ids_json)),
  validation_status TEXT NOT NULL DEFAULT 'deterministic_passed'
    CHECK (
      validation_status IN (
        'deterministic_passed','source_guard_passed',
        'needs_review','rejected'
      )
    ),
  policy_version TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE INDEX evidence_navigation_by_eligibility
  ON evidence_navigation_metadata(answer_eligibility, evidence_object_id);

CREATE INDEX evidence_navigation_by_duplicate
  ON evidence_navigation_metadata(duplicate_of_evidence_object_id);
