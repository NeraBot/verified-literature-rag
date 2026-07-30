ALTER TABLE extraction_unit_checkpoints
ADD COLUMN telemetry_json TEXT
CHECK (telemetry_json IS NULL OR json_valid(telemetry_json));
