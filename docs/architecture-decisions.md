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
