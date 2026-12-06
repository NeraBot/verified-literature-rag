# Claude Independent MR-FLOUR Round

Annotate only `robotics-mr-flour-2025.pdf` using the blank JSON template in
this directory. Do not request or inspect Codex's round, parser output,
Docling/OCR output, retrieval indexes, prior gold, or the reconciliation
workbook.

The original PDF is the sole authority. You may use local PDF text extraction
only as a draft, but visually verify every item against rendered pages.

Independently identify:

1. material method, result, limitation, and conclusion claims;
2. every numbered main-text figure and its complete caption;
3. every numbered main-text table and its complete caption and cell content;
4. every numbered displayed equation;
5. both algorithms, including title, inputs/data, outputs/results, and steps.

Join physical line wraps and remove only layout-induced word-break hyphens.
Preserve authored spelling, punctuation, capitalization, symbols, operators,
signs, indices, units, and apparent source errors. Use `[illegible]` rather
than guessing. Choose boundaries independently and do not manufacture an
object to match another annotator.

Return a completed JSON named `claude-round-mr-flour-v1.json`. The PDF is
copyright-restricted and must remain local; do not upload or redistribute it.
