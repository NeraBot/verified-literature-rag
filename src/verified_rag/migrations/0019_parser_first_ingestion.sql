ALTER TABLE extractions
ADD COLUMN extraction_mode TEXT NOT NULL DEFAULT 'semantic_enrichment'
CHECK (extraction_mode IN ('parser_grounded', 'semantic_enrichment'));
