CREATE TABLE corpus_index_generations (
  corpus_index_generation_id TEXT PRIMARY KEY,
  backend TEXT NOT NULL,
  index_uri TEXT NOT NULL,
  embedding_model TEXT NOT NULL,
  embedding_dimension INTEGER NOT NULL CHECK (embedding_dimension > 0),
  config_version TEXT NOT NULL REFERENCES config_versions(config_version),
  status TEXT NOT NULL CHECK (status IN ('staged','active','abandoned','failed')),
  manifest_json TEXT NOT NULL,
  error_message TEXT,
  created_at TEXT NOT NULL,
  activated_at TEXT
);

CREATE UNIQUE INDEX one_active_corpus_index
ON corpus_index_generations(status) WHERE status = 'active';

CREATE INDEX corpus_index_generations_by_created
ON corpus_index_generations(created_at, corpus_index_generation_id);
