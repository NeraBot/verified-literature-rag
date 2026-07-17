# Design implementation checklist

Status legend: `[x]` implemented and verified, `[~]` foundation present or in
progress, `[ ]` planned. Section references point to the revised design v1.1.

## Phase 1 — trustworthy single-paper core (§10)

- [~] I0 upload validation, hashing, and duplicate detection (§4.1)
  - [x] signature and declared MIME validation
  - [x] sanitized metadata filename and generated storage path
  - [x] configurable size and page-count limits
  - [x] streaming SHA-256
  - [x] race-safe exact duplicate detection
  - [x] probable DOI/title duplicate gate; title matches can be overridden,
    while a matching DOI cannot create a second paper
  - [ ] processing-time limit (applies when parser execution begins)
- [~] document versions and page mapping (§3.1, §4.2)
  - [x] immutable source document registration
  - [x] corpus-wide source-hash identity
  - [x] immutable parser-run identity and versioned canonical TEI
  - [x] GROBID full-text client and paragraph/source-coordinate page map
  - [x] parsed references and table-region registration
  - [ ] OCR fallback and page-image rendering
  - [ ] vision-based structured table cells
- [~] durable single-worker runs (§3.2, §2.3)
  - [x] run and step schema, leases, checkpoints, pause/cancel flags
  - [x] guarded durable run transitions
  - [x] I0 checkpoint and queued I1 handoff
  - [x] atomic worker leases, renewals, step attempts, and expiry recovery
  - [x] one-step worker entry point with supported-stage filtering
  - [ ] supervised continuous worker loop and SSE activity stream
  - [ ] pause/resume/cancel service operations
- [~] stable claims, evidence, and attributes (§3.3–§3.6)
  - [x] authoritative forward-compatible schema
  - [x] immutable claim revisions and lineage fields
  - [x] exact-document evidence anchors and many-to-many claim evidence
  - [x] verified attribute records
  - [ ] I2 schema-constrained extraction
  - [ ] I3 existence, anchoring, faithfulness, context, and hedge checks
- [~] staged activation (§2.2, §4.7)
  - [x] active-run pointer and staged/active run states
  - [x] future index artifact manifest fields
  - [ ] selected index adapter and staged writes
  - [ ] integrity check and atomic activation service
- [ ] fast verified lookup (§5.1–§5.2)
- [~] Upload, Library, and evidence inspector UI (§14)
  - [x] minimal upload HTTP endpoint
  - [ ] HTMX upload/progress view
  - [ ] Library and shared evidence inspector
- [~] fact, table-fact, and qualifier goldens (§7)
  - [x] golden/evaluation provenance schema
  - [ ] labelled smoke corpus and harness

## Later phases retained in the schema

- [~] Phase 2 retrieval and measured coverage: chunk/index artifacts are derived;
  active-run filtering remains the visibility boundary.
- [~] Phase 3 synthesis and review: query runs, answer claims, corrections, and
  event history have stable foreign-key targets.
- [~] Phase 4 contradictions and inbox: claim/evidence join tables preserve
  disagreement at claim granularity.
- [~] Phase 5 maintenance: immutable config versions, pattern events, tombstone
  fields, and evaluation provenance are present.

## Verification gates for this increment

- [x] migrations are ordered, idempotent, and checksum-verified
- [x] every connection enables foreign keys, WAL, and a busy timeout
- [x] pending uploads cannot appear as active papers
- [x] a run cannot skip directly from queued to staged/active
- [x] rejected or duplicate uploads leave no registered partial records
- [x] registered PDF paths use stable application IDs, not user filenames
- [x] a crashed worker lease produces a failed attempt and safe requeue/recovery state
- [x] I1 cannot checkpoint unless every body chunk and table has an in-page source anchor
- [x] future evidence and extractions identify an immutable parse, not only PDF bytes
- [x] test coverage cannot regress below 85% without failing the suite
