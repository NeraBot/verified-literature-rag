# Foundation architecture decisions

## ADR-001 — Corpus-wide identity for exact source bytes

**Decision:** `document_versions.source_sha256` is globally unique, while the
design's `(paper_id, source_sha256)` uniqueness remains implicit.

**Why:** I0 promises exact duplicate detection across uploads. A per-paper
constraint permits the same bytes to be registered concurrently as two papers.
A corpus-wide constraint makes duplicate prevention race-safe and guarantees
that any evidence anchor resolves to one registered document version.

**Later compatibility:** A genuinely different edition or manuscript revision
has different bytes and receives a new document version. If a future workflow
needs one binary intentionally associated with multiple bibliographic records,
that should use an explicit association table rather than duplicating document
identity.

## ADR-002 — Immutable claim/evidence boundary lands before extraction

**Decision:** The complete identity-bearing schema for extractions, claim
revisions, evidence spans, claim/evidence roles, and verified attributes is in
the initial migration even though I2/I3 arrive later.

**Why:** Retrofitting stable claim IDs or exact document-version anchors after
building extraction would invalidate corrections, contradictions, citations,
and evaluation labels. Navigation summaries are stored separately and never
qualify as evidence.

## ADR-003 — One durable run vocabulary with guarded kind-specific terminals

**Decision:** `pipeline_runs` contains the union of durable states needed by
ingest, re-extraction, query, evaluation, and maintenance. Application code
guards transitions; database checks reject unknown values.

**Why:** Ingestion activates through `staged → active`, while queries finish as
`completed`. Sharing run/step/lease primitives avoids a second job system while
retaining distinct terminal semantics.

## ADR-004 — Provisional bibliographic metadata is allowed at I0

**Decision:** I0 accepts optional title/authors/DOI. When title is absent, the
sanitized filename stem is a provisional non-empty title. I1 may replace it
with parser-derived metadata before activation.

**Why:** The schema requires a title but authoritative scholarly metadata is
normally unavailable until scientific parsing. Pending status makes the
provisional record non-queryable.

## ADR-005 — Source paths are data-root-relative

**Decision:** SQLite and artifact manifests store paths such as
`pdfs/<paper_id>/<document_version_id>.pdf`, never machine-specific absolute
paths.

**Why:** The backup/restore design explicitly permits restoring into an empty
data directory. Relative paths preserve that property and avoid leaking local
account paths through API provenance. Services resolve them against the
configured data root only at the filesystem boundary.

## ADR-006 — SQLite enforces claim/evidence ownership

**Decision:** Composite foreign keys ensure document versions, runs,
extractions, claims, attributes, and claim-level links belong to the paper IDs
they carry. Triggers reject claim evidence or attribute evidence anchored to a
different document version.

**Why:** A valid foreign key to the wrong paper or document is more dangerous
than a missing citation: it looks inspectable while opening unrelated source
text. These constraints make that class of corruption impossible even if a
later model or service writes bad IDs.

## ADR-007 — A document version may have multiple immutable parses

**Decision:** Parser output lives in `document_parses`, keyed by parse and run,
instead of updating parser fields on `document_versions`. New extractions and
evidence spans must identify their exact `parse_id`.

**Why:** The PDF hash identifies source bytes, but parser version, settings, and
coordinates can change during reprocessing. Overwriting parser fields on the
document version would make an older claim appear to have been produced by a
new parser. Immutable parse identity preserves the source-coordinate contract
needed by claim correction, citation inspection, and staged replacement.

**Compatibility note:** The original nullable parser fields remain on
`document_versions` for migration compatibility but are no longer authoritative.
The active run/extraction selects the active parse.

## ADR-008 — GROBID TEI is canonical; projections are rebuildable

**Decision:** I1 retains versioned TEI, page surfaces, anchored paragraph
chunks, table regions, and references. GROBID coordinates use PDF units with a
top-left origin and one-based pages. Any Markdown/JSON projection is derived.

**Why:** Lossy projections can drop the layout information needed to open an
evidence citation on the original PDF. Keeping TEI and page dimensions allows
future rendering layers to scale bounding boxes without changing evidence IDs.

## ADR-009 — Query provenance is pinned before richer retrieval

**Decision:** Every query run records the selected paper, document version,
extraction, lexical retrieval manifest, and one row per answer statement and
claim/span citation. SQLite rejects a new query unless those source identities
are the paper's current active extraction at query start.

**Why:** The trial retriever is deliberately simple, but its citations must not
become ambiguous when embeddings, reranking, re-extraction, or multiple papers
arrive. Persisting the exact source snapshot and statement-to-evidence mapping
now makes the trial output reproducible and gives the later answer reviewer a
stable unit to assess.

**Later compatibility:** `reviewer_status = unreviewed_trial` is not an approval.
The later reviewer may populate per-mapping verdicts without changing citation
identity. Multi-paper synthesis may reuse the same mapping table while changing
the route and retrieval manifest; historical queries remain bound to their
original extraction even after a paper is reactivated with a newer one.

## ADR-010 — Evidence proposals resolve to exact immutable source text

**Decision:** I2 may normalize punctuation and whitespace to locate a
model-proposed quote, correct only sparse high-confidence OCR differences within
the proposed source, or re-anchor one exact normalized quote to one other source
of the same kind in the same immutable parse. The stored quote is always copied
from the resolved source substring. Ambiguous matches and paraphrases fail
extraction.

**Why:** Local models can reproduce visible PDF text while differing from parser
output in spacing, punctuation, or an isolated OCR character, and may occasionally
return an adjacent chunk ID. Persisting model text makes a valid citation fail
later, while broadly accepting fuzzy text would weaken the evidence boundary.

**Later compatibility:** Verification, claim correction, retrieval, and answer
citations continue to consume exact immutable parse text. The narrowly bounded OCR
rule is intentionally local to the proposed source; cross-source reassignment
requires a unique exact normalized match. Any future semantic evidence locator
must create a new explicit provenance mechanism rather than relaxing this rule.

## ADR-011 — Answer models cite request-local aliases, not durable UUIDs

**Decision:** The answer provider replaces retrieved claim/span UUID pairs with
short request-local citation keys and constrains the structured response to those
keys. Application code deterministically maps each key back to its immutable pair
before the existing ledger validator and persistence boundary.

**Why:** Small local models can corrupt or combine long UUIDs even when the correct
ledger item was retrieved. Short schema-enumerated aliases reduce copying errors
without allowing the model to broaden its citation set.

**Later compatibility:** Durable answer provenance remains the exact claim ID and
span ID; aliases are never stored. Reranking, multi-paper retrieval, and answer
review can change the request-local aliases without changing historical citation
identity or the rule that every returned pair must belong to the retrieved ledger.

## ADR-012 — Plain-language expansion changes recall, never evidence eligibility

**Decision:** Single-paper retrieval expands common language such as "approach",
"data", "findings", and "weaknesses" into claim-kind concepts and tolerates one
high-similarity misspelling. Expansion may rank only claims already present in the
active verified ledger. Retrieval manifests retain the expanded tokens and match
reasons.

**Why:** Requiring a researcher to reproduce a paper's terminology makes a
personal tool unnecessarily difficult to use. Deterministic expansion improves
recall and remains inspectable, unlike silently asking the answer model to search
unverified source text.

**Later compatibility:** Embedding or reranking models may supplement this
retriever, but they must preserve the active-ledger boundary and record their
candidate identities and scores. Plain-language similarity never upgrades an
excluded or unverified claim into evidence.

## ADR-013 — Personal review creates a new qualified claim revision

**Decision:** Manual review never changes an excluded claim in place. After the
researcher confirms the original PDF and exact stored evidence, the system creates
a new claim with the same lineage, links it to the excluded predecessor and source
spans, records a decided correction and event, marks the new revision `qualified`,
and atomically replaces the active derived index with a maintenance snapshot.

**Why:** A local verifier can produce false negatives, while some extracted claims
need narrower wording or a corrected category. Preserving the rejected original
and the researcher's reason makes the intervention reversible and auditable.

**Later compatibility:** Manually qualified claims are distinguishable through
their verification result details and correction record. Future reviewer models,
claim correction, and synthesis must retain that provenance and must not present a
personal qualification as an automatic verification verdict.

## ADR-014 — Review decisions are archived and reversible, never destructive

**Decision:** Rejecting a false or garbage extraction records a `rejected`
correction and removes it from the unresolved queue without deleting its claim or
evidence. Revoking an accepted or edited decision marks its qualified successor
excluded, removes that successor from a newly activated index snapshot, records a
`reversed` event, and restores the excluded predecessor to the review queue.
The queue admits only the original extraction claim for a lineage; reviewed
successors can never become new queue roots. The archive consolidates all review
attempts for a lineage into one decision history, and writes re-check active
decision uniqueness inside the same SQLite transaction.

**Why:** A personal researcher must be able to clean the working queue and undo a
mistake without losing the extraction history needed to diagnose model behavior.

**Later compatibility:** Retrieval and synthesis must respect the current claim
status and active index, while evaluation and correction-learning workflows may
use the complete decision event history. Reversal must never resurrect a claim
silently; it returns the source item to explicit review.

## ADR-015 — Citations are simple; precise source anchors remain internal

**Decision:** Normal evidence displays cite the paper title and page. PDF bounding
boxes remain stored and available under technical provenance rather than appearing
in the primary citation.

**Why:** Researchers normally need a paper and page to read a citation. Bounding
boxes are implementation detail in that interface, but they prove that a quote
maps to the original page, support parser-drift checks and exact reprocessing, and
preserve compatibility with future page-region highlighting.

**Later compatibility:** Export formats may omit coordinates, but verification,
correction, re-anchoring, and evidence-inspection services must retain them. Page-
only presentation must not weaken the exact source-anchor integrity checks.

## ADR-016 — Corpus retrieval indexes activate as SQLite-owned generations

**Decision:** Phase 2 uses one embedded LanceDB implementation. A corpus index is
built in a generation-specific directory, verified for record counts and embedding
dimension, and only then marked active in SQLite. It contains chunks and unverified
navigation summaries with `run_id`, paper, document and extraction provenance.
Queries independently run dense and lexical searches over both collections plus
structured verified-claim search, then fuse paper candidates with reciprocal-rank
fusion. Every returned row is post-filtered against the active paper/run set in
SQLite even when the LanceDB generation is stale.

**Why:** The corpus index must be replaceable and may lag activation without
exposing tombstoned or superseded content. Generation directories avoid in-place
partial rebuilds, while SQLite preserves a short, authoritative visibility switch.

**Later compatibility:** Coverage checks, reranking and synthesis may add channels,
but must retain per-channel provenance and the final active-run filter. Changing
the embedding model requires a new corpus generation; vectors from incompatible
models are never queried together.

## ADR-017 — Candidate retrieval and paper relevance are distinct states

**Decision:** Broad hybrid retrieval nominates papers; a separate conservative,
schema-constrained local model judges relevance from bounded title and nominated
source-text bundles. Candidate IDs are replaced with short aliases for the model,
every batch must return exactly one decision per alias, and application code maps
the decisions back to stable paper IDs. Coverage output separately records
retrieved, judged relevant, selected within budget and relevant-but-unselected.

**Why:** Dense retrieval always has a nearest neighbour, even for an unrelated
question. Treating that neighbour as relevant would turn corpus size—especially a
one-paper corpus—into a false claim of coverage. Bounded batches also prevent a
large candidate union from silently overflowing the laptop model's context.

**Later compatibility:** Rerankers or larger coverage models may replace the
initial judge, but they must preserve the candidate/relevance distinction,
per-channel provenance and exact one-decision-per-candidate validation. A
relevance decision may use navigation text for nomination but cannot make that
text eligible as answer evidence.

## ADR-018 — Health fixtures are isolated and split into fast and full tiers

**Decision:** The bundled health corpus uses five checksum-pinned, locally
downloaded papers, an isolated SQLite database and separate LanceDB directories.
Its questions are absent from routine UI and APIs; health surfaces return aggregate
metrics only. The fast tier deterministically indexes PDF page text, measures five
positive retrieval questions and spends one local relevance call on a negative
control. The full tier separately exercises parsing, generative extraction,
verification and activation and may report component failures.

**Why:** A stable corpus is needed to detect retrieval drift, but it must never
contaminate the user's research library. Making fast retrieval health depend on
generative extraction would make the benchmark slow and unable to localize whether
a regression came from retrieval or extraction. The first real full-tier attempt
confirmed this distinction by safely rejecting invalid generated evidence anchors.

**Later compatibility:** Health sources and labels are immutable by version. New
fixture versions may be added, but existing hashes and expected paper sets are not
silently rewritten. These universal fixtures measure system regressions, not recall
for the user's research domain; domain-specific goldens remain a separate future
layer.

## ADR-019 — Extraction models reference request-local source aliases

**Status:** Superseded for new model-facing extraction calls by ADR-020's
sentence/table-cell evidence aliases. The durable-ID mapping invariant remains in
force.

**Decision:** I2 replaces durable chunk and table UUIDs with short request-local
aliases such as `source-1`. The response schema enumerates only aliases supplied in
that request. Application code validates the response and maps aliases back to the
immutable source IDs before quote anchoring or any database write. Evidence quotes
must be continuous exact substrings; the model is explicitly told not to repair
hyphenation, normalize spelling or paraphrase them.

**Why:** A laptop-scale model copied long UUIDs unreliably during the first full
health-corpus run, producing a source ID that did not exist. Aliasing removes an
irrelevant generation burden while preserving the strict evidence boundary. A live
four-page retry passed I2 after this change and retained the original parse IDs.

**Later compatibility:** Aliases are never provenance and are never persisted.
Extraction retries, larger models and prompt changes may use different aliases, but
the resulting claim/evidence records must always resolve to durable parse-owned
chunk or table IDs before verification.

## ADR-020 — Extraction models select bounded evidence units

**Decision:** I2 deterministically splits immutable chunk text into exact sentence-
like ranges and structured tables into individual cells. The model receives short
request-local `evidence-N` aliases and selects them; it never authors the stored
quotation or source offsets. Application code maps each selection back to its real
parse-owned source, copies the exact substring, validates the offsets and creates
the existing durable evidence span. One claim may select multiple units.

**Why:** Exact quotation copying is disproportionately unreliable for small local
models and creates avoidable failures for repeated sentences, punctuation and OCR
text. Selection reduces the generative task without weakening the source boundary.

**Later compatibility:** Evidence aliases and sentence boundaries are request
artifacts and are never persisted as citation identity. Claims, verification,
review, retrieval and answers continue to use durable span, parse, page and source-
locator provenance. A future segmenter may change unit boundaries only if the
result still maps deterministically to exact immutable source ranges.

## ADR-021 — Extraction retries are durable section checkpoints

**Decision:** I2 plans deterministic section-sized units capped by a configurable
source-text budget. Each unit stores its source digest, attempts and validated
structured payload in SQLite before the next external model call. Retrying I2
loads completed payloads and processes only failed or unfinished units. Claims and
evidence are still written together only after every unit succeeds; partial unit
payloads can never become active evidence. Exact duplicate claims across unit
boundaries merge deterministically with their distinct evidence selections.

**Why:** Whole-paper prompts overflow small contexts and turn one malformed section
into a costly full restart. Section checkpoints bound memory, latency and retry
cost while preserving the atomic activation contract.

**Later compatibility:** Unit rows are staging and diagnostic state, not claims.
Prompt/model upgrades that change a unit plan require a new run. Cancellation may
leave completed staging checkpoints for audit, but activation always requires a
complete extraction, verification and the existing SQLite visibility switch.

## ADR-022 — Model providers are role-specific and external use is explicit

**Decision:** Extraction, verification, answer, coverage and embedding roles each
resolve a provider location, endpoint, model and optional environment-only API
key. Local is the default. A role marked remote is blocked unless the global
external-processing opt-in is explicitly enabled. Configuration snapshots record
credential-free role provenance, and initialization activates the snapshot that
matches the current runtime settings for new runs.

**Why:** Weak laptops should be able to offload selected roles without forcing all
paper processing into a cloud service or silently changing the privacy boundary.
Per-role configuration also avoids coupling future provider choices.

**Later compatibility:** Presets and hardware auto-detection may configure these
roles but may never opt into remote processing. Local and remote providers must
obey identical structured-output, evidence, verification, review and activation
rules. Historical runs retain the provider/model configuration they used; secrets
must never enter SQLite, logs, prompts or source control.

## ADR-023 — Contextual verification is batched after deterministic checks

**Decision:** I3 first verifies evidence existence and original-page anchoring for
each target. Only eligible targets are sent to the model in bounded batches, using
one enumerated request-local key and exactly one required decision per target.
Providers without a batch interface retain the single-target compatibility path.

**Why:** Repeated model startup and prompt overhead dominates verification on
weaker machines. Small bounded batches improve throughput without asking the model
to repair missing evidence or decide deterministic provenance facts.

**Later compatibility:** Batch size may vary by hardware profile, but every target
must retain an independent verdict and durable verification record. A missing,
duplicate or unknown batch decision rejects the batch; it cannot silently default
to verified.

## ADR-024 — Multi-parser outputs are immutable components of a parse bundle

**Decision:** A `document_parses` row identifies one immutable, internally
consistent parse bundle. Each structure, layout, table, formula, OCR, render or
Markdown producer is recorded as a versioned `parser_component` with a configuration
snapshot and output hash. Detected page regions and their structured extractions are
immutable records in the canonical `pdf_units_top_left` coordinate system. A newer
parser or model always creates a new parse bundle; it never updates the text,
structure, coordinates or hashes of an older bundle.

Reviewed evidence remains pinned to the exact parse against which it was reviewed.
A decision may carry forward only when a versioned deterministic equivalence policy
records an `exact` or `normalized_equivalent` result. Material changes and ambiguous
comparisons require re-verification. The original PDF page remains the human evidence
authority; Markdown and other projections are rebuildable machine-facing artifacts.

**Why:** GROBID is strong for scholarly structure while layout-aware parsers are
needed for tables and mathematics. Combining them must not let a later parser upgrade
silently change an accepted claim's proof. Immutable components permit selective
processing on modest hardware while preserving a reconstruction trail for every
claim, source region and review decision.

**Later compatibility:** GROBID remains the primary prose, metadata and bibliography
component; Docling may become the primary table/formula component. Parser precedence
does not override a material disagreement. Coordinates from pixels or another origin
must be normalized before persistence. Historical component outputs and equivalence
decisions remain queryable even after a newer parse becomes active.

## ADR-025 — Structured numbers must exist in exact supporting evidence

**Decision:** Before contextual model verification, every numeric atom in a claim or
study attribute's structured value is deterministically matched against its exact
supporting or qualifying quotation. Formatting-only equivalence such as thousands
separators or decimal precision is recorded explicitly. Missing values, comparison
operators or percent markers fail deterministic verification and never reach the
verification model. Unit presence is recorded now and becomes blocking only after
layout-aware header and footnote context is available.

**Why:** A model can return valid JSON containing a plausible but invented statistic.
Schema validation proves shape, not provenance. Matching locally against the selected
immutable evidence prevents this class of numeric poisoning without spending model
tokens or weakening the evidence boundary.

**Later compatibility:** Table-aware validation will bind values to row and column
headers, units, captions and footnotes rather than searching a whole page. Formula
validation will use a separate symbol-preserving policy; it must not treat ordinary
numeric equivalence as proof that two equations are equivalent.

## ADR-026 — Docling is an optional specialist, not evidence authority

**Decision:** Docling 2.114.0 is an exact-pinned optional dependency and remains
disabled by default. When enabled, it runs locally in a constrained subprocess with
remote services and external plugins disabled. Its raw JSON, table structures,
formula strings and machine-facing Markdown are hashed immutable parser components.
Coordinates are converted into `pdf_units_top_left` and validated against the page
map established for the same PDF parse. GROBID remains authoritative for scholarly
prose and bibliography; Docling is preferred for structured tables and formulas.

Overlapping GROBID and Docling tables are reconciled deterministically. Exact or
normalization-only agreement permits the Docling structure into extraction. A
material disagreement is retained as two immutable alternatives plus a
`parser_reconciliations` decision. Cell-aware reconciliation may select a
validated specialist payload when it preserves every structure-side numeric value
and improves grid quality; genuine value conflicts retain the GROBID payload. A
non-overlapping, structurally valid Docling table is admitted with an
`insufficient` cross-parser status because absence from GROBID is not itself a
contradiction. Formula regions use the separate `formula-symbol-v1` policy and are
not considered verified merely because a specialist emitted them.

**Why:** Layout-aware extraction improves numeric, header and mathematical fidelity,
but parser precedence cannot silently replace the evidence a reviewer sees. Keeping
both candidates and blocking material conflicts protects auditability without
discarding specialist output or forcing every laptop to install a large model stack.

**Later compatibility:** The raw PDF page remains the human source of truth and the
Markdown projection remains hidden processing state. A review UI may resolve stored
parser conflicts, but a resolution must create an auditable decision rather than
mutate either candidate. Docling upgrades require a new parse bundle and explicit
equivalence checks before reviewed evidence can carry forward.

## ADR-027 — Specialist parsing uses conservative original-page routing

**Decision:** GROBID always performs the whole-document scholarly structure pass.
Docling receives only original-PDF page ranges selected by a deterministic,
versioned router. Primary signals are GROBID tables, formulas, figures and charts;
secondary recall signals include table/figure/equation captions, mathematical text,
sparse pages inside the body, and configurable adjacent pages. Short papers may be
fully scanned because their bounded cost is preferable to missing specialist
content. A configured maximum rejects excessive routing rather than silently
truncating it. The selected pages and reasons are stored in the immutable page map
and Docling component configuration.

Docling processes source page ranges directly—no cropped or rewritten PDF becomes
evidence. Tables and formulas retain their original page coordinates. Pictures and
charts are stored as inspectable regions, but graph pixels are not converted into
claim-level numeric data. A graph value requires textual support or a future
plot-aware verification policy.

**Why:** Whole-document Docling materially increases memory and latency on weaker
laptops, while tight region crops can remove captions, units, footnotes and continued
table context. Conservative page routing preserves recall and original coordinates
without paying the specialist cost on every page.

**Later compatibility:** Routing policy changes are configuration changes and create
a new parse bundle. Hardware modes may tune the page cap and adjacency but cannot
silently omit a signaled page. A future lightweight layout detector may add routing
signals; GROBID must not become the sole detector for specialist content.

## ADR-028 — Table fusion is cell-aware and value preserving

**Decision:** The versioned `table-cell-v3` reconciler validates both candidate
grids for cell collisions, coverage, dimensions, headers, captions and coordinates.
It compares aligned cells as well as normalized text and signed numeric multisets.
The `review-aware-fusion-v4` selector may use the specialist payload for a material
whole-table disagreement only when the specialist grid is valid, has higher
structural quality, and preserves the structure-side numeric evidence. A signed
numeric disagreement is treated as material; the specialist cannot win merely by
having more cells.

The omission veto distinguishes hard evidence loss from soft parser artifacts.
Signed numeric loss and material row/header-key loss remain hard fallbacks.
Structure-only fragments, footnote-like cells, or incomplete semantic recall can
permit a higher-quality specialist payload only when the hard evidence checks
pass; every such decision is routed to the parser-object review queue.

A narrowly scoped pre-reconciliation repair may split a dense metric header and
matching numeric body tails that Docling collapsed into one column. At least two
body rows must exhibit the same all-numeric width. A single value that crossed the
preceding cell boundary may be recovered only when it is numeric and completes
that width. Derived cells divide the original cell coordinates deterministically.
When Docling attaches a figure caption to a table, a nearby same-page `Table N`
caption may replace it only with bounded vertical distance and horizontal overlap.

**Why:** Whole-table fallback protected precision but preserved malformed GROBID
grids even when Docling recovered the same values with correct row and column
structure. Cell-level validation allows those structural improvements without
turning parser disagreement into silent numeric replacement. Narrow repairs target
observed parser failure modes while remaining deterministic and auditable.

**Later compatibility:** Row/column semantic binding, units, footnotes and continued
tables can extend the validation record under a new policy version. Any learned
repair or confidence model must preserve both raw candidates, emit an inspectable
decision, and be evaluated against parser-independent human gold before promotion.

## ADR-029 — Parser fidelity projections remain separate from source text

**Decision:** The `tei-prose-fidelity-v1` adapter retains GROBID's raw prose as
the immutable parser projection and stores normalization as a separate,
versioned field. The normalized projection may apply Unicode normalization,
soft-hyphen removal, whitespace repair, and dehyphenation only when a word is
split across an actual line break. It cannot replace evidence text or turn a
strict content mismatch into a match.

The adapter also retains available sentence boundaries and coordinates, nested
section paths, TEI identifiers, citation targets, notes, metadata, table spans,
MathML/equation labels, and internal figure text. `formula-symbol-v2` compares
ordered MathML/LaTeX tokens including scripts, delimiters, and signed numbers.
`figure-content-v1` retains internal labels as inspectable candidates but does
not treat chart text or values as verified claims.

Development may use `parser_ab_replay_v1` to pass checksum-verified TEI and
Docling JSON through current deterministic adapters and fusion. Replay reports
adapter/fusion compute separately and cannot substitute for the clean
end-to-end parser acquisition required by a promotion decision.

**Why:** M3 recovered table objects and grids, but most remaining exact-content
errors were transcription and representation differences. Preserving both raw
and normalized projections lets us measure those differences without weakening
the original-PDF evidence boundary. Reusing immutable parser acquisitions makes
small deterministic changes cheap to isolate while preserving a clear
provenance chain.

**Later compatibility:** A learned text repair, OCR projection, plot reader, or
formula model must be stored as another versioned component. Strict
exact-content accuracy remains independently reported beside graded diagnostic
similarity. Any new canonical content still requires original-page anchoring and
human-gold evaluation on a clean run.

## ADR-031 — Parser uncertainty is quarantined, not credited as accuracy

**Decision:** Strict parser metrics retain their existing definitions. A detected
object is not made correct merely because it enters review. Separately,
`review-aware-quality-v1` reports error-capture recall, review precision, unsafe
escape rate, reviewer burden, usable-ingestion coverage, and post-review
accuracy. Parser conflicts and soft omission risks create immutable
`parser_review_items` with evidence, severity, and an append-only decision
event. Activation admits only verified/qualified claims; pending parser objects
remain non-authoritative candidates.

**Why:** A useful ingestion system may safely quarantine its residual errors,
but combining “correct” and “needs review” into one accuracy number would hide
quality regressions. Keeping strict and operational metrics side by side
measures both parser quality and workflow safety.

### ADR-031 amendment: review targets are objects, not pages

**Decision:** `review-routing-evaluation-v3` requires an object-specific review
candidate to match the canonical prediction key recorded by adjudication.
Kind-plus-page overlap is not sufficient. Page matching is allowed only for an
explicit missing-object alert and only against an undetected gold object.
Prediction keys are optional scorer-annotation metadata, not additions to gold.
They are applied by `parser-review-apply-links` to a separate annotation copy
after validating the source/replay evaluation IDs, item identities, arms, and
object kinds. A merged canonical region may link to multiple already-existing
detected judgements, but an undetected gold item cannot be assigned a
prediction key.

Review outcomes are evaluated independently for object detection, content
fidelity, coordinate fidelity, and parser-system integrity. The historical
detection score remains available, while `review-aware-quality-v2` also reports
the combined risk rows and deduplicated review-task precision and burden.
An exact object-key alert on a reviewed false positive captures that
object-detection error even when the alert originated in the content or
coordinate dimension. Page-level missing-object searches with no corresponding
strict miss are completed false alarms, not unresolved links.
Entering review never changes any strict judgement.

**Why:** Dense mathematical pages can contain many correct formulas beside one
uncertain region. Page fan-out made one real review task look like numerous
false alarms and could still miss the exact bad object. Canonical prediction
links measure the workflow a reviewer actually sees, preserve the frozen gold
boundary, and make routing failures actionable.

## ADR-032 — Docling work is segmented, resumable, and hardware-audited

**Decision:** Routed Docling pages are divided into bounded contiguous segments.
Every segment has a source- and policy-bound SQLite checkpoint plus an atomically
written checksum-verified artifact. Interrupted runs retry only incomplete or
invalid segments. Runs support pause/resume at safe worker checkpoints and
expired leases remain automatically recoverable within the retry budget.

Docling has `auto`, `cpu`, and `cuda` execution profiles with explicit CPU
fallback telemetry. Acceleration is a compute choice, not a semantic policy:
CPU and accelerated benchmark reports must have identical canonical-selection
hashes under `hardware-canonical-parity-v1`.

Windows dependency profiles are explicit and mutually exclusive. `layout` uses
the checksum-locked PyTorch CPU index, while `layout-cuda` uses the
checksum-locked CUDA 12.6 index; this prevents GPU packages from becoming an
implicit multi-gigabyte requirement for CPU-only machines. CUDA does not imply
FlashAttention2: that optimization is enabled only when its optional package is
installed and the selected GPU has a compatible compute capability.

**Why:** Long specialist parses are the most expensive and failure-prone stage.
Page segmentation bounds lost work and makes sudden shutdowns recoverable.
Hardware parity prevents nondeterministic acceleration from silently changing
the evidence selected for downstream verification.

## ADR-033 — Promotion is a multidimensional operational gate

**Decision:** `parser_milestone_benchmark_v1` combines strict parser quality,
review routing, reliability, CPU/GPU parity, and compute measurements. Promotion
requires at least 90% strict precision, recall, and F1; at least 95% capture of
remaining errors; no more than 1% unsafe escape among auto-accepted objects; at
least 95% usable-ingestion coverage; no more than 20% review burden; passing
pause/resume, crash-recovery, and checkpoint-integrity checks; and canonical
hardware parity.

**Why:** A parser can be accurate but operationally fragile, or resilient while
silently leaking bad objects. One promotion report makes those tradeoffs
visible without allowing any operational metric to overwrite strict accuracy.

**M4.1 clarification:** The operational capture, escape, coverage, and burden
gates apply to object detection plus parser-system integrity. Applying the same
95%/20% pair to every content and coordinate check row can be mathematically
infeasible even before false alarms. `review-routing-evaluation-v4` therefore
publishes an explicit `promotion_score`, retains all dimensions in
`risk_score`, and deduplicates them in `review_unit_score`. The latter two are
strict diagnostics and may block a content/coordinate milestone independently;
review routing never changes their correctness.

**M4.2 clarification:** GROBID front-matter fields and prose spans receive
deterministic review identities backed by content and anchor hashes. Metadata
fields without dedicated boxes, selected page-boundary spans, and
footnote-adjacent cross-page spans may enter the coordinate-review queue.
Routine cross-page continuations remain telemetry. Review tasks carry
`review-region-batch-v1` keys so multiple auditable signals can be presented as
one document/page/region work unit. Undetected objects remain failed coordinate
rows even when the detection router quarantines them; routing never fabricates
a coordinate prediction or changes strict correctness.

## ADR-030 — Reuse is policy-bound and feedback is evaluation input

**Decision:** Cross-run extraction and verification reuse requires both an
immutable source/request digest and a fingerprint of the effective model,
prompt, schema, chunking, routing, reconciliation, evidence, and numeric
policies. A changed input or policy produces a different cache key. An explicit
retry removes the failed verification requests from both checkpoints and the
global cache.

Every production stage writes best-effort telemetry for wall and CPU time, peak
memory, I/O, routed pages, artifact sizes, status, and policy identity. Local
history may improve ETA and advisory routing-cost profiles; it cannot reduce
hard page, memory, timeout, or output limits.

Activation materializes typed retrieval records rather than relying on one
model summary: verified/qualified claims, table cells with headers, study
attributes, and a deterministic verified summary retain evidence provenance.
The navigation summary remains explicitly unverified and lower-ranked.
Activation schedules an index refresh and retains parsed-reference matches as
auditable citation candidates.

Human answer feedback and approved correction/pattern events become versioned
evaluation-fixture candidates. Acceptance places them in future evaluation
snapshots; it never mutates extraction, verification, retrieval, or prompt
policy directly. The development benchmark is checksum-frozen and explicitly
labelled. Promotion validation requires a separately frozen manifest whose
source checksums do not overlap development.

**Why:** Reusing computation is valuable only when it cannot carry stale
semantics across a policy change. Likewise, feedback is valuable only when a
single judgment cannot silently become production authority. Typed retrieval
records use already-verified evidence more completely and make ranking
differences inspectable.

**Later compatibility:** A scheduler may consume the refresh queue, and accepted
fixtures may be exported to broader evaluation suites. A learned routing or
ranking policy must preserve telemetry provenance, pass the disjoint unseen
promotion set, and create a new policy fingerprint.

## ADR-034 — Answer review and correction history is append-only

**Decision:** Schema-constrained generation and answer review are separate
passes. The reviewer reloads persisted coverage, ledger, final-answer, and
statement-citation artifacts; verifies their hashes and active-run boundary;
and independently checks qualification, numeric, causal, aggregation,
relationship, and answer-coverage safety.

Review runs and per-statement decisions are immutable. A correction is an
accepted answer revision linked to the original final-answer hash, evidence
ledger hash, and reviewer decision. It passes both the generation guard and
independent reviewer before insertion. It does not update the original query
answer, answer-claim mappings, verified claims, or evidence.

**Why:** Overwriting a bad answer would erase the exact failure needed for
audit and evaluation. Keeping source and revision separately addressable makes
review outcomes reproducible and prevents answer feedback from silently
becoming evidence authority.

## ADR-035 — Phase 2 alpha activation is component-gated and reversible

**Decision:** Phase 2 evaluation binds a frozen suite and complete observation
set by SHA-256, scores retrieval, coverage, evidence, synthesis, abstention,
review, and resources independently, and stores an immutable report. Alpha
eligibility and production-promotion eligibility are separate decisions.
Development fixtures may authorize bounded local alpha use only when every
component gate passes. Production promotion additionally requires a promotion
split and passed checksum-disjoint parser validation.

Runtime readiness is checked separately from evaluation quality. A local alpha
instance is blocked until its database is current, providers are configured,
papers are active, a corpus index is active, and an alpha-eligible P2.5 report
exists. Provider reachability, failed run history, and the parser promotion
dependency remain visible.

**Why:** One end-to-end score can hide whether failure came from retrieval,
budgeting, evidence, generation, or review. Conversely, perfect fixture metrics
do not create a usable database or model runtime. Separating quality activation
from operational readiness makes limited alpha use auditable and prevents it
from being mistaken for production promotion.

## ADR-036 — Access equity trades memory for time, never for evidence safety

**Decision:** Portable, standard, and workstation generation profiles share one
application, schema, evidence ledger, citation contract, reviewer, abstention
policy, and local-only boundary. Every profile uses native/maximum reasoning.
Hardware capacity may change the exact local model, context ceiling, evidence
unit size, focused extraction passes, batch width, concurrency, latency, and
review burden. It may not suppress relevant papers, admit unsupported content,
or bypass a deterministic gate.

The selected profile is resolved locally behind the existing role provider
boundary. Its exact model, digest, quantization, context, reasoning setting,
adaptive strategy, runtime, and resolved hardware enter durable provenance and
stage-cache fingerprints. Profile selection is persisted separately from
research records; changing or removing an inactive model never relabels earlier
results.

Local alpha mode rejects remote provider locations, non-loopback endpoints,
cloud model aliases, and hidden fallback. A profile becomes certified only
when the exact installed digest passes every P2.5 component gate, produces no
off-device requests, resumes without duplicate accepted records, and remains
inside its measured memory boundary.

**Why:** Smaller hardware cannot make a smaller model equally capable, but it
can remain equally honest. Sequential focused work, durable checkpoints, and
additional review exchange time for memory while preserving the safety floor.
Exact-artifact certification prevents a model family name or nominal download
size from being mistaken for measured compatibility.

## ADR-037 — Corpus answers use sequential triple synthesis and ledger adjudication

**Decision:** Every evidence-eligible corpus question produces three
independent, schema-constrained candidate answers before a final answer is
accepted. The passes use direct, skeptical, and coverage-focused instructions.
They share only the immutable question, paper boundary, deterministic
relationship candidates, and verified evidence ledger; no pass sees another
candidate. Each pass runs in a separate local request and must independently
pass the P2.3 ledger guard.

The accepted candidates then enter a fourth schema-constrained adjudication
request. The adjudicator may select one unchanged candidate, merge supported
candidate content, remove or restate unsupported content from the ledger, or
abstain. Its result passes the same deterministic claim/span, qualification,
relationship, numeric, causal, and aggregation checks before persistence. A
provider without a valid adjudication result may select only a two-of-three
byte-identical normalized consensus; otherwise the system abstains.

Candidate, trace, adjudication, ledger, and final-answer identities are bound
by SHA-256 in query provenance. After persistence, the independent P2.4
reviewer runs automatically and rechecks those bindings as well as the active
source boundary. Only `answer_review_passed` is exposed as a ledger-reviewed
answer. A blocked, needs-review, or failed review is disclosed and is never
labelled verified.

All four generation requests execute sequentially with one resident model.
Portable, standard, and workstation profiles therefore use the same
correctness architecture while trading additional wall time for bounded
memory.

**Why:** One fluent generation can be schema-valid while omitting a paper,
dampening a qualification, or choosing a fragile interpretation. Independent
perspectives expose those disagreements before answer selection. Deterministic
guards and fail-closed consensus prevent the adjudicator itself from becoming
a new source of evidence.

## ADR-038 — Managed Ollama synthesis uses the native local chat contract

**Decision:** When one of the managed 8/16/32 GiB local profiles is selected,
answer, synthesis, and adjudication requests use Ollama's loopback-only native
`/api/chat` endpoint. Requests explicitly set the profile context ceiling,
maximum reasoning, sequential execution, output ceiling, and a normalized
JSON-schema grammar. The normalized schema is only a generation wire format:
the complete strict application model and deterministic evidence-ledger guards
remain authoritative after parsing. Custom providers retain the
OpenAI-compatible endpoint.

Every native trace records the protocol, effective context, reasoning state,
output ceiling, usage, and wire-schema hash. Empty optional wire strings are
normalized back to application nulls before strict validation.

**Why:** Ollama's OpenAI-compatible endpoint does not expose per-request
context control. It silently left the standard adjudicator at the default 4K
context, allowing high reasoning to consume the entire allowance without a
final payload. The native endpoint makes the access-equity profile boundary
effective and auditable. Normalizing only the wire schema accommodates the
local grammar engine without weakening the post-generation safety contract.

## ADR-039 — Normal ingestion projects the authoritative I1 parse without a second model parse

**Status:** Superseded in part by ADR-040. The model-free I2 boundary remains,
but parser-grounded runs now pass through deterministic source-fidelity I3
before I6 activation.

**Decision:** Normal `ingestion` runs use a model-free parser-grounded I2. I2
selects the run's immutable staged or active I1 parse, records its checksum and
source counts, creates an extraction with `extraction_mode=parser_grounded`,
and proceeds directly to I6 activation. A parser-grounded activation may
contain zero semantic claims, but it must still satisfy the immutable parse,
active-run, unresolved-field, and supported-evidence integrity checks.

The corpus index exposes prose chunks and structured parser tables and notes
through separate lexical and dense channels. These records retain
`parser_grounded` verification status and `immutable_i1_parse` source authority.
They may nominate source material for retrieval, but they do not enter the
formal verified-claim evidence ledger.

Semantic claim enrichment remains explicit and optional. A `re_extraction` run
uses the bounded schema-constrained semantic extractor and then I3 verification.
Only independently verified or qualified semantic claims can enter the formal
answer ledger. Existing semantic extractions retain
`extraction_mode=semantic_enrichment` through the migration default.

**Why:** I1 already performs the rigorous, expensive document interpretation
needed to preserve structure, coordinates, tables, formulas, and source text.
Re-reading every sentence with a general language model during mandatory I2
duplicated parsing work, created unbounded ingestion latency, and did not make
the immutable source more authoritative. Parser-first activation makes the
paper searchable immediately while preserving optional semantic enrichment
where it adds a distinct verified-claim capability.

## ADR-040 — The product verifies and summarizes source objects; scientific inference remains human

**Decision:** The application's primary evidence unit is an immutable I1 parser
object that has passed deterministic source-fidelity verification or append-only
human review. The ledger records accepted source objects, exact locators,
verification and review state, citations, and provenance. It is not a second
language-model-derived interpretation of the paper.

Normal ingestion performs no whole-document language-model extraction. I2
admits parser objects through deterministic integrity checks. I3 verifies
payload, structure, coordinates, canonicality, qualifications, and critical
numeric/operator fidelity, then accepts, quarantines, or routes ambiguous
objects to review. Accepted objects are indexed directly.

At query time, retrieval and reranking nominate accepted evidence objects.
Generation may compress explicit source content into a citation-bound summary,
but every factual statement must map to accepted objects and cross deterministic
support guards. The system may attribute differing reports to their papers; it
must not determine scientific truth, infer unstated causality, reconcile
conflicts, make recommendations, or perform an implicit meta-analysis.

When accepted objects directly answer a single- or multi-paper question,
deterministic extractive construction is preferred over generation.
Multi-paper construction preserves paper attribution and may report differing
source statements without resolving them. An explicitly supplied custom
compressor may use one bounded high-reasoning local request, but invalid,
unavailable, or over-budget output falls back to the same paper-attributed
source excerpts.

Hardware profiles share the same accepted evidence, guards, review rules, and
abstention behavior. Hardware may change latency and phrasing quality, but not
what counts as evidence. Legacy semantic claims remain inspectable for
provenance but are no longer a prerequisite for answering.

This decision preserves ADR-039's parser-first ingestion boundary and
supersedes its temporary requirement that formal generated answers depend on
semantic-enrichment claims once the P2.7A direct-source citation contract is
implemented.

**Why:** Researchers need rapid, private access to faithful source material and
transparent summaries more than an automated system that attempts to interpret
the literature for them. Making source objects first-class evidence reduces
compute, improves access equity and latency, keeps uncertainty visible, and
places scientific judgment with the human researcher.

## ADR-041 — Parser-grounded recovery is distinct from semantic re-extraction

**Decision:** A failed or cancelled I2 run with a reusable staged or active I1
parse can create an idempotent replacement through
`parser-grounded-recover`. The replacement is a normal `ingestion` run at
`I2_extract`; I1 is recorded as skipped with the exact reused parse ID. It
therefore follows model-free parser-grounded I2, deterministic evidence-fidelity
I3, and I6 activation.

The existing `retry-extraction` action remains an explicit legacy semantic
`re_extraction`. It is not used to recover normal parser-grounded ingestion.
Repeated parser-grounded recovery requests return the same nonterminal or
active replacement, and failed/cancelled replacements may be retried through a
new auditable recovery event.

**Why:** Reusing a valid immutable parse should not silently opt the user back
into the expensive second language-model reading that parser-first ingestion
removed. Separate actions make cost, trust semantics, and audit provenance
unambiguous while retaining legacy semantic enrichment for users who choose it.

## ADR-042 — Interactive coverage is deterministic and stress-certified

**Decision:** The normal corpus-query critical path uses hybrid dense/lexical
retrieval followed by a deterministic title-and-factual-evidence relevance
gate. A model relevance judge is optional, explicit, and bounded to 40 seconds
total; it is not required for local alpha use. Accepted-object ranking adds
source centrality: author-stated contributions in titles, abstracts,
introductions, methods, and algorithms outrank incidental matches in
background, references, comparator tables, and footnotes.

Rendered multi-paper answers label every exact source excerpt with its paper
title. Parser-native review identities are mapped through source-region IDs,
object keys, chunk ordinals, chunk spans, and the canonical metadata object.
Pending matched reviews force linked evidence into `needs_review`, excluding
it from retrieval until an append-only decision resolves it.

Alpha readiness requires a v2 promotion report containing ten unique
end-to-end trials. Every trial must complete upload, parse, model-free
admission, verification/review routing, activation, indexing, restart, and
query; remain local-only; finish the query by 120 seconds; cover every
requested relevant paper; use exact accepted citations; pass strict human
relevance review; abstain on an unsupported control; and produce no retry,
duplicate, or unlinked pending-review record. A failed stress report is
evidence of a blocker and cannot be persisted as a passing certification.

**Why:** The first ten-trial exercise showed that model-based relevance could
consume most or all of the interaction budget and still select exact but
incidental excerpts. It also exposed parser review keys that could not match
UUID-only evidence links. The deterministic path makes latency and selection
auditable, while the stricter certification ensures component tests cannot
mask an unusable end-to-end experience.

## ADR-043 — GROBID is a supervised local sidecar, not an in-process bridge

**Decision:** The Windows desktop application preserves GROBID's standalone
loopback service boundary. A native distribution may be installed as a private
sidecar containing GROBID 0.9.0, `grobid-home`, its native resources, and a
private Java 21 runtime. The application discovers, validates, starts,
health-checks, monitors, logs, and stops that process without exposing Java or
service management to the researcher.

Managed startup is restricted to loopback. The sidecar manifest must pin the
full-accuracy contract, Windows platform, parser version and revision,
fidelity-certification ID, entrypoint, runtime paths, and critical SHA-256
values. Invalid, incomplete, modified, uncertified, wrong-version, or
path-escaping payloads are refused. An already-running compatible loopback
service remains supported and is never terminated by the application; only a
child process owned by the current launcher is stopped.

The normal application package does not silently install or substitute a
sidecar. Release packaging accepts an optional pre-staged sidecar only after a
separate parser-fidelity certification. Installer acquisition, archive
verification, licensing inventory, and code signing are subsequent release
engineering gates.

**Why:** GROBID's service boundary provides parser pooling, health/version
checks, crash isolation, resource controls, and stable Python integration.
Embedding the Java API through JPype or Py4J would couple the Python
application, JVM, native `pdfalto`, model resources, and optional
Python/TensorFlow/JEP stack into one failure domain without improving parser
fidelity. The sidecar pattern gives users a native one-application experience
while retaining the exact interface already evaluated by the parser program.

## ADR-044 — The unsigned installer must disclose, not bypass, parser gates

**Decision:** The first Windows installer uses a current-user Inno Setup
package and remains intentionally unsigned until the application is complete.
It may package only a GROBID sidecar that passes the exact full-accuracy
manifest and fixed five-paper parity gates. A missing or failed sidecar remains
visible as a setup dependency; the installer does not relabel, downgrade, or
silently replace it.

The official GROBID 0.9.0 native Windows proof was built with a private pinned
Java 21 runtime and reached healthy loopback startup, but its bundled Windows
`pdfalto` could not execute the arguments required by the 0.9.0 service. The
candidate completed zero fixed papers and was excluded. Installer validation
therefore covers installation, migrations, application startup, upload
queueing, restart/resume, local-only state, and uninstall—not self-contained
GROBID ingestion.

**Why:** Distribution convenience is subordinate to the project's evidence
and extraction contract. Shipping a known-incompatible parser would make the
installer appear more complete while making the research workflow less
trustworthy. An explicit dependency blocker is auditable and recoverable; an
undeclared parser substitution is not.

## ADR-045 — Docker Desktop is the time-bounded Windows alpha parser runtime

**Decision:** ADR-043's native private-sidecar packaging path and ADR-044's
native-payload release blocker are superseded for the Windows alpha. Docker
Desktop is an explicit user-installed prerequisite. After its engine is ready,
the application pulls and manages
`grobid/grobid:0.9.0-full@sha256:52774a8375b30a9bd541936964b48600c65afdb2e9120ae4764322478ab0ca0d`.

The managed container publishes only `127.0.0.1:8070`, receives no paper or
application-data mounts, has an 8 GiB memory ceiling and two-CPU limit, drops
all capabilities, enables `no-new-privileges`, and persists across application
restarts. The application verifies the exact pinned image reference and the
GROBID 0.9.0 version/revision before use. A managed-name collision with another
image fails closed. A compatible externally managed loopback service remains
supported.

The installer does not embed Docker Desktop, accept its terms, or bundle the
large GROBID image. When Docker is absent, the interactive installer links to
Docker's official installation workflow. Image acquisition remains an explicit
first-run Setup action. Document content, evidence, prompts, reviews, indexes,
and answers remain on-device.

**Why:** The native Windows GROBID distribution failed before fidelity testing
because its upstream `pdfalto` binary was incompatible with the service's
required invocation. The official full Docker image already preserves the
evaluated service boundary and parser components. This is the smallest
time-bounded alpha compromise that restores full GROBID ingestion without
changing the parser, accepting a lower-fidelity substitute, or creating a
Python/JVM bridge.

## ADR-046 — Parser-grounded questions require current hybrid retrieval

**Decision:** A parser-grounded answer is eligible only when the active corpus
has a current hybrid lexical/dense/vector generation. Activation creates a
durable index-refresh request, and the desktop worker consumes that queue
automatically. A missing or stale generation causes abstention rather than a
direct extractive bypass.

Within the selected paper boundary, accepted evidence objects are ranked by
question intent. A title match selects the paper but does not make every
object relevant. Abstract/method centrality is limited to method and overview
questions; formula, experiment, result, data, and limitation questions retain
intent-specific ranking. Unsupported content terms must produce no accepted
evidence and therefore abstain.

Three deterministic evidence views—direct relevance, coverage/diversity, and
qualification/conflict—are recorded before answer construction. At most one
bounded, local, high-reasoning source-adjudication request may compress those
views. Its output must pass the response schema and deterministic citation,
numeric, operator, qualification, attribution, and no-inference guards.
Unavailable, over-budget, or invalid model output is visibly rejected and
falls back to an exact cited source excerpt. The fallback is not labeled as
successful model adjudication.

Interactive source questions target 60 seconds. The local generation request
is bounded below that target and the API retains an unconditional 120-second
hard boundary. Ingestion remains GROBID plus selective Docling; the frozen
Windows package must pass a Docling helper canary so a fast GROBID-only
substitution cannot be shipped unnoticed.

**Why:** The alpha.2 package excluded the Docling runtime, left index refresh
work unconsumed, and allowed a centrality-biased direct-source shortcut.
Together those defects made ingestion implausibly fast and could repeat the
method answer for unrelated prompts. Requiring the indexed route, separating
paper identity from evidence relevance, and making every fallback explicit
restores the intended high-trust retrieval contract without reintroducing
semantic re-extraction or scientific inference.

## ADR-047 — Installation preserves data; library reset is explicit

**Decision:** Application upgrades, reinstalls, and uninstalls preserve the
per-user research library by default. The installer must not silently erase
papers merely because application binaries changed.

The Library page provides a separately confirmed danger-zone reset. The user
must type `RESET LIBRARY`. Reset is scheduled rather than executed inside the
running server; on the next launch, before SQLite or the worker opens library
state, the launcher removes the library database and its WAL files, registered
PDFs, page renders, staged work, and all indexes. Downloaded-model selection,
logs, and explicit exports remain. A completion receipt is written to the
local logs directory. An invalid or unsupported reset marker fails closed.

**Why:** Preserving data is the correct upgrade default, but alpha.3 exposed
that this could make a newly installed build appear to ship with an old paper.
A restart-bound reset avoids deleting an open database or racing an ingestion
worker, while exact typed confirmation prevents an ordinary navigation mistake
from destroying a research library.

## ADR-048 — Contextual answers use one model call behind an atomic evidence ledger

**Decision:** Accepted parser-grounded evidence is arranged into three
deterministic views before generation: direct relevance, coverage/diversity,
and qualification/conflict. One bounded local high-reasoning request may turn
those views into a concise contextual answer. The model does not create or
adjudicate evidence.

Every generated sentence is persisted as one atomic claim attributed to one
paper. Every citation includes an exact contiguous supporting quote from its
accepted evidence object. Before rendering or persistence, deterministic guards
reject citations outside the ledger, cross-paper support, changed numbers,
unsupported interpretation, altered negation or result direction, removed
qualifications, non-verbatim support, duplicate claims, and insufficient source
anchoring. Rejected, unavailable, or over-budget generation falls back to exact
paper-attributed excerpts and is labelled as fallback rather than contextual
synthesis.

The request uses dynamic 4–8K context, at most 2,048 combined reasoning and
output tokens, high
reasoning, and the existing query-time boundary. SQLite schema version 22 stores
the contextual/extractive mode and supporting quote so the rendered answer can
always be reconstructed from its atomic ledger.

**Why:** Exact excerpts are trustworthy but often make poor answers. Free-form
multi-agent synthesis would improve prose at excessive latency and weaken the
support boundary. Deterministic views plus one contextualizer preserve a useful
summary while keeping evidence selection, claim acceptance, attribution, and
fallback behavior auditable and local.
