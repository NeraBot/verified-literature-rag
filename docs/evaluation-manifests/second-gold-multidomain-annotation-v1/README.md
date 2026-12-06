# Second Gold Multidomain Independent Annotation Package v1

Status: independent rounds in progress; not gold.

This package supports two sealed, independent extraction rounds over the four
PDFs frozen in
`../second-gold-multidomain-source-v1.json`, followed by human adjudication.
The original PDFs are the only annotation authority.

## Directory separation

- `codex-sealed/codex-round-v1.json` is Codex's completed independent round.
  Do not give this file to Claude before Claude's round is frozen.
- `claude-handoff/` is the complete directory to give Claude. It contains the
  instructions and a blank template but no Codex judgments.
- `human-adjudication/` is opened only after both independent round files are
  frozen and checksummed.

The application parser, Docling output, OCR output, retrieval index, prior
development gold, and the other annotator's decisions are forbidden inputs to
either independent round. Local PDF text extraction may be used only as a
drafting aid; every submitted transcription must be checked against the
rendered original PDF.

## Required object coverage

Each annotator independently identifies:

1. material scientific or technical claims, including methods, results,
   limitations, and conclusions;
2. every numbered main-text figure and its complete caption;
3. every numbered main-text table and its complete caption;
4. every numbered displayed equation or formula;
5. algorithms, code listings, and other canonical objects when present.

Annotators choose boundaries independently. They must not manufacture an
object merely to match another annotator.

## Exact-transcription policy

- Join physical line wraps and remove only layout-induced word-break hyphens.
- Preserve authored spelling, punctuation, capitalization, symbols, operators,
  signs, subscripts, superscripts, units, and apparent source errors.
- Do not silently repair grammar or typography.
- Exclude running headers, footers, and citation markers only when they are not
  part of the selected evidence span.
- Use `[illegible]` and explain uncertainty in `annotator_notes`; never guess.
- `caption_transcription` contains the entire caption after its label.
- `exact_transcription` for a claim is the verbatim source sentence or
  contiguous sentences supporting that claim.

## Freeze and adjudication sequence

1. Freeze and checksum Codex's round.
2. Give Claude only `claude-handoff/` and the four original PDFs.
3. Freeze and checksum Claude's returned round.
4. Populate the reconciliation CSV without changing either frozen round.
5. A human reviews every match, partial overlap, one-to-many relationship,
   conflict, and annotator-only item against the original PDF.
6. Create final gold in a new versioned file and record the two input hashes,
   adjudication artifact hash, object count, and human adjudicator.

The final human may accept, reject, correct, merge, or split candidate objects.
Neither independent round is gold by itself.
