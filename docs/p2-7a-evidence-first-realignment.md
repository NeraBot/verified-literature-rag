# P2.7A — Evidence-first retrieval and summarization realignment

Status: **implementation complete; alpha promotion blocked on stress rerun**

## Goal

Realign the application around its primary purpose: a high-trust, local,
promptable research database that retrieves and faithfully summarizes what
papers contain. Scientific interpretation, causal inference, reconciliation of
conflicting findings, and judgment about validity remain human responsibilities.

The system must be excellent at:

- rigorous document parsing;
- source-fidelity verification and review routing;
- local lexical and semantic retrieval;
- citation-bound summarization;
- qualification, attribution, numeric, table, and formula preservation;
- transparent abstention when the retrieved source is insufficient; and
- equivalent evidentiary safeguards across accessible hardware profiles.

The system is not an autonomous researcher and must not present generated
interpretation as verified scientific knowledge.

## Product contract

The authoritative pipeline is:

1. **I1 parse:** produce immutable prose, section, table, formula, figure,
   note, relationship, coordinate, and source-reference objects.
2. **I2 admit:** deterministically check that parser objects are complete,
   checksum-bound, canonical where required, and suitable for verification.
3. **I3 verify and route:** verify fidelity to the immutable source; accept,
   quarantine, or send ambiguous objects to human review.
4. **Store and index:** expose accepted evidence objects through local lexical
   and vector channels while retaining exact provenance and review state.
5. **Retrieve:** nominate a bounded source set using hybrid retrieval,
   transformation, and reranking. Retrieval scores never become evidence.
6. **Summarize:** compress only explicit source content. Every factual summary
   statement must cite one or more accepted evidence objects.
7. **Guard and present:** verify citations, attribution, qualifications,
   numbers, operators, and source boundaries. Omit unsupported content or
   abstain.

Normal ingestion must not run a whole-document language-model extraction.

## Trust vocabulary

- **Source-faithful:** the stored object accurately represents content and
  location in the paper.
- **Accepted evidence object:** a parser object that passed deterministic
  source-fidelity gates or an append-only human review.
- **Needs review:** an object whose structure, canonical form, coordinates, or
  source relationship is ambiguous.
- **Quarantined:** an object that cannot support retrieval summaries until
  corrected or accepted by review.
- **Citation-bound summary:** generated compression in which every factual
  statement is entailed by its cited evidence objects.
- **Not established:** scientific truth, external validity, causality, or a
  conclusion not explicitly stated by the cited source.

User-facing language must not use “verified” to mean scientifically true.
“Source-faithful,” “reviewed,” and “citation-bound” are the preferred labels.

## Workstreams

### R1 — First-class evidence-object schema

- Add a stable evidence-object identity for every indexable I1 object.
- Store object kind, canonical payload, parse and document identities, page and
  coordinate locators, source hash, verification state, review state, and
  supersession history.
- Preserve prose, tables, formulas, figures, notes, and relationships without
  converting them into speculative semantic claims.
- Make reviewer corrections append-only and retain the original parser object.
- Keep legacy semantic claims readable for provenance, but do not require them
  for activation or answering.

### R2 — Deterministic I2 admission

- Keep normal I2 model-free.
- Validate parse identity, source checksums, required fields, page ranges,
  coordinate bounds, canonical selection, duplicate suppression, and supported
  object kinds.
- Produce an explicit accepted/review/quarantined inventory.
- Make retries idempotent and resumable without rerunning I1.
- Record object counts, rejection reasons, wall time, memory, and zero model
  requests.

### R3 — Source-fidelity I3 and review routing

- Replace semantic-claim verification as the default I3 responsibility.
- Verify exact payload/source correspondence, coordinate and page anchoring,
  reading-order integrity, table structure, formula structure, relationship
  endpoints, qualifications, and critical numeric/operator fidelity.
- Automatically accept mechanically provable objects.
- Send only genuinely ambiguous objects to the review queue.
- Permit bounded local-model assistance for an ambiguous review suggestion,
  but never let that suggestion independently promote an object.
- Deprecate whole-document semantic re-extraction from the normal product flow.

### R4 — Evidence-object activation and indexing

- Activate accepted evidence objects atomically.
- Index canonical prose, tables, formulas, figures, notes, and relationships in
  independent lexical and dense channels where appropriate.
- Exclude quarantined objects from answer-supporting retrieval.
- Allow needs-review objects to appear only in clearly labelled inspection
  views, never as accepted answer evidence.
- Preserve index-generation identity, embedding provenance, source hashes, and
  rollback behavior.

### R5 — Query-time evidence ledger

- Assemble a temporary query ledger directly from retrieved accepted evidence
  objects.
- Retain the original question, transformed retrieval queries, rankings,
  reranker decisions, exclusions, and coverage diagnostics as provenance.
- Keep query transformation, bi-encoder retrieval, cross-encoder reranking,
  and future contrastive adaptation nomination-only.
- Require explicit paper attribution for multi-paper summaries.
- Report differing source statements without deciding which one is correct.

### R6 — Citation-bound summarization

- Define a strict output schema that maps every factual statement to accepted
  evidence-object identifiers.
- Instruct the local model to summarize explicit content only and forbid
  extrapolation, causal inference, recommendation, validity judgment, or
  conflict resolution.
- Deterministically check citation existence, source boundaries, attribution,
  qualifications, negation, numbers, units, comparators, and operators.
- Preserve direct table and formula payloads when prose paraphrase would lose
  structure.
- Remove unsupported statements or abstain; never repair them by inventing a
  new interpretation.
- Keep generation bounded by the 60-second soft target and unconditional
  120-second cutoff.

### R7 — Human-facing review and evidence inspection

- Give reviewers the original source view, parser object, canonical payload,
  coordinates, validation failures, and proposed correction together.
- Support accept, correct, quarantine, and supersede actions with append-only
  provenance.
- Let users open every summary citation at the exact source location.
- Clearly distinguish source-faithful, human-reviewed, needs-review, and
  quarantined states.
- Present “the paper reports” summaries rather than authoritative scientific
  conclusions.

### R8 — Access-equity and local-first invariants

- Make normal ingestion generation-free on all profiles.
- Keep the same evidence inventory, retrieval boundary, deterministic guards,
  review rules, and abstention policy on 8, 16, and 32 GiB profiles.
- Allow hardware to change embedding/generation latency and summary fluency,
  not what counts as evidence.
- Prefer deterministic extractive summarization for accepted single- and
  multi-paper evidence. Keep one bounded resident local model available only
  for explicitly enabled compression or optional review assistance.
- Record off-device request count and require it to remain zero.
- Retain install-one, install-all, and install-later model flows.

### R9 — Compatibility and migration

- Preserve existing parser, gold, review, legacy extraction, and answer
  artifacts unchanged.
- Migrate active parser-grounded records into first-class evidence objects
  without inferring missing semantics.
- Keep legacy semantic claims inspectable and attributable to their original
  extraction and verification policies.
- Do not silently relabel legacy semantic claims as source-faithful parser
  objects or vice versa.
- Rebuild corpus indexes atomically after migration.

### R10 — Evaluation and release gates

Evaluate the system on:

- accepted-object source fidelity;
- review-routing precision and recall;
- paper and evidence retrieval recall;
- citation precision and locator correctness;
- attribution and qualification preservation;
- numeric, unit, comparator, and formula fidelity;
- safe abstention on insufficient evidence;
- absence of unsupported inference;
- ingestion and query latency;
- peak memory and profile parity; and
- off-device request count.

Use existing immutable parser artifacts and focused development fixtures for
this milestone. Do not edit or infer evaluation gold. Checksum-disjoint human
gold remains a later production-promotion gate rather than a prerequisite for
implementing the realignment.

## Acceptance gates

The milestone is complete only when:

1. normal ingestion makes zero language-model requests and never reparses the
   document after I1;
2. every indexable parser object has an explicit accepted, needs-review, or
   quarantined state with immutable provenance;
3. ambiguous objects enter the review queue and cannot support answers before
   acceptance;
4. accepted prose, table, formula, note, figure, and relationship objects are
   indexed without losing canonical structure;
5. every factual summary statement cites accepted evidence objects and passes
   deterministic source-fidelity guards;
6. multi-paper summaries preserve attribution and report differences without
   resolving them;
7. unsupported questions abstain without a generation-based escape;
8. query execution targets 60 seconds and always terminates by 120 seconds;
9. the 8, 16, and 32 GiB profiles apply identical evidentiary and review
   standards with zero off-device requests;
10. interruption, restart, duplicate, migration, rollback, and clean-install
    tests pass; and
11. the full automated suite, focused source-fidelity cases, lint checks, and
    diff checks pass.

## Implementation checkpoint — 2026-07-30

Implemented:

- schema migration 20 creates immutable evidence objects, append-only fidelity
  events, parser-review links, human-correction supersession, and persisted
  source-summary citations;
- parser-grounded I2 admits I1 objects without a model call;
- parser-grounded I3 verifies hashes, canonical payloads, page anchors,
  coordinates, extraction completeness, and review links, then assigns
  accepted, needs-review, or quarantined states;
- I6 activates only when admitted objects have reached a terminal fidelity
  state and at least one accepted object exists;
- accepted objects participate in lexical and dense retrieval while
  needs-review and quarantined objects remain outside answer support;
- single-paper questions use deterministic extractive construction when
  accepted objects answer directly, so the response adds no interpretive
  language and does not wait for generation;
- multi-paper answers default to deterministic paper-attributed source
  excerpts; an explicitly supplied custom compressor is limited to one
  high-reasoning local request and must fall back safely on invalid,
  unavailable, or over-budget output;
- deterministic answer guards enforce accepted citation identity, one-paper
  attribution per statement, numeric fidelity, inference-marker rejection,
  qualification preservation, and lexical source anchoring; and
- API, lookup, query-detail, UI evidence inspection, and review decisions use
  source-fidelity language and immutable evidence-object identifiers.

Exact-artifact Adam development canary:

- reused the completed I1 parse; no parser rerun and no gold modification;
- I2–I6 pipeline: 0.277 seconds and zero model requests;
- index build: 13.022 seconds;
- retrieval: 0.730 seconds;
- accepted: 67 prose, 5 algorithm, 32 note, and 3 figure objects;
- held for review: 47 formula and 4 figure objects;
- final single-paper answer: 0.043 seconds, two exact page-1 source
  statements, one immutable evidence-object citation, and zero off-device
  requests.

The standard 9B development model did not finish the same small source
compression within either the earlier 120-second limit or the tightened
55-second budget. Those failures remain recorded. They are not treated as a
successful model result: the production single-paper route now skips the
unnecessary call, while corpus compression fails safely to extractive,
paper-attributed source statements.

Historical alpha promotion checkpoint:

- clean exact-artifact 8/16/32 GiB profile parity passed with identical
  evidence-state, answer, and citation hashes;
- multi-paper attribution, citation, difference-reporting, abstention, and
  latency gates passed in 0.0908 seconds with zero model calls;
- interruption, duplicate, rollback, restart, migration, review-refresh, and
  isolated clean-install validation passed;
- the packaged wheel workflow passed migrations, first launch, model setup,
  ingestion, prompt, restart, and recovery; and
- the live Adam corpus was active, indexed, and promptable under the former
  `alpha-readiness-v3` policy.

The initial ten-trial stress test invalidated that readiness claim for release:
query latency and strict human relevance did not meet the product boundary,
and parser-native review ordinals were not linked to evidence. The remediation
uses deterministic coverage on the critical path, centrality-aware source
ranking, explicit multi-paper labels, fail-closed ordinal review linking, and
an `alpha-readiness-v4` requirement for ten clean trials. The fresh rerun
passed 10/10, and v2 certification now makes local alpha readiness `ready`.
End-user human relevance and usability validation remain alpha outcomes.

Checksum-disjoint unseen production-promotion validation remains pending by
design; it is not inferred from the development alpha certification.

## Implementation order

1. Add the evidence-object and review-state schema.
2. Convert I2 into deterministic admission with complete object inventories.
3. Refactor I3 into fidelity verification and review routing.
4. Activate and index accepted evidence objects, including canonical formulas
   and structured tables.
5. Build the query-time evidence ledger and direct-source citation model.
6. Replace semantic-claim-dependent answering with citation-bound
   summarization.
7. Update API and UI trust language and evidence inspection.
8. Migrate existing active parser-grounded papers and rebuild indexes.
9. Run the latency, access-equity, recovery, and full regression gates.

## Contextual answer refinement

The query path now derives three deterministic views from accepted evidence:
direct relevance, coverage/diversity, and qualification/conflict. Exactly one
bounded high-reasoning local request may contextualize those views. Its output
is not accepted as free-form prose: every sentence becomes one atomic,
single-paper ledger claim with an exact supporting quote for every evidence
citation.

The deterministic ledger rejects evidence outside the accepted set,
cross-paper claim merging, duplicate citations or claims, non-verbatim support,
new numeric values, unsupported interpretation, changed negation or result
direction, removed qualifications, and claims that are not lexically anchored
to their support. Rejected, unavailable, or over-budget model output falls back
to exact paper-attributed excerpts. This changes presentation quality without
expanding the scientific-inference boundary.

## Deferred work

- scientific validity assessment;
- causal or mechanistic inference absent from the source;
- automated reconciliation of conflicting research;
- automated recommendation or decision support;
- implicit or explicit meta-analysis;
- parser feature development beyond critical Phase 2 blockers;
- new human-gold annotation; and
- production promotion before checksum-disjoint validation.
