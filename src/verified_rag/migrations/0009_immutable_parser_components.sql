CREATE TABLE parser_components (
  parser_component_id TEXT PRIMARY KEY,
  parse_id TEXT NOT NULL,
  document_version_id TEXT NOT NULL,
  component_role TEXT NOT NULL CHECK (
    component_role IN ('structure','layout','table','formula','ocr','render','markdown')
  ),
  parser_name TEXT NOT NULL,
  parser_version TEXT NOT NULL,
  config_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(config_json)),
  output_sha256 TEXT NOT NULL CHECK (length(output_sha256) = 64),
  status TEXT NOT NULL CHECK (status IN ('staged','verified','failed')),
  created_at TEXT NOT NULL,
  UNIQUE (parse_id, component_role, parser_name, parser_version),
  UNIQUE (parser_component_id, parse_id, document_version_id),
  FOREIGN KEY (parse_id, document_version_id)
    REFERENCES document_parses(parse_id, document_version_id)
);

CREATE INDEX parser_components_by_parse
  ON parser_components(parse_id, component_role, created_at);

CREATE TABLE source_regions (
  source_region_id TEXT PRIMARY KEY,
  parse_id TEXT NOT NULL,
  document_version_id TEXT NOT NULL,
  detector_component_id TEXT NOT NULL,
  region_kind TEXT NOT NULL CHECK (
    region_kind IN ('table','formula','figure','chart','caption','footnote')
  ),
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  page_start INTEGER NOT NULL CHECK (page_start > 0),
  page_end INTEGER NOT NULL CHECK (page_end >= page_start),
  bbox_json TEXT NOT NULL CHECK (json_valid(bbox_json)),
  coordinate_system TEXT NOT NULL DEFAULT 'pdf_units_top_left'
    CHECK (coordinate_system = 'pdf_units_top_left'),
  image_path TEXT,
  image_sha256 TEXT CHECK (image_sha256 IS NULL OR length(image_sha256) = 64),
  created_at TEXT NOT NULL,
  UNIQUE (detector_component_id, region_kind, ordinal),
  UNIQUE (source_region_id, parse_id, document_version_id),
  FOREIGN KEY (detector_component_id, parse_id, document_version_id)
    REFERENCES parser_components(parser_component_id, parse_id, document_version_id),
  FOREIGN KEY (parse_id, page_start)
    REFERENCES document_pages(parse_id, page_number)
);

CREATE INDEX source_regions_by_parse_page
  ON source_regions(parse_id, page_start, page_end, region_kind);

CREATE TABLE region_extractions (
  region_extraction_id TEXT PRIMARY KEY,
  source_region_id TEXT NOT NULL,
  parse_id TEXT NOT NULL,
  document_version_id TEXT NOT NULL,
  parser_component_id TEXT NOT NULL,
  structured_json TEXT NOT NULL CHECK (json_valid(structured_json)),
  display_text TEXT,
  content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
  confidence REAL CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
  extraction_status TEXT NOT NULL CHECK (
    extraction_status IN ('structured','partial','failed')
  ),
  created_at TEXT NOT NULL,
  UNIQUE (source_region_id, parser_component_id),
  UNIQUE (region_extraction_id, parse_id),
  FOREIGN KEY (source_region_id, parse_id, document_version_id)
    REFERENCES source_regions(source_region_id, parse_id, document_version_id),
  FOREIGN KEY (parser_component_id, parse_id, document_version_id)
    REFERENCES parser_components(parser_component_id, parse_id, document_version_id)
);

CREATE INDEX region_extractions_by_parse
  ON region_extractions(parse_id, extraction_status, created_at);

CREATE TABLE parser_reconciliations (
  reconciliation_id TEXT PRIMARY KEY,
  parse_id TEXT NOT NULL REFERENCES document_parses(parse_id),
  source_region_id TEXT REFERENCES source_regions(source_region_id),
  left_region_extraction_id TEXT NOT NULL,
  right_region_extraction_id TEXT NOT NULL,
  verdict TEXT NOT NULL CHECK (
    verdict IN ('exact','normalized_equivalent','material_conflict','insufficient')
  ),
  policy_version TEXT NOT NULL,
  details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
  decided_by TEXT NOT NULL CHECK (decided_by IN ('deterministic','human')),
  created_at TEXT NOT NULL,
  CHECK (left_region_extraction_id <> right_region_extraction_id),
  UNIQUE (left_region_extraction_id, right_region_extraction_id, policy_version),
  FOREIGN KEY (left_region_extraction_id, parse_id)
    REFERENCES region_extractions(region_extraction_id, parse_id),
  FOREIGN KEY (right_region_extraction_id, parse_id)
    REFERENCES region_extractions(region_extraction_id, parse_id)
);

CREATE TABLE evidence_equivalence_decisions (
  equivalence_id TEXT PRIMARY KEY,
  from_span_id TEXT NOT NULL REFERENCES evidence_spans(span_id),
  to_span_id TEXT NOT NULL REFERENCES evidence_spans(span_id),
  verdict TEXT NOT NULL CHECK (
    verdict IN ('exact','normalized_equivalent','material_change','ambiguous')
  ),
  carry_forward_allowed INTEGER NOT NULL CHECK (carry_forward_allowed IN (0,1)),
  policy_version TEXT NOT NULL,
  details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),
  decided_by TEXT NOT NULL CHECK (decided_by IN ('deterministic','human')),
  created_at TEXT NOT NULL,
  CHECK (from_span_id <> to_span_id),
  CHECK (
    carry_forward_allowed = 0 OR verdict IN ('exact','normalized_equivalent')
  ),
  UNIQUE (from_span_id, to_span_id, policy_version)
);

ALTER TABLE parsed_tables
  ADD COLUMN source_region_id TEXT REFERENCES source_regions(source_region_id);

ALTER TABLE parsed_tables
  ADD COLUMN structure_sha256 TEXT CHECK (
    structure_sha256 IS NULL OR length(structure_sha256) = 64
  );

ALTER TABLE parsed_tables
  ADD COLUMN reconciliation_status TEXT CHECK (
    reconciliation_status IS NULL OR reconciliation_status IN (
      'unreviewed','exact','normalized_equivalent','material_conflict','insufficient'
    )
  );

CREATE UNIQUE INDEX parsed_tables_one_source_region
  ON parsed_tables(source_region_id) WHERE source_region_id IS NOT NULL;

CREATE TRIGGER document_parses_preserve_immutable_source
BEFORE UPDATE OF
  paper_id, document_version_id, run_id, parser_name, parser_version,
  tei_path, tei_sha256, page_count, page_map_json
ON document_parses
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'immutable document parse fields cannot be changed');
END;

CREATE TRIGGER parser_components_preserve_immutable_output
BEFORE UPDATE OF
  parse_id, document_version_id, component_role, parser_name, parser_version,
  config_json, output_sha256, created_at
ON parser_components
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'immutable parser component output cannot be changed');
END;

CREATE TRIGGER source_regions_are_immutable
BEFORE UPDATE ON source_regions
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'source regions are immutable; create a new parse instead');
END;

CREATE TRIGGER region_extractions_are_immutable
BEFORE UPDATE ON region_extractions
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'region extractions are immutable; create a new parse instead');
END;

CREATE TRIGGER equivalence_decisions_are_immutable
BEFORE UPDATE ON evidence_equivalence_decisions
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'evidence equivalence decisions are immutable');
END;

CREATE TRIGGER parser_reconciliations_are_immutable
BEFORE UPDATE ON parser_reconciliations
FOR EACH ROW
BEGIN
  SELECT RAISE(ABORT, 'parser reconciliation decisions are immutable');
END;
