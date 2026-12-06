# P2.7B — Alpha recovery: dependable local generation and deployment

Status: **in progress; A4 trust/presentation contract and bounded A2 candidate
adapter foundation implemented; blocks the next alpha build**

## Goal

Restore the product promised by the alpha: a high-trust, local, promptable
research database that performs rigorous parser-grounded ingestion, hybrid
retrieval, and useful citation-bound contextual summarization.

The current evidence-first ingestion and retrieval architecture remains the
baseline. P2.7B does not reintroduce whole-document language-model extraction
and does not replace the existing BGE-M3/LanceDB lexical, dense, and vector
index without separate retrieval evidence. The immediate defects are:

- the selected Qwen generation profiles do not reliably complete contextual
  summarization and atomic-ledger adjudication;
- safe extractive fallback has therefore become the normal supported-query
  response instead of an exceptional recovery path;
- GROBID's Docker lifecycle has failed or exceeded reasonable startup time on
  tester machines despite passing development-machine tests;
- the Library presents raw parser payloads as if they were evidence
  descriptions, includes unlocated bibliography fragments among accepted
  source objects, and can route a page-less object to page 1;
- Setup and Library state can imply that work is complete while corpus
  indexing is still pending; and
- deployment validation has not reproduced enough true cold-machine,
  slow-start, interrupted-dependency, and ordinary desktop lifecycle
  conditions.

P2.7B is complete only when a fresh unsigned Windows alpha performs real
contextual generation on supported questions, abstains on unsupported
questions, exposes honest parser/index/model state, and survives clean-machine
installation and restart testing.

## Product boundary

The trust and inference boundaries do not change:

1. I1 uses the certified parser stack to produce immutable source objects.
2. I2 admits parser-grounded candidates deterministically with zero model
   requests during normal ingestion.
3. I3 verifies source fidelity deterministically and routes ambiguity to human
   review; it does not interpret the paper.
4. I4–I6 activate accepted objects and build a current local hybrid index.
5. Query transformation and hybrid retrieval may nominate evidence but cannot
   create evidence.
6. Three deterministic evidence views feed one bounded, local,
   high-reasoning contextual generation request.
7. The deterministic atomic ledger, citation guards, and automatic review
   accept supported statements or fail closed.

The model may summarize and contextualize what the selected papers explicitly
state. It may not infer mechanisms, judge scientific validity, resolve
conflicts, recommend action, or perform an implicit meta-analysis.

## Candidate generation models

These are candidates, not certified defaults:

| Profile | Candidate | Initial Ollama artifact | Reason for evaluation |
| --- | --- | --- | --- |
| Portable / approximately 8 GiB | Phi-4 Mini | `phi4-mini:3.8b-q4_K_M` | Small local footprint and latency-oriented instruction following |
| Standard / approximately 16 GiB | Granite 3.3 8B | `granite3.3:8b` | Explicit RAG, summarization, question-answering, extraction, and structured-reasoning focus |
| Workstation / approximately 32 GiB | Mistral Small 3.2 24B | `mistral-small3.2:24b-instruct-2506-q4_K_M` | Stronger precise instruction following and structured output at workstation scale |

The registry must pin the resolved digest, quantization, license metadata,
minimum Ollama version, context budget, output budget, and prompt adapter.
Download size is not treated as runtime-memory certification. A candidate is
not offered as active merely because Ollama can pull or load it.

Users install one recommended model by default. The existing install-one,
install-all, and install-later flows remain, but an uncertified model is
labelled as such and cannot silently replace a certified profile.

Implementation status (2026-08-01): the three candidates now have a separate
`p2.7b-generation-candidates-v1` registry with hardware tier, exact Ollama tag,
quantization, expected download size, registry digest prefix, license,
context/output bounds, reasoning invariant, and prompt-adapter identity. They
remain separate from the currently selected Qwen profiles, so adding the
registry cannot silently replace a user's installed model. A custom local
candidate resolves to the native loopback Ollama transport, uses the common
strict schema, clamps working context to 4–8K and output to 2,048 tokens, and
records the complete candidate manifest in request controls. Granite receives
its documented `control: thinking` message; Phi and Mistral receive the shared
high-rigor source/ledger instruction without sending an unsupported native
thinking flag.

This is benchmark plumbing, not certification. The full installed artifact
digest must be resolved from Ollama before scoring. Phi's published minimum is
recorded; Granite and Mistral remain explicitly blocked on clean-machine
minimum-version preflight rather than inventing a version. No candidate has
replaced an offered profile, and none may do so until A1 and the exact-artifact
hardware gates pass.

## Workstreams

### A1 — Fixed generation and adjudication benchmark

- Freeze a source-grounded prompt suite covering method, result, limitation,
  experiment, formula, definition, follow-up, cross-paper comparison,
  negative scope, and unsupported questions.
- Use identical accepted evidence, deterministic views, ledger guards, and
  output schema for every candidate.
- Include paraphrases and unrelated prompts that detect the former
  repeated-Adam-method-answer failure.
- Score contextual relevance, evidence completeness, attribution, exact
  citation support, numeric/operator/negation preservation, qualification
  preservation, schema validity, abstention, wall time, token use, and peak
  process/system memory.
- Manually audit every promotion output against the cited PDF evidence.
- Preserve failed, timed-out, malformed, and fallback attempts in the report.

### A2 — Profile-specific generation adapters

- Keep one common application contract while allowing narrowly scoped
  model-specific chat templates, structured-output strategy, stop conditions,
  and reasoning controls.
- Keep reasoning effort high on every generation call, but bound evidence
  context and output so hidden reasoning cannot consume the entire interactive
  budget.
- Start with dynamic 4–8K evidence context and at most 2,048 combined reasoning
  and answer tokens; enlarge only when a measured retrieval or completeness
  gain still fits the latency and memory gate.
- Reject invalid or incomplete output without attempting an unbounded retry.
- Preserve exact prompt, model digest, controls, timing, and rejection reason
  in query provenance.

### A3 — Paper-by-question answerability

- Parse the preserved user question into explicit intents, required answer
  slots, conjunctions, paper scope, and completeness terms such as `each`,
  `all`, and `compare`.
- After hybrid retrieval, build a deterministic paper-by-required-slot
  answerability matrix. Every cell records `supported`, `unsupported`, or
  `uncertain`, the qualifying evidence IDs, and an inspectable reason.
- Treat lexical, dense, transformation, and fusion scores as nomination
  signals only. A shared word such as `result`, `data`, or `performance` is
  not sufficient evidence that the passage answers that intent.
- Require intent-specific support:
  - results must be an author-reported outcome, comparison, metric, or clearly
    stated finding rather than a section outline or incidental mention;
  - datasets must be named and connected to the authors' own use or
    evaluation;
  - conjunctive dataset-and-performance questions must satisfy both slots with
    compatible evidence;
  - limitations must be author-stated limitations or qualifications;
  - formulas must be accepted formula objects or visibly mathematical
    expressions; and
  - methods must describe the proposed procedure, framework, technique, or
    explicit argument rather than generic background.
- Reject headings, dangling figure/table references, incomplete sentences,
  and vague statements that omit the requested fact.
- If no paper satisfies the required slots, abstain. For partial multi-paper
  support, return only supported papers and identify the missing retrieval
  coverage. Questions requiring `each`, `all`, or a complete comparison fail
  closed when required paper coverage is incomplete.
- Persist the answerability matrix and use only its qualified evidence to
  construct the three deterministic views.

### A4 — Evidence quality and Library presentation

Implementation status (2026-08-01): the core A4 trust/presentation contract is
implemented.
Migration `0023_evidence_presentation.sql` adds derived, replaceable navigation
metadata without changing immutable evidence. A deterministic policy now
separates source fidelity from answer eligibility, classifies bibliography and
low-information fragments, excludes exact same-paper duplicates from answers,
and requires truthful page/coordinate anchors for ordinary answer evidence.
Activation, application startup, review decisions, and corpus-index rebuilds
refresh that metadata without any per-object model requests.

The Library now shows deterministic card titles, separate source-fidelity,
answer-eligibility, and pending-review states, expandable exact source text,
truthful section/page context, eligibility and object-kind filters, and no
invented page-1 link. Answer citations, Library cards, evidence inspectors, and
legacy claim review links share the same PDF viewer. It converts stored
`pdf_units_top_left` boxes into responsive percentage overlays, supports
multi-box and multi-page anchors, scrolls to the first region, preserves the
evidence ID across page navigation, and reports `Exact region unavailable`
instead of estimating a location.

The ordinary Review page now includes active-corpus parser-review batches and
reconciles pending parser tasks, `needs_review` evidence objects, linked tasks,
and unmaterialized parser risks independently. It uses the existing auditable
decision API; decisions refresh derived eligibility and schedule the existing
index-refresh path. Reviewers can now select a linked evidence object, inspect
its exact source, correct its displayed source text and structured payload, and
save a human-authority successor without overwriting parser output. Multi-link
tasks require an explicit target. Empty text, invalid structured JSON, and
unlinked targets fail closed.

Review, Setup, and machine-readable alpha readiness now consume the same
active-corpus summary for pending parser tasks, evidence objects needing
review, linked tasks, and unmaterialized parser risks. Contract tests prevent
those three surfaces from silently diverging. The responsive coordinate
transform is independently covered at ordinary and 2× render sizes, landscape
page geometry, page filtering, and page-edge clamping; overlays remain
percentage-based above the rendered page image.

Still open in A4 are the optional bounded source-validated description pass
and representative-PDF visual validation for rotated pages and supported crop
boxes. The latter must confirm that the parser's persisted normalized page
geometry and the isolated renderer agree; no crop/rotation offset may be
guessed in the UI. These remaining gates, plus A1–A3 and A5–A7, mean this
implementation does not mark P2.7B or the next alpha ready.

The installed Alpha 4.1 Library was audited read-only on 2026-07-31. Its three
active papers contain 535 accepted source objects and 27 objects awaiting
review. All 535 accepted objects resolve to an existing immutable parser
locator, and every available evidence page agrees with the locator page.
However, 191 accepted objects (35.7%) have neither a page nor coordinates.
All 191 are generic `note` objects: 167 resemble bibliography entries by
containing a publication year, while the remaining 24 include low-information
fragments such as `arXiv preprint`, `Technical report`, and conference
proceedings labels. The accepted set also includes two prose objects whose
entire content is `...`, five exact-duplicate text groups spanning 16 objects,
and several headings or labels that are not independently useful evidence.

The Library currently has no separate evidence description. It renders the
immutable parser `display_text` as the card's prominent prose. This content is
source-faithful, but a raw excerpt, table linearization, caption, heading, or
bibliography record is not necessarily a useful description of what the
object contributes. A page-less item is displayed as `p.?`, while its evidence
inspector currently constructs a page-1 PDF link. That fallback is misleading
and must be removed.

This occurred because the parser-grounded realignment correctly removed
sentence-by-sentence LLM extraction, but the old Library presentation was not
given a replacement navigation layer. I2 now preserves parser objects directly
and sets `display_text` to their source content; the current active
parser-grounded extractions have no `navigation_summary`. The UI consequently
reuses `display_text` as both the object's content and its apparent
description. This is not evidence that I1 lost the paper text. It is a missing
separation between immutable evidence, human-readable navigation metadata,
and optional non-evidence description.

The same audit found a second presentation break: the active corpus contains
48 pending parser-review items—2 critical, 35 high, and 11 medium—but the
user-facing `/review` page shows none of them. That page queries only legacy
excluded generated claims, and parser-grounded I2 creates no such claims.
Twenty-one pending parser-review items are linked to 27 `needs_review`
evidence objects; the other 27 tasks describe missing-object, coverage,
coordinate, or reconciliation risks that may not have a materialized evidence
object to link. Parser-review list, batch, and decision APIs exist, but no
ordinary user-facing workflow exposes them.

- Keep immutable source content separate from navigation metadata. Never
  rewrite, replace, or present a generated summary as the evidence itself.
- Add a deterministic evidence-card descriptor using object kind, section
  path, page range, caption/label, and a bounded source excerpt. If a concise
  contextual description is later model-generated, label it `Not evidence`,
  retain the raw excerpt beside it, and require source-support validation.
- Adopt an explicit evidence-card contract:

  | Field | Required behavior |
  | --- | --- |
  | Card title | A concise deterministic label such as `Method · Pre-training procedure`, `Result · SQuAD evaluation`, or `Figure 2 · Input representation`, derived from verified kind, section path, and caption/label—not copied from the full excerpt |
  | What this contains | At most two source-bounded navigation sentences explaining the object's topic and role; visibly labelled `Description · not evidence` and omitted rather than guessed |
  | Exact source excerpt | The unchanged parser content, clearly labelled `Exact source text`, initially bounded for readability and expandable in full |
  | Source context | Paper, section path, truthful page range, object kind, and a working original-PDF link when an anchor exists |
  | Trust state | Separate badges for source fidelity, answer eligibility, and pending human review |

- Do not make one model request per evidence object. Produce useful
  deterministic titles during activation/indexing. If richer descriptions are
  enabled, create them in one bounded local per-section or per-paper
  navigation pass, cache them separately from evidence, retain supporting
  evidence IDs, and fail back to the deterministic label when validation or
  resource budgets fail.
- Validate every optional description against its cited source object for
  topic, semantic role, named entities, numbers, negation, and qualifications.
  A description that merely repeats the excerpt, is generic (`This section
  discusses...`), misstates the object's role, or introduces unsupported
  interpretation is rejected and not displayed.
- Classify references and bibliography entries explicitly rather than
  admitting them as generic notes. Keep them searchable through a dedicated
  bibliography surface when useful, but exclude them from ordinary answer
  evidence and the primary accepted-evidence list.
- Require page and coordinate anchors for answer-eligible objects. An
  explicitly supported document-level object may use a truthful
  `document-level; no page anchor` locator, but must never link to an invented
  page.
- Reject or quarantine empty, punctuation-only, ellipsis-only, detached
  heading, dangling label, publisher-only, and other non-propositional
  fragments. De-duplicate exact same-paper objects without erasing their
  provenance.
- Validate that the displayed kind, section path, page, excerpt, canonical
  payload, and immutable source locator agree. Table cards must distinguish
  caption from linearized cells; figure cards must distinguish caption from
  extracted labels.
- Show `Accepted`, `Needs review`, `Reference`, and `Excluded from answers` as
  distinct concepts. `Accepted` continues to mean source fidelity only, never
  scientific validity or answer relevance.
- Add per-paper evidence-quality totals and filters so a researcher can see
  page-anchored answer evidence, tables, figures, footnotes, references,
  review items, and excluded fragments without scrolling through one
  undifferentiated list.
- Make every page-anchored evidence link open the original PDF page with the
  exact stored evidence regions highlighted. Pass the evidence-object ID in
  the link, resolve only boxes belonging to that paper and immutable source
  locator, group multi-line boxes by page, and scroll the first highlighted
  region into view.
- Render highlights as a responsive overlay above the page image. Transform
  the stored `pdf_units_top_left` coordinates using the source page dimensions,
  crop/rotation metadata, and the image's current rendered dimensions so the
  highlight remains aligned through zoom, resize, high-DPI rendering, and
  different Windows display scaling.
- Support multi-box and multi-page evidence with clear previous/next evidence
  controls. Tables, figures, formulas, and prose may use distinct accessible
  outline styles, but colour must not be the only indication. Provide a
  keyboard-focusable highlight, a visible `Highlighted source` label, and a
  show/hide toggle so the underlying text remains readable.
- Reuse the same highlighted inspector from Library cards, answer citations,
  and review tasks. Do not implement separate coordinate logic for each UI
  surface.
- When an object has a valid page but no usable bounding box, open the truthful
  page with `Exact region unavailable` rather than highlighting an estimated
  text match. When it has no page anchor, disable the PDF-page action and
  explain why; never substitute page 1.
- Replace the split review experience with one user-facing review workbench.
  It must include parser-review batches as well as any excluded legacy claims,
  while retaining their distinct decision semantics.
- Reconcile and display four counts independently: pending parser tasks,
  `needs_review` evidence objects, linked review/evidence relationships, and
  unmaterialized parser risks. Do not imply these are one-to-one counts.
- Group parser tasks by paper, page range, review dimension, and compatible
  source region; prioritize critical then high severity and show the parser's
  reason, recommended action, source preview, and original PDF link.
- Support accept, edit, reject, and resolve through the existing auditable
  parser-review decision path. A decision must update linked evidence state,
  retain its event history, schedule index refresh when necessary, and
  disappear from the pending count without deleting the source record.
- Never show `No excluded claims need review` as an all-clear while pending
  parser-review tasks exist. Library, Review, Setup, and readiness reporting
  must agree on the same active-run counts.

### A5 — Contextual answer path

- Retain the three deterministic evidence views: direct relevance,
  coverage/diversity, and qualification/conflict.
- Make one bounded contextual synthesis/adjudication request rather than three
  independent prose generations plus another model adjudicator.
- Convert the response into single-paper atomic claims and require an exact
  contiguous support quote for every citation.
- Run deterministic ledger and citation guards before rendering.
- Keep extractive fallback as a visible safety mechanism, not as evidence that
  a generation profile works.
- Prevent stale, cached, example, or fixed-question answers from entering a
  new query path.

### A6 — Parser deployment decision

- Reproduce the current GROBID failure modes on clean Windows environments:
  absent/stopped Docker, absent image, slow image pull, cold model load,
  health success followed by full-text failure, background disconnect,
  sleep/resume, restart, and repeated paper ingestion.
- Benchmark the locked GROBID plus selective-Docling path against Docling
  standalone and credible local GROBID alternatives using the same source PDFs
  and parser fidelity measures.
- Compare prose structure, metadata, bibliography, tables, formulas,
  coordinates, precision/recall, review burden, latency, memory, installation
  size, and failure recovery.
- Do not remove GROBID or silently downgrade parsing because an alternative is
  faster. A replacement requires explicit fidelity evidence and a new
  architecture decision.
- If Docker-backed GROBID remains, make startup a supervised state machine
  with bounded progress phases, logs, cancellation, retry classification, and
  a real full-text readiness probe.

### A7 — Honest application state and recovery

- Distinguish `uploaded`, `parsing`, `verifying`, `activating`, `indexing`,
  `ready`, `needs review`, and `failed`.
- Never display ingestion as complete while the active corpus index is missing
  or stale.
- Disable or clearly gate prompting until a current hybrid index exists.
- Show the active parser mode, generation profile, model availability,
  indexing generation, and any degraded/fallback state.
- Preserve per-paper deletion and full-library reset behavior across upgrades.
- Turn parser, model, and indexing errors into actionable recovery guidance
  without hiding raw diagnostic details.

### A8 — Deployment certification

- Build from an exact source commit and pin all model and parser artifacts by
  digest.
- Test a clean Windows current-user install with no prior library, Ollama
  models, GROBID image, application configuration, or cached index.
- Exercise install-one, install-all, install-later, interrupted model download,
  interrupted parser download/start, interrupted ingestion, index rebuild,
  application restart, host restart, upgrade with preserved data, per-paper
  deletion, and full reset.
- Run at least ten fresh upload-to-query trials across multiple real PDFs,
  including multi-paper and unsupported questions.
- Capture request counts, retries, fallbacks, wall time, memory, parser
  lifecycle, model digest, index generation, and off-device request count.
- Require local-only operation after user-initiated dependency downloads.

## Acceptance gates

P2.7B may produce the next alpha only when all of the following hold:

1. Normal I1–I3 ingestion retains the evidence-first, no-LLM-reparse contract.
2. Every supported benchmark question retrieves relevant accepted evidence and
   returns a query-specific contextual answer with correct paper attribution.
3. Every query persists a complete paper-by-required-slot answerability matrix;
   lexical overlap alone cannot make a passage answer-eligible.
4. Every rendered factual statement passes the atomic-ledger and exact-citation
   guards; unsupported statements are never repaired or silently retained.
5. Unsupported and negatively scoped questions abstain. Partial multi-paper
   support is disclosed, while incomplete `each`, `all`, or strict-comparison
   requests fail closed.
6. No prompt returns a cached or fixed answer from another question.
7. The selected profile produces valid contextual output in at least 9/10
   fresh supported trials, with no required scenario failure. A fallback-only
   profile is not certified.
8. Interactive queries target 60 seconds and terminate unconditionally by
   120 seconds. The second minute is used only when recorded retrieval,
   coverage, or contradiction-resolution progress justifies it.
9. Each profile stays within its declared system-memory boundary with no
   remote execution or hidden model fallback.
10. Parser startup and real PDF processing pass ten forced-cold and ten ordinary
   lifecycle trials on clean Windows environments, or the parser path remains
   explicitly blocked instead of being shipped as ready.
11. The UI reports parsing, review, activation, indexing, model readiness,
    fallback, and failure states truthfully.
12. Every answer-eligible evidence object has a truthful source locator and
    valid page/coordinate anchor; no missing-page object links to page 1.
    Bibliography records and low-information fragments are not presented as
    ordinary accepted answer evidence.
13. Evidence cards distinguish immutable source content from deterministic
    navigation metadata and any explicitly labelled, source-validated
    `Not evidence` description. Kind, section, page, payload, and locator
    consistency tests pass.
14. No evidence card uses raw `display_text` as its title or silently treats
    an excerpt as a description. Titles identify topic and source role;
    optional descriptions pass source-support checks and remain visibly
    separate from the expandable exact source text.
15. Evidence-card generation adds no per-object model loop and remains within
    the declared ingestion budget on portable hardware. Missing or rejected
    descriptions degrade to accurate deterministic labels, never vague filler
    or an invented summary.
16. Every answer citation, Library evidence link, and review item with stored
    coordinates opens a shared PDF inspector with the exact evidence regions
    highlighted. Multi-line and multi-page anchors remain aligned across
    resize, zoom, high-DPI scaling, page rotation, and supported crop boxes.
17. Missing-coordinate and missing-page cases are represented honestly, with
    no text-search approximation and no page-1 fallback. Highlight controls
    are keyboard accessible and remain understandable without colour.
18. The user-facing Review workbench exposes every pending parser-review batch
    on the active corpus, including risks without a materialized evidence
    object. Its task, evidence-object, linkage, and severity totals reconcile
    exactly with the database and readiness report.
19. Parser-review decisions are auditable, update linked evidence correctly,
    refresh the active index when required, and survive application restart.
    An empty-state message is permitted only when both parser and legacy claim
    queues are empty.
20. Package installation, dependency bootstrap, interruption/recovery,
    restart, deletion, and reset gates pass from the built artifact.
21. The fixed prompt oracle specifies expected outcome, required slots,
    supported and unsupported papers, qualifying evidence, and forbidden
    claims. A response cannot pass through a single keyword match or citation
    count.
22. The full automated suite, targeted live integration suite, lint/import
    checks, and `git diff --check` pass.

## Deliverables

- a versioned generation-candidate benchmark and exact-artifact report;
- one certified model mapping for each hardware profile that actually passes,
  with failures left uncertified;
- a parser comparison and deployment decision report;
- an updated generation-profile registry and model-management UI;
- a versioned evidence-quality audit plus truthful, source-faithful Library
  evidence cards and filters;
- a shared, accessible PDF evidence inspector with exact coordinate overlays;
- one reconciled, severity-aware parser and claim review workbench with
  auditable decisions;
- observable parser and indexing lifecycle states;
- a clean-machine deployment stress report;
- updated architecture, alpha-readiness, package, support, and release notes;
  and
- a newly built unsigned alpha artifact only after every release-blocking gate
  passes.

## Explicitly deferred

- new parser feature development unrelated to deployment blockers;
- new human-gold annotation;
- contrastive retriever training and the broader P2.8 retrieval program;
- scientific interpretation, conflict resolution, recommendations, or
  automated conclusions;
- production promotion and code signing; and
- broad UI redesign beyond truthful state, recovery, and setup usability.
