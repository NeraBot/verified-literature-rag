# Phase 2 roadmap: verified multi-paper research

Phase 2 extends the trustworthy single-paper vertical slice into corpus-wide
retrieval, coverage analysis, and multi-paper synthesis. Parser feature
development is paused at M4.5. Parser work resumes after the checksum-disjoint
human-gold set is adjudicated; until then, parser changes are limited to
critical defects that block Phase 2.

## Current baseline

The following Phase 2 foundations are already implemented and tested:

- versioned, embedded LanceDB corpus generations;
- dense and full-text chunk, verified-evidence, and summary channels;
- structured verified-claim retrieval;
- paper-level reciprocal-rank fusion with channel provenance;
- SQLite filtering through the active paper/run boundary;
- bounded local paper-relevance judgments that separate nomination from
  relevance;
- explicit relevant-but-unselected coverage reporting;
- an isolated checksum-pinned retrieval health corpus with fast and full tiers.

This baseline remains authoritative. Phase 2 does not reopen parser selection,
formula fidelity, or review-router calibration while unseen parser validation
is pending.

## P2.1 — Retrieval and coverage contract

Status: **complete on deterministic fixtures**

Close the existing retrieval layer as a stable synthesis input:

1. define a durable retrieval/coverage manifest containing the active corpus
   generation, query, model/policy fingerprints, channel ranks, relevance
   decisions, selection budget, and excluded relevant papers;
2. make stale-generation and incomplete-coverage states explicit blockers;
3. retain unverified navigation summaries as nomination-only context;
4. prevent unverified records from entering the factual synthesis ledger;
5. freeze fast-tier retrieval-health thresholds and failure diagnostics.

Gate: the selected-paper set is reproducible from its manifest, every factual
candidate resolves to an active verified or qualified source, and negative
controls abstain.

Closeout: retrieval and coverage now emit SHA-256-addressed canonical
manifests, stale active-run/index boundaries return an HTTP 409 rebuild
requirement, nomination-only records are explicitly labelled, duplicate
relevance decisions are rejected, and incomplete selection budgets or negative
controls abstain before generation. The manifests persist with corpus query
runs and round-trip through query detail. See
[`p2-1-retrieval-coverage-contract-2026-07-27.md`](p2-1-retrieval-coverage-contract-2026-07-27.md).

## P2.2 — Multi-paper evidence ledger

Status: **complete on deterministic fixtures**

Build a deterministic ledger before asking a model to synthesize:

- group verified claims, study attributes, and table-cell records by question
  and paper;
- preserve exact span/page provenance and verification status;
- expose qualifications, units, conditions, and evidence roles;
- record agreement, tension, and unresolved comparison candidates without
  allowing a model to invent cross-paper relationships;
- enforce per-paper and total evidence budgets without silently dropping a
  relevant paper;
- distinguish “retrieved but unsupported,” “relevant but unselected,” and
  “selected with verified evidence.”

Gate: every ledger statement is source-resolvable, deterministic, and contains
no unverified navigation text.

Closeout: corpus queries now persist a SHA-256-addressed
`corpus-evidence-ledger-v1`. It groups verified claims, relevant study
attributes, and linked table cells by active paper/run; preserves structured
qualifications and exact source provenance; allocates at least one claim per
supported paper before filling the remaining budget; blocks partial synthesis
for unsupported or budget-excluded papers; and emits only candidate-level
agreement, comparison, or numeric-tension relationships. See
[`p2-2-multi-paper-evidence-ledger-2026-07-27.md`](p2-2-multi-paper-evidence-ledger-2026-07-27.md).

## P2.3 — Schema-constrained multi-paper synthesis

Status: **complete on deterministic fixtures**

Generate an answer only over the evidence ledger:

- one stable answer statement per supported conclusion;
- one or more exact claim/span citations per statement;
- explicit qualification and disagreement fields;
- no citation to a paper that lacks supporting ledger evidence;
- abstention when coverage or verified evidence is insufficient;
- persisted query, retrieval, coverage, ledger, prompt, model, output, and
  statement-citation manifests.

The first implementation should remain conservative: synthesis may summarize
and compare verified statements but may not calculate new statistics, infer
causality, or resolve contradictions without an explicit policy.

Gate: citation completeness and source entailment are perfect on deterministic
fixtures; unsupported and incomplete-coverage questions abstain.

Closeout: corpus synthesis now consumes only the P2.2 verified-claim
projection, emits typed statements with stable content-addressed identities,
requires qualifications and deterministic relationship IDs, and rejects
cross-paper aggregation, invented numbers, unsupported causality, incomplete
relationship citations, and false agreement. Exact prompt, provider, schema,
raw output, usage, and final-answer manifests persist with the query. See
[`p2-3-schema-constrained-synthesis-2026-07-27.md`](p2-3-schema-constrained-synthesis-2026-07-27.md).

## P2.4 — Answer reviewer and correction workflow

Status: **complete on deterministic and adversarial fixtures**

Add an independent review pass that checks each answer statement for:

- support by its cited evidence;
- omitted qualifications or conflicting papers;
- citation identity and active-run integrity;
- overstatement, aggregation, and unsupported comparison;
- answer-level coverage gaps.

Review never rewrites history. Accepted corrections create a new answer
revision linked to the original statement, evidence ledger, and reviewer
decision.

Gate: known unsupported, miscited, and qualification-dropping fixtures are
blocked or routed for review without changing the underlying verified claims.

Closeout: `answer-review-v1` independently verifies answer, ledger, and
coverage hashes; stable statement and persisted citation identities; active-run
source integrity; qualification preservation; numeric, causal, aggregation,
and relationship safety; selected-paper answer coverage; and unresolved
numeric tensions. Reviews and accepted corrections are append-only database
records. A corrected proposal must pass both the P2.3 generation guard and the
P2.4 independent reviewer, and it never overwrites the source answer or
verified claims. See
[`p2-4-answer-review-corrections-2026-07-28.md`](p2-4-answer-review-corrections-2026-07-28.md).

## P2.5 — Phase 2 evaluation and activation

Status: **planned**

Evaluate the full path separately by component:

- paper retrieval recall and negative-control rejection;
- relevant-paper coverage and selection-budget loss;
- verified-evidence recall and precision;
- statement support and citation completeness;
- qualification/contradiction preservation;
- abstention precision and recall;
- reviewer capture, burden, and unsafe escape;
- latency, model calls, tokens, CPU/GPU use, and peak memory.

Parser unseen gold remains a separate promotion dependency. Phase 2 development
may proceed on verified claims and deterministic fixtures, but final end-to-end
promotion must disclose that parser generalization is still pending.

## Immediate work order

1. define the P2.5 component evaluation manifest and frozen fixture boundary;
2. measure retrieval, coverage, evidence, synthesis, and reviewer metrics
   separately;
3. run negative controls and resource/latency accounting before activation.

Parser unseen-gold promotion remains a separate dependency and is not inferred
from Phase 2 development fixtures.
