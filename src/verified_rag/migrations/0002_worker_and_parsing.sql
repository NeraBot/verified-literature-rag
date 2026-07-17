CREATE TABLE pipeline_run_events (
  event_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  event_type TEXT NOT NULL CHECK (
    event_type IN (
      'claimed','lease_renewed','lease_expired','requeued','step_started',
      'step_completed','step_failed','paused','cancelled'
    )
  ),
  from_status TEXT,
  to_status TEXT,
  details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
  created_at TEXT NOT NULL
);

CREATE INDEX pipeline_run_events_by_run
  ON pipeline_run_events(run_id, created_at);

CREATE TABLE document_parses (
  parse_id TEXT PRIMARY KEY,
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  document_version_id TEXT NOT NULL,
  run_id TEXT NOT NULL UNIQUE,
  parser_name TEXT NOT NULL,
  parser_version TEXT NOT NULL,
  tei_path TEXT NOT NULL UNIQUE,
  tei_sha256 TEXT NOT NULL CHECK (length(tei_sha256) = 64),
  page_count INTEGER NOT NULL CHECK (page_count > 0),
  page_map_json TEXT NOT NULL CHECK (json_valid(page_map_json)),
  status TEXT NOT NULL DEFAULT 'staged'
    CHECK (status IN ('staged','active','failed','superseded')),
  created_at TEXT NOT NULL,
  verified_at TEXT,
  UNIQUE (parse_id, document_version_id),
  FOREIGN KEY (run_id, paper_id, document_version_id)
    REFERENCES pipeline_runs(run_id, paper_id, document_version_id)
);

CREATE INDEX document_parses_by_document
  ON document_parses(document_version_id, created_at);

CREATE TABLE document_pages (
  parse_id TEXT NOT NULL,
  document_version_id TEXT NOT NULL,
  page_number INTEGER NOT NULL CHECK (page_number > 0),
  width REAL NOT NULL CHECK (width > 0),
  height REAL NOT NULL CHECK (height > 0),
  anchored_chunk_count INTEGER NOT NULL DEFAULT 0 CHECK (anchored_chunk_count >= 0),
  render_path TEXT,
  created_at TEXT NOT NULL,
  PRIMARY KEY (parse_id, page_number),
  FOREIGN KEY (parse_id, document_version_id)
    REFERENCES document_parses(parse_id, document_version_id)
);

CREATE TABLE document_chunks (
  chunk_id TEXT PRIMARY KEY,
  parse_id TEXT NOT NULL,
  run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
  paper_id TEXT NOT NULL REFERENCES papers(paper_id),
  document_version_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  section TEXT,
  text_content TEXT NOT NULL CHECK (length(trim(text_content)) > 0),
  page_start INTEGER NOT NULL CHECK (page_start > 0),
  page_end INTEGER NOT NULL CHECK (page_end >= page_start),
  char_start INTEGER NOT NULL CHECK (char_start >= 0),
  char_end INTEGER NOT NULL CHECK (char_end >= char_start),
  bbox_json TEXT NOT NULL CHECK (json_valid(bbox_json)),
  source_kind TEXT NOT NULL CHECK (source_kind IN ('text','ocr')),
  created_at TEXT NOT NULL,
  UNIQUE (parse_id, ordinal),
  FOREIGN KEY (parse_id, document_version_id)
    REFERENCES document_parses(parse_id, document_version_id),
  FOREIGN KEY (run_id, paper_id, document_version_id)
    REFERENCES pipeline_runs(run_id, paper_id, document_version_id)
);

CREATE INDEX document_chunks_by_parse_page
  ON document_chunks(parse_id, page_start, page_end);

CREATE TABLE parsed_tables (
  table_id TEXT PRIMARY KEY,
  parse_id TEXT NOT NULL,
  document_version_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  page_start INTEGER NOT NULL CHECK (page_start > 0),
  page_end INTEGER NOT NULL CHECK (page_end >= page_start),
  bbox_json TEXT NOT NULL CHECK (json_valid(bbox_json)),
  caption TEXT,
  linearized_text TEXT,
  cells_json TEXT CHECK (cells_json IS NULL OR json_valid(cells_json)),
  extraction_status TEXT NOT NULL DEFAULT 'located'
    CHECK (extraction_status IN ('located','structured','failed')),
  created_at TEXT NOT NULL,
  UNIQUE (parse_id, ordinal),
  FOREIGN KEY (parse_id, document_version_id)
    REFERENCES document_parses(parse_id, document_version_id)
);

CREATE TABLE parsed_references (
  reference_id TEXT PRIMARY KEY,
  parse_id TEXT NOT NULL REFERENCES document_parses(parse_id),
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  raw_text TEXT NOT NULL,
  title TEXT,
  doi TEXT,
  authors_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(authors_json)),
  year INTEGER CHECK (year IS NULL OR year BETWEEN 1000 AND 9999),
  bbox_json TEXT CHECK (bbox_json IS NULL OR json_valid(bbox_json)),
  created_at TEXT NOT NULL,
  UNIQUE (parse_id, ordinal)
);

ALTER TABLE extractions
  ADD COLUMN parse_id TEXT REFERENCES document_parses(parse_id);

ALTER TABLE evidence_spans
  ADD COLUMN parse_id TEXT REFERENCES document_parses(parse_id);

CREATE TRIGGER extractions_require_parse_insert
BEFORE INSERT ON extractions
FOR EACH ROW
WHEN NEW.parse_id IS NULL
BEGIN
  SELECT RAISE(ABORT, 'new extractions must identify an immutable document parse');
END;

CREATE TRIGGER extractions_parse_matches_document_insert
BEFORE INSERT ON extractions
FOR EACH ROW
WHEN (
  SELECT document_version_id FROM document_parses WHERE parse_id = NEW.parse_id
) <> NEW.document_version_id
BEGIN
  SELECT RAISE(ABORT, 'extraction parse must match its document version');
END;

CREATE TRIGGER evidence_spans_require_parse_insert
BEFORE INSERT ON evidence_spans
FOR EACH ROW
WHEN NEW.parse_id IS NULL
BEGIN
  SELECT RAISE(ABORT, 'new evidence spans must identify an immutable document parse');
END;

CREATE TRIGGER evidence_span_parse_matches_document_insert
BEFORE INSERT ON evidence_spans
FOR EACH ROW
WHEN (
  SELECT document_version_id FROM document_parses WHERE parse_id = NEW.parse_id
) <> NEW.document_version_id
BEGIN
  SELECT RAISE(ABORT, 'evidence span parse must match its document version');
END;

DROP TRIGGER claim_evidence_same_document_insert;
DROP TRIGGER claim_evidence_same_document_update;

CREATE TRIGGER claim_evidence_same_source_insert
BEFORE INSERT ON claim_evidence
FOR EACH ROW
WHEN EXISTS (
  SELECT 1
  FROM claims c
  JOIN extractions e ON e.extraction_id = c.extraction_id
  JOIN evidence_spans s ON s.span_id = NEW.span_id
  WHERE c.claim_id = NEW.claim_id
    AND (e.document_version_id <> s.document_version_id OR e.parse_id <> s.parse_id)
)
BEGIN
  SELECT RAISE(ABORT, 'claim evidence must use the claim extraction parse');
END;

CREATE TRIGGER claim_evidence_same_source_update
BEFORE UPDATE OF claim_id, span_id ON claim_evidence
FOR EACH ROW
WHEN EXISTS (
  SELECT 1
  FROM claims c
  JOIN extractions e ON e.extraction_id = c.extraction_id
  JOIN evidence_spans s ON s.span_id = NEW.span_id
  WHERE c.claim_id = NEW.claim_id
    AND (e.document_version_id <> s.document_version_id OR e.parse_id <> s.parse_id)
)
BEGIN
  SELECT RAISE(ABORT, 'claim evidence must use the claim extraction parse');
END;

DROP TRIGGER study_attribute_same_document_insert;
DROP TRIGGER study_attribute_same_document_update;

CREATE TRIGGER study_attribute_same_source_insert
BEFORE INSERT ON study_attributes
FOR EACH ROW
WHEN NEW.span_id IS NOT NULL AND EXISTS (
  SELECT 1
  FROM extractions e
  JOIN evidence_spans s ON s.span_id = NEW.span_id
  WHERE e.extraction_id = NEW.extraction_id
    AND (e.document_version_id <> s.document_version_id OR e.parse_id <> s.parse_id)
)
BEGIN
  SELECT RAISE(ABORT, 'study attribute evidence must use the extraction parse');
END;

CREATE TRIGGER study_attribute_same_source_update
BEFORE UPDATE OF extraction_id, span_id ON study_attributes
FOR EACH ROW
WHEN NEW.span_id IS NOT NULL AND EXISTS (
  SELECT 1
  FROM extractions e
  JOIN evidence_spans s ON s.span_id = NEW.span_id
  WHERE e.extraction_id = NEW.extraction_id
    AND (e.document_version_id <> s.document_version_id OR e.parse_id <> s.parse_id)
)
BEGIN
  SELECT RAISE(ABORT, 'study attribute evidence must use the extraction parse');
END;

