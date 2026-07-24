ALTER TABLE document_parses
  ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'
  CHECK (json_valid(metadata_json));

ALTER TABLE document_chunks
  ADD COLUMN normalized_text TEXT;

ALTER TABLE document_chunks
  ADD COLUMN structure_json TEXT NOT NULL DEFAULT '{}'
  CHECK (json_valid(structure_json));

CREATE TABLE document_notes (
  note_id TEXT PRIMARY KEY,
  parse_id TEXT NOT NULL REFERENCES document_parses(parse_id),
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  note_kind TEXT NOT NULL CHECK (note_kind IN ('footnote','note')),
  text_content TEXT NOT NULL CHECK (length(trim(text_content)) > 0),
  normalized_text TEXT NOT NULL CHECK (length(trim(normalized_text)) > 0),
  page_start INTEGER CHECK (page_start IS NULL OR page_start > 0),
  page_end INTEGER CHECK (
    page_end IS NULL OR (
      page_start IS NOT NULL AND page_end >= page_start
    )
  ),
  bbox_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(bbox_json)),
  structure_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(structure_json)),
  created_at TEXT NOT NULL,
  UNIQUE (parse_id, ordinal)
);

CREATE INDEX document_notes_by_parse_page
  ON document_notes(parse_id, page_start, page_end);

CREATE TRIGGER document_parses_preserve_tei_metadata
BEFORE UPDATE OF metadata_json
ON document_parses
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'immutable document parse metadata cannot be changed');
END;

CREATE TRIGGER document_chunks_preserve_tei_structure
BEFORE UPDATE OF normalized_text, structure_json
ON document_chunks
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'immutable document chunk structure cannot be changed');
END;

CREATE TRIGGER document_notes_are_immutable
BEFORE UPDATE ON document_notes
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'document notes are immutable; create a new parse instead');
END;
