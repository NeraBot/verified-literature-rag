# Parser improvement roadmap

Parser changes are promoted sequentially. Each milestone receives a clean
four-paper benchmark on BERT, t-SNE, ResNet, and NLU; Adam is excluded unless
mathematical notation is the target. After the sequence is complete, all five
papers are rerun against the fixed parser-independent human gold.

| Milestone | Scope | Status |
|---|---|---|
| M0 | Frozen baseline, error taxonomy, and reproducible scoring manifests | Complete |
| M1 | Precision-preserving GROBID/Docling fusion | Complete |
| M2 | Region-value specialist routing | Complete |
| M3 | Cell-aware table reconciliation and validation | Complete; benchmarked |
| **M3.5** | **Existing-process utilization and GROBID TEI fidelity** | **Closed: implementation and development validation complete; unseen release validation pending human gold** |
| Post-M3.5 | Resilient ingestion, GPU execution, review-aware safety, and unified promotion gates | Closed as implemented and development-validated; review-router and unseen release promotion remain gated |
| M4 | Symbol- and notation-aware formula extraction improvements | Planned |

## M3.5 / Post-M3.5 closeout

The final closeout evidence is recorded in
`docs/m3-5-closeout-2026-07-25.md`.

The matched B4 CPU and hybrid profiles now produce identical canonical
decisions: 98.50% precision, 97.04% recall, 97.76% F1, 99.03% page accuracy,
29.63% strict exact content, and 91.85% coordinate accuracy. Hardware parity v2
passes 4/4 papers. The locked hybrid profile is 25.83% faster than the locked
portable CPU profile on the clean matched acquisition.

The final five-paper hybrid run completes 5/5 papers with 97.16% precision,
93.96% recall, 95.53% F1, 99.01% page accuracy, 39.01% strict exact content,
and 89.56% coordinate accuracy. It remains within the 8 GiB isolated process
budget and uses no fallback or degradation.

Strict parser gates pass. The full-set review router remains below its
operational promotion thresholds: 50.00% error capture and 5.03% unsafe escape.
This is carried into the next formula/review-routing work rather than being
hidden by the strong strict score.

A checksum-disjoint five-paper unseen source set and blank human annotation
workbook are frozen. Parser outputs are forbidden until its human gold is
complete. Release promotion therefore remains honestly pending at a human-only
validation gate.

## M3 benchmark result

M3 was scored on the fixed B4 development subset of `human-gold-v2`: BERT,
t-SNE, ResNet, and NLU, comprising 135 gold objects including 24 tables. The
canonical arm used `region-value-v2`, `table-cell-v2`, and
`cell-aware-fusion-v3`. All four parser pairs completed and no failed paper was
excluded.

| Metric | M2 | M3 | Absolute change |
|---|---:|---:|---:|
| Overall precision | 98.31% | 98.32% | +0.01 pp |
| Overall recall | 85.93% | 86.67% | +0.74 pp |
| Overall F1 | 91.70% | 92.13% | +0.43 pp |
| Page-level accuracy | 98.55% | 98.55% | 0.00 pp |
| Exact-content accuracy | 22.96% | 28.89% | +5.93 pp |
| Coordinate accuracy | 83.70% | 84.44% | +0.74 pp |
| Table precision | 100.00% | 100.00% | 0.00 pp |
| Table recall | 95.83% | 100.00% | +4.17 pp |
| Table F1 | 97.87% | 100.00% | +2.13 pp |
| Table exact-content accuracy | 62.50% | 95.83% | +33.33 pp |

The table exact-content gain is eight additional exact tables: 15/24 became
23/24. M3 recovered the only missed table, emitted no reviewed table false
positives, and introduced no inconsistent numeric replacement. The remaining
table content error is the malformed ResNet Table 3 transcription.

The combined four-paper wall time rose from 2,589.47 seconds to 2,916.94
seconds (+12.65%). Docling incremental time rose 12.75%, routed-page attempts
remained 41, and peak isolated job memory was effectively unchanged
(+0.002%). This is a development-set result: the same papers informed the M3
repairs, so the 100% table detection result is not an unseen generalization
claim.

M3 passes its table recovery, table content, non-regression, failure
transparency, and numeric-conflict gates. The portfolio-wide promotion gate
remains open because overall recall is 86.67%, below the 90% target. M3.5
targets that remaining recall and fidelity deficit without rolling back the M3
table policy.

## M3.5 — Existing-process utilization and GROBID TEI fidelity

M3.5 packages the full utilization audit: use more of the artifacts, structure,
measurements, checkpoints, and human feedback the system already produces
before adding another expensive parser or model. It is divided into independently
testable sub-stages so that a regression can be attributed to one change.

### Implementation status

The fidelity slice addresses the five content causes identified from the M3
exact-content error diagnosis:

1. **Richer GROBID TEI use (`tei-prose-fidelity-v1`).** Parse front matter,
   sentence boundaries, nested section paths, TEI identifiers, reference targets,
   notes, table spans/cell coordinates, equation labels/MathML, and figure labels.
   Persist document metadata, typed notes, chunk structure, and a per-document
   feature audit. Unanchored metadata remains non-evidentiary.
2. **Prose-preserving normalization.** Keep GROBID text as the immutable,
   authoritative parser projection and store NFKC, soft-hyphen, whitespace, and
   line-break dehyphenation repairs in a separate `normalized_text` field. A
   normalization match is diagnostic and can never change strict exact-content
   correctness.
3. **Formula fidelity (`formula-symbol-v2`).** Preserve source text, MathML, and
   equation labels; render MathML scripts, fractions, and roots into ordered
   comparison tokens; and compare delimiter structure and signed numbers in
   addition to symbols, operators, numbers, and superscript/subscript markers.
   Unmatched formulas remain unverified.
4. **Figure-content extraction (`figure-content-v1`).** Preserve GROBID and
   Docling internal figure/chart text labels, roles, and available coordinates
   separately from captions. These labels are inspectable content, not
   automatically verified numeric claims.
5. **Graded content diagnostics (`content-diagnostics-v1`).** In addition to
   strict exact-content accuracy, the scorer can report raw exact, normalized
   exact, token precision/recall/F1, and character accuracy when annotations
   provide gold and predicted transcriptions. Missed objects score zero and the
   graded measurements never replace strict correctness.

Development replay is now a first-class `parser-ab-replay` command. It verifies
the source TEI and Docling JSON checksums before passing those immutable
acquisitions through the current adapters and fusion policies. The first B4 M3.5
replay completed all four pairs with unchanged routed-page counts and unchanged
canonical table, formula, and figure membership. Replay timing covers only
adapter/fusion work and is never represented as end-to-end parser compute. A
clean acquisition and human-gold scoring remain required before this slice can
be promoted.

The rest of the utilization package is also implemented:

- extraction and verification cache entries are keyed by immutable source
  digests and complete runtime policy fingerprints; explicit retries invalidate
  the failed verification requests;
- PDF page signals, metadata aliases/version candidates, typed notes,
  references, algorithms, figures, formulas, and source-region rendering are
  carried across parser/PDF handoffs;
- sentence/cell coordinates, header context, units, signs, percent markers,
  comparison operators, and evidence-context relationships are preserved and
  checked deterministically;
- every production stage records wall/CPU time, peak memory, I/O, routed pages,
  artifact sizes, and the policy fingerprint. Historical measurements drive ETA
  estimates and an advisory routing-cost profile without weakening hard safety
  limits;
- activation creates provenance-bearing retrieval records for verified claims,
  table cells, attributes, deterministic verified summaries, and separately
  ranked unverified navigation summaries. It schedules an index refresh and
  records auditable citation candidates;
- saved answer claims accept supported, partially-supported, or unsupported
  feedback. Feedback and approved corrections become versioned evaluation
  fixture candidates and never silently alter runtime policy;
- the frozen five-paper corpus is explicitly labelled as a development split.
  The checked-in `docs/evaluation-manifests/m3-5-development-v1.json` and
  `parser-benchmark-validate` verify its checksums and require any future
  promotion manifest to be checksum-disjoint from development.

Implementation completion is not a promotion decision. The clean B4/five-paper
run, hidden retrieval-health checks, and a separately human-annotated unseen
promotion set remain evaluation deliverables.

## Post-M3.5 operational-quality package

The follow-on package implements five coupled improvements:

1. `table-cell-v3` and `review-aware-fusion-v4` split the omission veto into
   hard numeric/material-key loss and soft structure-only discrepancies. Hard
   loss falls back; soft risk can retain the cleaner specialist table and enters
   parser review.
2. `review-aware-quality-v1` keeps strict metrics unchanged and separately
   measures review capture, review precision, unsafe escapes, reviewer burden,
   usable-ingestion coverage, and post-review accuracy. Activation is explicitly
   verified-subset-with-review-quarantine.
3. Docling uses bounded page-segment checkpoints with atomic writes, checksums,
   retry reuse, pause/resume, and existing lease-expiry recovery.
4. `auto`, `cpu`, and `cuda` execution profiles record the resolved hardware and
   CPU fallback. `hardware-canonical-parity-v1` compares canonical selections,
   not hardware-dependent raw bytes.
5. `parser_milestone_benchmark_v1` combines strict quality, operational safety,
   reliability, compute, and hardware parity into one promotion report.

The implementation does not itself pass promotion. A deterministic replay will
measure the table-policy delta, followed by a clean CPU benchmark, an
accelerated benchmark where CUDA is available, failure-injection validation,
and unseen human-gold promotion testing.

### Persistent worker and matched CPU/hybrid benchmark

Docling now keeps one-page conversion geometry while batching those conversions
inside one isolated worker per paper. This preserves the object-recovery benefit
of one-page segmentation and amortizes model initialization. Worker batches are
independently checkpointed and isolated-batch recovery precedes single-page
recovery.

The clean B4 comparison completed 4/4 papers without retry, fallback,
degradation, or failure. CPU and hybrid (`cuda` layout/table plus `cpu` formula)
had identical human-gold scores: 98.43% precision, 92.59% recall, 95.42% F1,
98.55% page accuracy, 28.89% strict exact content, and 88.89% coordinate
accuracy. Hybrid reduced total wall time from 64m 53.22s to 45m 19.74s
(-30.14%) but peaked at 7.84 GiB, leaving only 167 MiB under the 8 GiB ceiling.

Payloads and scorer decisions were semantically identical. Byte-level canonical
selection hashes differed on three papers because CPU and CUDA emitted tiny
floating-point bounding-box differences, so strict artifact parity remains an
open gate even though tolerance-based quality parity passes. Full evidence is
recorded in `docs/persistent-worker-b4-2026-07-25.md`.

### M3.5a — Artifact replay and stage isolation

- Replay checksum-bound GROBID TEI and Docling JSON through adapter, fusion,
  extraction, and scoring changes without rerunning unchanged parser inference.
- Key reusable acquisitions by PDF checksum, parser/version/configuration, and
  routed pages.
- Require one clean end-to-end acquisition before promotion even when replay
  was used for development.
- Add a model-free artifact-replay regression slice to CI.

### M3.5b — GROBID TEI fidelity

- Extract title, authors, affiliations, abstract, and keywords from front
  matter as typed, source-anchored objects.
- Preserve sentence-level `<s>` boundaries and coordinates instead of
  flattening every paragraph into one chunk.
- Retain nested `<div>` section paths, stable TEI identifiers, and reading order.
- Preserve inline `<ref>` targets and citation-to-`<biblStruct>` links.
- Extract notes and footnotes with their page anchors and relationships.
- Retain richer bibliography fields, identifiers, and separately emitted raw
  citation text.
- Preserve table header roles, row/column spans, labels, and available cell
  coordinates without treating TEI structure as proof of numeric correctness.
- Record which TEI features were present, consumed, flattened, or omitted in
  each immutable parse bundle.

### M3.5c — Existing parser and PDF handoffs

- Use cheap pypdf/PyMuPDF page signals—text density, image coverage, rotation,
  dimensions, and scan likelihood—to inform routing before expensive specialist
  work.
- Reconcile parsed metadata with user metadata for aliases and probable-version
  detection without silently overwriting user input.
- Expose canonical captions, footnotes, references, algorithms, formulas,
  figures, and charts as typed downstream source candidates.
- Keep formulas ineligible for verified claims until M4 symbol/notation gates
  pass; M3.5 prepares the handoff but does not claim formula correctness.
- Use machine Markdown only as a non-authoritative reading-order and association
  cross-check.
- Populate or derive source-region images on demand from existing coordinates
  and the isolated PDF renderer rather than eagerly rendering every page.

### M3.5d — Deterministic evidence utilization

- Bind table values to caption, row headers, column headers, units, conditions,
  and qualifying footnotes.
- Make unit, comparison-operator, sign, and percent preservation explicit
  deterministic checks where the structured claim requires them.
- Use exact sentence or cell coordinates for evidence spans when available,
  instead of assigning the whole paragraph or table box.
- Populate evidence context relationships so supporting, qualifying,
  contradicting, and contextual spans are linked rather than stored as an
  unstructured list.
- Evaluate whether the M3 cell/text comparison measurements can act as
  conservative semantic vetoes; they must never allow an inconsistent numeric
  replacement.

### M3.5e — Checkpoints, versions, and telemetry

- Reuse extraction and verification checkpoints across runs only when source,
  model revision, prompt, schema, and policy hashes are identical.
- Version the actual prompt, chunking, routing, reconciliation, and evidence
  policies used by code; remove configuration labels that do not describe the
  runtime behavior.
- Persist production parser/model wall time, CPU time, peak memory, I/O,
  routed pages, and artifact sizes, not only benchmark measurements.
- Feed local stage telemetry into routing profiles and ETA estimates without
  weakening document-level safety limits.

### M3.5f — Activation and retrieval utilization

- Add dedicated retrieval records for verified claims, table cells with their
  headers, and verified study attributes.
- Use verified evidence to construct a deterministic retrieval summary; keep
  the model navigation summary clearly unverified.
- Preserve provenance and verification status in retrieval channels and rank a
  qualified claim below an otherwise equivalent verified claim.
- Stage or schedule corpus-index rebuilding after activation so newly active
  evidence cannot remain absent from corpus retrieval.
- Prepare citation relationships from parsed references for later linking,
  while leaving claim-level cross-paper relationship decisions auditable.

### M3.5g — Human feedback and evaluation reuse

- Convert recurring correction and pattern-log events into regression fixtures,
  benchmark slices, or explicit prompt/policy changes.
- Add supported/partially-supported/unsupported feedback for saved answer
  claims and use it only through versioned evaluation runs.
- Check in scorer/replay utilities and promotion manifests instead of relying
  on temporary scripts or automation instructions as the sole protocol.
- Use human-gold exact transcriptions for deterministic text, cell, order, and
  coordinate measurements wherever possible.
- Keep the current four papers as a development benchmark and create a separate
  unseen, checksum-frozen promotion set to measure generalization.

Raw parser artifacts remain immutable. M3.5 must not weaken the M3
numeric-conflict rules, silently replace Docling/GROBID alternatives, promote an
unverified projection to evidence authority, or allow cached results to survive
a relevant source/configuration change.

### M3.5 benchmark and promotion gates

- Implement and test each sub-stage separately. Run the standard four-paper
  parser benchmark without Adam after parser-facing sub-stages; use the relevant
  extraction, verification, retrieval, and golden harnesses for downstream
  sub-stages.
- Score against the same fixed human-gold-v2 objects and explicit reviewed
  false positives.
- Overall precision, recall, and F1 must each remain at least 90%.
- No promoted M3 overall metric may regress by more than one percentage point.
- Prose/metadata recall and exact-content accuracy must improve.
- Table metrics must not regress; TEI span/header handling must preserve the
  M3 numeric-conflict safeguards.
- Replay and clean-run decisions must agree when their acquisition keys match.
- No cached extraction or verification result may be reused across a changed
  source, model, prompt, schema, or policy hash.
- Retrieval changes must improve or preserve the hidden health-corpus recall
  and negative relevance controls.
- Human-feedback-derived rules must pass an unseen promotion set, not merely the
  corrected development example.
- Every new canonical object must retain an original-PDF page anchor. Unanchored
  metadata may be retained as document metadata but cannot become verified
  evidence until an anchoring policy exists.
- Report parser, extraction, verification, indexing, and retrieval compute
  separately. TEI fidelity itself should add negligible parser compute because
  it reuses the existing GROBID response.
- After all M3.5 sub-stages pass, run a clean five-paper end-to-end comparison
  before beginning M4.
