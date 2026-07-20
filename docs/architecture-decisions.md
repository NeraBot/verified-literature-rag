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
