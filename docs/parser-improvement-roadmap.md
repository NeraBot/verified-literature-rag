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
| M4.0 | Object-linked, multidimensional review routing | Complete on development replay |
| M4.1 | Calibrated detection/system review router and honest operational gates | Complete on development replay; unseen validation pending |
| M4.2 | Canonical GROBID prose/metadata identities and coordinate review routing | Complete on development replay and clean CPU/hybrid confirmation; unseen validation pending |
| M4.3 | Conservative inline/compound formula recovery | Development-validated: B4 CPU/hybrid replay and clean five-paper hybrid confirmation complete; unseen validation pending |
| M4.4 | Formula precision guard, split/merge relationships, and payload fidelity | Development-validated: final replay and clean five-paper CPU/hybrid parity complete; unseen validation pending |
| M4.5 | Conservative formula boundary repair and transcription fidelity | Development-validated: scored replay and clean five-paper CPU/hybrid parity complete; unseen validation pending |
| M4 | Symbol- and notation-aware formula extraction improvements | Paused at development-validated M4.5; resume after unseen human-gold adjudication |

## M4.0 review-routing increment

Review routing is the first M4 increment because formula extraction and safe
formula review need the same canonical-object alignment, symbol-risk, and
split/merge evidence.

The first implementation replaces broad kind-plus-page matching with exact
canonical prediction links. A page alert may route an undetected gold object
only when it explicitly represents a missing-object search; an
object-specific warning cannot mark every formula on the same page for review.
Scorer annotations may record optional `predicted_object_keys` on judgements
and reviewed false positives. Those links bind human judgements to predictions
without changing or reconstructing the frozen human gold.

Routing and evaluation are separated into four dimensions:

1. object detection, including missing and extra objects;
2. content fidelity, including table omissions and formula symbol conflicts;
3. coordinate fidelity, including low-overlap aligned regions; and
4. system integrity, including failed or degraded specialist attempts.

`review-aware-quality-v2` retains the detection-only score for historical
comparison and adds a combined risk score, per-dimension scores, and
review-task metrics. Object burden and actual review-task burden are reported
separately. Strict correctness is never changed by entering review.

Formula review severity now uses independent semantic signals. Sign, numeric,
or operator conflicts are critical; substantive unaligned formulas and
equation-labelled disagreements are high priority; weaker ambiguity remains
medium. Exact and normalized-equivalent formulas do not enter the queue merely
because they were emitted. Table and figure conflicts carry canonical target
scope and source boxes, while caption/math signals with no specialist object
produce explicit missing-object page tasks.

Development validation proceeds in two stages: checksum-matched artifact replay
for routing/scoring changes, followed by one clean portable-CPU/accelerated-
hybrid confirmation only after the router meets its development gates. Unseen
release promotion remains pending the separately human-annotated corpus.

The first exact-link replay is complete. All 95 canonical-object links were
adjudicated into a separate scorer-annotation copy, including five links to
already-reviewed false positives; the promoted human gold was not edited.
The remaining link queue is empty. Detection-only routing now captures 56.25%
of strict detection errors at 8.02% object burden and 4.07% unsafe escape.
Across all four risk dimensions it captures 44.62% of errors at 18.35%
risk-row burden and 15.86% unsafe escape. The implementation therefore remains
in calibration: coordinate-risk signals and additional selective content-risk
signals are required, while zero-yield page/soft-table groups should be
suppressed. The evidence and failed gates are frozen in
`docs/m4-review-routing-replay-2026-07-26.md`.

## M4.1 router calibration

M4.1 separates the active human queue from telemetry, adds GROBID-versus-
specialist coverage-gap signals, and adds split/merge ambiguity searches for
formula and visual regions. Its checksum-matched development replay captures
16/16 strict detection errors at 11.76% object burden, 72.73% review
precision, and zero unsafe escapes. The corrected milestone contract applies
operational promotion gates to detection and parser-system integrity; the
all-dimension risk score and a deduplicated review-unit score remain strict
diagnostics.

This does not solve content or coordinate fidelity. The all-dimension
diagnostic captures 65/130 errors, and none of the 19 coordinate rows has a
coordinate-specific route. Canonical GROBID prose/metadata links and
coordinate-consistency routing are the next alignment increment. Full evidence
and the accounting rationale are frozen in
`docs/m4-1-review-router-calibration-2026-07-26.md`.

## M4.2 coordinate review routing

M4.2 gives GROBID prose and front-matter metadata stable canonical review
identities, hashes their content and source anchors for replay audits, and
groups related signals with deterministic page/region batch keys. Production
and benchmark paths now share the same coordinate-risk generator. The parser
review API exposes the resulting batches without hiding their constituent
reason-coded items.

The active policy routes metadata fields that lack dedicated field-level
anchors, first-page prose that crosses a page boundary, and footnote-adjacent
same-section spans that cross a page boundary. Ordinary later-page prose
continuations remain telemetry rather than reviewer work.

On the checksum-matched five-paper development replay, the new signals capture
all 8/8 previously un-routed detected prose-coordinate failures. They create
11 linked coordinate review tasks: 8 capture real errors and 3 are reviewed
false alarms, for 72.73% coordinate-task precision. One additional active BERT
span has no corresponding object in the sparse human-gold scope and remains
explicitly unlinked rather than being assigned to the wrong gold object.

The strict coordinate dimension contains 19 errors because 11 undetected
objects also have failed coordinate rows. Those remain coordinate misses by
design even though the detection router already quarantines the missing
objects. Consequently, coordinate-row capture rises from 0/19 to 8/19
(42.11%), while the all-dimension risk capture rises from 50.00% to 56.15%.
Strict parser metrics are unchanged. Full evidence and the accounting boundary
are frozen in `docs/m4-2-coordinate-review-routing-2026-07-26.md`.

The subsequent clean B4 confirmation completed 4/4 portable-CPU and 4/4
accelerated-hybrid pairs with no failures, degradation, or fallback. Both
profiles reproduce 98.50% precision, 97.04% recall, 97.76% F1, 99.03% page
accuracy, 29.63% exact-content accuracy, and 91.85% coordinate accuracy.
Hardware parity passes 4/4; per-paper review-identity manifests and the
49-batch review hash are identical. Hybrid reduces combined wall time from
65.64 to 47.37 minutes while remaining below the 8 GiB ceiling. Full evidence
is frozen in
`docs/m4-2-clean-cpu-hybrid-confirmation-2026-07-26.md`.

## M4.3 inline and compound formula recovery

M4.3 addresses equations that the specialist retained faithfully as ordinary
body text but never exposed to the formula adapter. The
`inline-formula-consensus-v1` policy requires both an equation-introducing
prose cue and symbol-dense mathematical syntax, ignores text embedded inside
tables and pictures, preserves source prose and PDF geometry, and groups
related score/decision fragments on the same page. Generic variable-bearing
prose is not promoted. Inferred objects remain distinguishable from native
formula labels and unresolved or conflicting cross-parser evidence is routed
for review.

On the checksum-matched B4 replay, the policy emits exactly three new objects:
the BERT classification loss, SQuAD v1 span equations, and SQuAD v2
null-score/threshold equations. It emits no new candidates for t-SNE, ResNet,
or NLU and adds no false positives. Overall precision is 98.53%, recall
99.26%, and F1 98.89%; formula precision is 94.12%, recall 96.97%, and F1
95.52%. Strict exact-content accuracy rises to 30.37% and coordinate accuracy
to 93.33%. CPU and hybrid acquisition replays pass canonical hardware parity
4/4.

The sole remaining B4 formula miss is the t-SNE diffusion-map kernel
relationship item. It spans explanatory prose and already-detected adjacent
formula displays, so M4.3 leaves it as an explicit split/relationship review
case instead of manufacturing a duplicate equation. Operational detection
review still captures all strict errors with zero unsafe escapes, but its
precision is 50% because correctly recovered equations with unresolved
transcription provenance are deliberately reviewed. That content-risk review
is not credited as a detection error and never changes strict correctness.
Full replay evidence is frozen in
`docs/m4-3-inline-formula-recovery-2026-07-26.md`.

The clean five-paper accelerated-hybrid confirmation completed 5/5 with no
failure, degradation, fallback, or memory-budget violation. Against all 182
human-gold-v2 objects, M4.3 records 96.67% precision, 95.60% recall, 96.13% F1,
99.60% page accuracy, 39.56% strict exact content, and 90.66% coordinate
accuracy. Relative to M4.2, recall rises 1.65 percentage points and F1 rises
0.60 points, while precision declines 0.49 points because Adam contributes
one malformed duplicate of the already-matched Lemma 10.3 statement. That
candidate is explicitly counted as a false positive and routed to review.
Detection/system review retains 100% capture, 0% unsafe escape, and 100%
usable-ingestion coverage at 11.40% burden.

M4.3 now passes its clean development quality and reliability gates. The
unified report remains non-promoted because the clean five-paper increment
does not have a matched CPU counterpart for a new Adam-inclusive hardware
parity measurement, and release promotion still requires the
checksum-disjoint, independently human-annotated unseen corpus.

## M4.4 formula precision and fidelity

M4.4 closes the development formula increment. It suppresses the malformed
Adam Lemma 10.3 duplicate without losing the three valid BERT recoveries,
represents the t-SNE diffusion-kernel split as an explicit relationship with
zero canonical formula-count delta, and guards formula payload selection
against filler pathology, merge imbalance, and unsupported critical
numeric/operator conflicts.

The final five-paper replay and clean CPU/Hybrid acquisitions are canonically
identical. Overall precision is 97.22%, recall 96.15%, F1 96.69%, page
accuracy 99.60%, strict exact content 41.21%, and coordinate accuracy 90.66%.
Formula precision is 92.86%, recall 91.55%, and F1 92.20%; formula strict
exact content reaches 59.15%, symbol fidelity 52.11%, and transcription
48.48%. The remaining formula fidelity gap is recorded rather than hidden.

Hardware parity v2 passes 5/5. The CPU profile completes in 116.40 minutes;
the canonically identical Hybrid profile completes in 82.28 minutes, 29.31%
faster, while remaining below the 8 GiB isolated job ceiling. Strict
detection/system review captures 100% of errors with 0% unsafe escape at
10.42% burden. Full evidence is frozen in
`docs/m4-4-formula-precision-fidelity-2026-07-27.md`.

## M4.5 formula fidelity

M4.5 improves formula payload fidelity without changing formula detection.
`formula-symbol-v4` trims prose-only OCR boundary noise and unambiguous
terminal alignment syntax, while a weak-support guard keeps the structure
payload when a substantive boundary repair lacks cross-parser symbol support.

The scored replay and clean CPU/Hybrid acquisitions are canonically identical.
Overall precision, recall, and F1 remain 97.22%, 96.15%, and 96.69%.
Formula precision, recall, and F1 remain 92.86%, 91.55%, and 92.20%.
Formula strict exact content rises from 59.15% to 60.56%, symbol fidelity from
52.11% to 57.75%, transcription from 48.48% to 54.55%, mean token F1 from
48.19% to 48.81%, and mean character accuracy from 37.67% to 38.40%.

Both clean profiles complete 5/5 papers with no failure, degradation, or
fallback. Hardware canonical parity v2 passes 5/5. Hybrid reduces combined
processing time from 114.95 to 80.87 minutes (29.65%) while staying below the
8 GiB ceiling. CPU remains the supported portable path. Full evidence is
frozen in `docs/m4-5-formula-fidelity-2026-07-27.md`.

M4 is development-complete through M4.5. Release promotion remains honestly
pending on the checksum-disjoint, independently human-annotated unseen corpus.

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
