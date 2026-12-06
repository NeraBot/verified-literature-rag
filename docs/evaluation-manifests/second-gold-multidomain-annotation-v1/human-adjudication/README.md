# Human Adjudication Instructions

Open this directory only after both independent rounds are frozen and
checksummed.

Use `adjudication-template.csv` to record relationships and decisions. One row
may represent a one-to-one mapping, an annotator-only object, or one edge in a
one-to-many relationship. Do not edit either frozen annotation file.

Allowed `relationship` values:

- `one_to_one`
- `codex_one_to_many`
- `claude_one_to_many`
- `partial_overlap`
- `codex_only`
- `claude_only`
- `conflict`

Allowed `human_decision` values:

- `accept_codex`
- `accept_claude`
- `accept_both_distinct`
- `correct`
- `merge`
- `split`
- `reject_both`

Every row requires a PDF page, a concise rationale, and the adjudicator's
initials. Every changed transcription must be rechecked against the original
PDF. Parser output remains forbidden until final gold and its checksum are
frozen.
