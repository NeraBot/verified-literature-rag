# Independent Claude Annotation Handoff

You are performing the second of two **sealed, independent** annotation rounds
for a scientific-document extraction gold set. Your output is a candidate
annotation round, not final gold. A human will adjudicate it against another
independent round after both are frozen.

## Inputs you may use

- The four original PDFs in
  `data/evaluations/source-papers/multidomain-gold-v1/`
- `../../second-gold-multidomain-source-v1.json`
- `claude-round-template-v1.json`

## Inputs you must not use

- Any Codex annotation, judgment, object ID, count, or summary
- Any parser, OCR, Docling, GROBID, application extraction, retrieval index, or
  model-generated gold
- Existing development gold or a prior adjudication
- Any attempt to infer what the other annotator probably selected

If a forbidden input is accidentally exposed, stop and report the exposure
instead of continuing a supposedly independent round.

## Task

Read every page of every PDF and independently identify:

1. material claims (`method`, `result`, `limitation`, `conclusion`, or
   `background`);
2. every numbered main-text figure and its complete caption;
3. every numbered main-text table and its complete caption;
4. every numbered displayed equation or formula;
5. any canonical algorithm or code-listing object.

For every claim, provide a concise `normalized_claim` and a visually verified
`exact_transcription` containing the verbatim supporting sentence or contiguous
sentences. For every figure, chart, or table, provide the complete verbatim
`caption_transcription`. For equations and structured objects, transcribe all
meaningful symbols, operators, labels, and values.

Choose boundaries and item IDs independently. Use IDs beginning with
`claude-`. Do not try to match another round's expected granularity or count.

## Transcription rules

- Join physical line wraps; remove only line-wrap hyphenation.
- Preserve authored spelling, punctuation, capitalization, symbols,
  subscripts, superscripts, signs, units, and apparent source errors.
- Do not silently correct the paper.
- Use `[illegible]` plus an explanation rather than guessing.
- Citation markers may be omitted when they are not semantically part of the
  selected claim; record that omission in `annotator_notes`.
- Check every submitted transcription visually against the rendered PDF, even
  if local text extraction was used as a drafting aid.

## Return

Fill `claude-round-template-v1.json`, set `status` to
`complete_pending_human_adjudication`, add a UTC `completed_at`, and return it
as `claude-round-v1.json`. Do not alter the source manifest or any PDF.

Before returning, verify:

- every source SHA-256 matches the manifest;
- every item ID is unique and begins with `claude-`;
- every claim has nonempty `normalized_claim` and `exact_transcription`;
- every figure/table/chart has a complete nonempty
  `caption_transcription`;
- every page number is within the paper's page count;
- no final-gold or cross-annotator decision is asserted.
