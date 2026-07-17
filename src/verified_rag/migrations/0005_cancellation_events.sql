ALTER TABLE pipeline_run_events RENAME TO pipeline_run_events_v4;

CREATE TABLE pipeline_run_events (
  event_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  event_type TEXT NOT NULL CHECK (
    event_type IN (
      'claimed','lease_renewed','lease_expired','requeued','step_started',
      'step_completed','step_failed','paused','cancel_requested','cancelled'
    )
  ),
  from_status TEXT,
  to_status TEXT,
  details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
  created_at TEXT NOT NULL
);

INSERT INTO pipeline_run_events (
  event_id, run_id, event_type, from_status, to_status, details_json, created_at
)
SELECT event_id, run_id, event_type, from_status, to_status, details_json, created_at
FROM pipeline_run_events_v4;

DROP TABLE pipeline_run_events_v4;

CREATE INDEX pipeline_run_events_by_run
  ON pipeline_run_events(run_id, created_at);
