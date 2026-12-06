# Phase 2 roadmap: verified multi-paper research

Phase 2 extends the trustworthy single-paper vertical slice into corpus-wide
retrieval, coverage analysis, and multi-paper synthesis. Parser feature
development is paused at M4.5. Parser work resumes after the checksum-disjoint
human-gold set is adjudicated; until then, parser changes are limited to
critical defects that block Phase 2.

## Current baseline

The following Phase 2 foundations are already implemented and tested:

- versioned, embedded LanceDB corpus generations;
- dense and full-text chunk, parser-source, verified-evidence, and summary
  channels;
- a model-free parser-grounded I2 activation path for normal ingestion;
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

Status: **complete on the frozen six-case development suite; alpha-eligible**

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

Closeout: `phase2-component-evaluation-v1` binds a six-case suite and its
observations by SHA-256, measures every component separately, records resource
accounting, and persists immutable activation reports. All 14 development gates
pass; alpha activation is allowed with disclosure, while production promotion
remains false because the split is development and parser validation is still
pending. See
[`p2-5-phase2-evaluation-activation-2026-07-28.md`](p2-5-phase2-evaluation-activation-2026-07-28.md).

## P2.6 - Access-equitable local inference

Status: **implementation complete through P2.6c with the first P2.6e
user-facing setup slice; clean profile matrix and packaging validation
pending**

Make portable, standard, and workstation installations first-class local
deployment profiles. Hardware capacity may change model size, context packing,
batch width, processing time, and review burden; it may not change the
application's citation, provenance, qualification, contradiction, review, or
abstention standards.

Build on the existing evidence-unit checkpoints and deterministic merge path:

- add a versioned local model-profile registry with exact artifact digests,
  maximum/native reasoning, runtime limits, and certification state;
- distinguish total-system-memory profiles from model-process budgets and
  select profiles using measured RAM, VRAM, disk, context, and runtime
  headroom;
- add recommended-one, custom, install-all, later-download, and safe-removal
  model-management flows under one application build;
- make portable extraction smaller and sequential, with focused multi-pass
  work and additional verification instead of weaker gates;
- preserve paper coverage through deterministic sub-batches when a smaller
  context cannot hold the complete evidence ledger;
- enforce loopback-only inference and embedding with no cloud model, telemetry,
  or remote fallback during local alpha operation;
- persist exact profile, model digest, quantization, context, reasoning state,
  adaptive strategy, and resolved hardware with every generated result; and
- certify each exact profile independently on the same real-provider
  development cases, including interruption/resume, semantic parity, review
  behavior, peak memory, and wall time.

Gate: one application build supports a CPU-capable portable installation and
larger local profiles; every profile passes the same source, citation,
qualification, contradiction, abstention, reviewer, and local-only safety
floor; measured memory stays inside its declared hardware boundary; and users
can install one model, all compatible models, or another model later without
invalidating prior records.

The application now routes an unconfigured first launch to `/models`. The
hardware-aware page exposes recommended, compatible-pack, and individual
profile flows; installed/active/candidate/certified state; exact local artifact
digests; local-only provider status; and the actionable alpha-readiness gates.
Once a profile is selected, the root route returns to the normal Ask workflow.

The complete change map and staged work order are defined in
[`p2-6-access-equitable-local-inference.md`](p2-6-access-equitable-local-inference.md).

## P2.7 — Triple synthesis and ledger adjudication

Status: **implemented and complete on deterministic/adversarial fixtures;
standard-profile adjudicator smoke passed; clean profile matrix pending**

Corpus synthesis now runs three independent sequential passes over the same
immutable ledger:

1. a direct, minimal synthesis;
2. a skeptical pass that favors qualification and abstention; and
3. a coverage pass that checks every supported selected paper.

Every candidate crosses the P2.3 deterministic ledger guard independently.
Accepted candidates then enter a separate schema-constrained adjudication
request that can select, merge, correct by ledger-supported restatement, or
abstain. The adjudicated result crosses the deterministic guard again. If the
adjudicator is unavailable or invalid, only an exact two-of-three normalized
consensus can pass; disagreement fails closed to abstention.

The query persists hashed candidate, trace, adjudication, ledger, and final
answer bindings. P2.4 review now runs automatically after corpus-answer
persistence and rechecks the new bindings. The user-facing app labels only a
passed automatic review as a ledger-reviewed answer.

All passes execute sequentially through one selected local profile, preserving
the 8 GiB access-equity path at the cost of latency rather than weaker
correctness. See
[`p2-7-triple-synthesis-ledger-adjudication-2026-07-29.md`](p2-7-triple-synthesis-ledger-adjudication-2026-07-29.md).

The real standard-profile adjudicator completed locally in 129.117 seconds
with a schema-valid, ledger-cited selection under enforced 8,192-token context
and high reasoning. Managed synthesis calls now use Ollama's native local chat
transport because its OpenAI-compatible endpoint cannot enforce context size.

Gate: the clean P2.6 profile matrix must measure all four local generation
calls, final review behavior, latency, and peak memory. Deterministic fixtures
or a single standard-profile smoke do not certify the installed 4B, 9B, or
27B artifacts.

## Pre-alpha ingestion redesign — Parser-first I2

Status: **implemented, focused tests passed, and isolated Adam canary passed**

Normal ingestion now treats the immutable I1 parse as the authoritative source
representation. I2 records a checksum-bound parser-grounded extraction
boundary without calling a language model, then proceeds directly to I6
activation and hybrid indexing. The index contains prose chunks plus structured
parser tables and notes, each with explicit source authority and a
`parser_grounded` trust label.

Semantic claim enrichment is no longer a mandatory second reading of the
paper. It remains available through an explicit `re_extraction` run, where the
bounded semantic extractor and I3 verifier populate the formal verified-claim
ledger. Parser-grounded sources may nominate evidence for retrieval, but they
are never relabelled as independently verified claims.

An isolated exact-artifact Adam canary reused the completed I1 parse, made zero
generation requests, activated 72 chunks and 32 structured parser-source
records, built the local BGE-M3 index, and returned Adam through lexical and
dense retrieval. The warm run completed I2 in 0.049 seconds, I6 in 0.082
seconds, indexing in 6.539 seconds, and retrieval in 0.994 seconds. No live
database, corpus generation, parser artifact, or gold file was modified.

P2.7A closes the former source-grounded answer boundary with immutable evidence
objects, deterministic I3 state transitions, accepted-object indexing, and
direct evidence-object citations. Parser-only records can now support
source-faithful answers without being relabelled as semantic claims.

## P2.7A — Evidence-first retrieval and summarization realignment

Status: **implementation complete; alpha promotion blocked on stress rerun**

P2.7A realigns the product around a high-trust, local, promptable research
database. I1 parser objects become first-class evidence after deterministic
source-fidelity verification or human review. Normal ingestion remains
generation-free; ambiguous objects are routed to review rather than being
reparsed by a language model.

At query time, hybrid retrieval assembles a temporary ledger from accepted
source objects. Generation is limited to citation-bound summarization of
explicit source content. The system may retrieve, quote, compress, and report
what multiple papers state with attribution, but it does not judge validity,
infer causality, reconcile disagreement, or draw scientific conclusions for
the user.

This milestone supersedes semantic-claim enrichment as a prerequisite for
answers while preserving legacy claims as inspectable provenance. The complete
schema, ingestion, verification, indexing, summarization, UX, access-equity,
migration, and acceptance checklist is in
[`p2-7a-evidence-first-realignment.md`](p2-7a-evidence-first-realignment.md).

Gate: every factual summary statement must cite accepted evidence objects;
normal ingestion must make zero model requests; ambiguous objects must fail
closed to review; queries must target 60 seconds and terminate by 120 seconds;
and the evidence and safety boundary must remain identical across 8, 16, and
32 GiB profiles with zero off-device requests.

Implemented checkpoint:

- migration 20 adds immutable evidence objects, append-only state events,
  review links, human-correction supersession, and source-summary citations;
- normal I2 admits parser objects with zero model requests and I3 applies
  deterministic fidelity/review routing before I6 activation;
- accepted objects feed lexical and dense source channels; needs-review and
  quarantined objects cannot support answers;
- single- and multi-paper queries construct direct-relevance,
  coverage/diversity, and qualification/conflict evidence views
  deterministically;
- one bounded high-reasoning local request contextualizes those views into
  paper-attributed atomic claims, while a deterministic ledger requires exact
  supporting quotes and preserves numbers, qualifications, negation, and
  direction; invalid or over-budget output fails safely to excerpts; and
- API, query detail, evidence inspection, and review decisions expose the new
  source-fidelity states without rewriting legacy claims.

An isolated Adam run reused the completed I1 parse rather than rerunning the
parser. I2 through I6 completed in 0.277 seconds, indexing in 13.022 seconds,
and retrieval in 0.730 seconds. It accepted 107 source objects (67 prose,
5 algorithm, 32 note, and 3 figure) and held 51 ambiguous objects for review
(47 formula and 4 figure). The final question, "What is the method of Adam?",
returned two exact page-1 method statements with one immutable evidence-object
citation in 0.043 seconds, with zero model and off-device requests.

The clean exact-artifact 8/16/32 GiB matrix, multi-paper component quality,
interruption/restart/duplicate/review recovery, isolated package installation,
and live Adam activation gates passed on 2026-07-30. All profiles produced
identical evidence-state, answer, and citation hashes with zero off-device
requests. The live API answered Adam in 0.186 seconds and
the former `alpha-readiness-v3` reported `ready`. Two earlier development attempts to
compress Adam with the standard 9B model exhausted 120-second and 55-second
budgets; those failures remain visible and motivated deterministic extraction
for both single- and multi-paper source answers.

Checksum-disjoint unseen parser validation remains a production-promotion
dependency. A separate pre-alpha blocker now requires a clean ten-trial
end-to-end stress rerun after the deterministic coverage, centrality ranking,
paper-label, review-link, and deadline remediation.

## P2.7B — Alpha recovery: dependable local generation and deployment

Status: **in progress; A4 evidence cards, shared highlighted inspector,
auditable parser editing, and reconciled review counts implemented; bounded
A2 candidate registry/adapters implemented without activating uncertified
models; blocks the next alpha build**

P2.7B responds to alpha field evidence that the evidence-first ingestion and
hybrid retrieval path is usable, but contextual generation and parser
deployment are not yet dependable. It preserves model-free normal I2/I3,
BGE-M3/LanceDB hybrid indexing, three deterministic evidence views, the atomic
ledger, and the no-scientific-inference boundary.

The generation candidates are Phi-4 Mini for the portable profile, Granite
3.3 8B for the standard profile, and Mistral Small 3.2 24B for the workstation
profile. They are candidates only until exact artifacts pass fixed
source-grounded quality, schema, latency, memory, abstention, and local-only
gates. Extractive fallback remains a safety mechanism and cannot certify a
generation profile.

The milestone also compares the current GROBID plus selective-Docling parser
with Docling standalone and credible local alternatives, hardens true
cold-machine dependency and lifecycle testing, and makes parsing, review,
activation, indexing, model readiness, and fallback state explicit in the UI.
It does not remove GROBID without measured fidelity evidence.

The full workstreams, candidate registry, and release gates are in
[`p2-7b-alpha-recovery-local-generation.md`](p2-7b-alpha-recovery-local-generation.md).

Gate: the next alpha requires query-specific contextual answers rather than
fallback-only excerpts, exact ledger/citation support, correct unsupported
abstention, the 60/120-second policy, declared memory compliance, ten clean
upload-to-query trials, parser lifecycle stress on clean Windows environments,
truthful index state, and a clean built-artifact installation/recovery pass.

## P2.8 — Retrieval transformation, reranking, and domain adaptation

Status: **planned after P2.7B alpha recovery**

P2.8 improves retrieval without weakening the immutable evidence boundary.
Generated queries, similarity scores, and reranker decisions nominate evidence
only; they never become evidence and never bypass claim/span verification.

### P2.8a — Provenance-preserving query transformation

- Retain the original user question unchanged as the synthesis question.
- Generate a bounded set of retrieval-only transformations: terminology
  expansion, entity resolution, intent-focused phrasing, and decomposed
  subquestions where justified.
- Reject transformations that introduce entities, comparisons, causal force,
  or constraints absent from the original question.
- Retrieve against the original and transformed forms, fuse ranked lists
  deterministically, and record which query nominated every candidate.
- Measure paper and evidence recall separately for the original query,
  transformed queries, and fused result.

### P2.8b — Local cross-encoder reranking

- Rerank the bounded hybrid-retrieval union using the question and candidate
  passage jointly.
- Preserve dense, sparse, metadata, transformation, fusion, and reranker
  scores as separate provenance fields.
- Apply the same reranking semantics across hardware profiles. Smaller
  profiles process deterministic sequential sub-batches rather than silently
  dropping candidates.
- Measure recall before reranking, precision/ranking quality after reranking,
  paper coverage, ledger membership, latency, and memory.
- Retain the conservative coverage check after reranking.

### P2.8c — Bi-encoder baseline and model decision

- Treat the existing BGE-M3 dense/sparse retrieval path as the initial
  bi-encoder baseline.
- Compare any replacement or adapter against frozen retrieval cases before
  changing the active index model.
- Require atomic index rebuild and activation, exact model provenance, and
  rollback compatibility for every embedding-model change.

### P2.8d — Contrastive-training data

- Collect reviewer-confirmed positive question/evidence pairs and explicit
  hard negatives from alpha retrieval and review outcomes.
- Include same-paper near misses, terminology-overlap distractors,
  cross-paper confounders, and candidates demoted by adjudication.
- Keep development, parser, and future checksum-disjoint promotion gold out of
  training.
- Version and checksum the training set independently from all evaluation
  manifests.

### P2.8e — Contrastive bi-encoder adaptation

- Train only after the independent feedback set is large and diverse enough
  to justify adaptation.
- Compare the adapted model with the unchanged BGE-M3 baseline on held-out
  questions, paper recall, evidence recall, ranking metrics, downstream
  ledger quality, abstention, and reviewer outcomes.
- Promote only when gains hold across the portable, standard, and workstation
  paths without increasing unsafe retrieval escapes.

Gate: P2.8 promotion requires a contamination audit, frozen held-out retrieval
evaluation, deterministic fusion/reranking provenance, access-equity profile
parity, and no regression in ledger-grounded answer review.

## Alpha-readiness work order

The checklist below records the historical evidence-first certification.
Alpha 4.1 field failures supersede it as a release decision; P2.7B must pass
before another tester build is described as ready.

Completed component gates:

1. exact P2.6 profile/provenance certification for installed 8/16/32 GiB
   artifacts;
2. loopback-only local provider and high-reasoning enforcement;
3. real Adam activation from the completed immutable parse without using gold
   as runtime evidence;
4. active BGE-M3/LanceDB corpus indexing and live citation-bound API prompt;
5. accepted-versus-review evidence separation and append-only review recovery;
6. isolated package, migration, first-launch, model-setup, restart, and
   recovery validation; and
7. historical `alpha-readiness-v3` component status `ready`.

Required before alpha:

- [x] rerun ten isolated upload-to-query trials;
- [x] obtain 10/10 pipeline completion, exact accepted citations,
  requested-paper coverage, unsupported-question abstention, local-only
  execution, and the 120-second cutoff;
- [x] obtain zero retries, duplicates, off-device requests, and unlinked
  pending parser reviews;
- [x] manually audit all ten answers for semantic relevance and disclose that
  end-user human relevance validation is deferred to alpha; and
- [x] certify a complete `evidence-first-alpha-promotion-v2` report against
  the installed 8/16/32 GiB artifact inventory.

During alpha, after that gate passes:

- collect human relevance, usability, retrieval, abstention, and review
  outcomes without using evaluation gold as training data;
- keep the 60-second soft target and unconditional 120-second cutoff; and
- retain checksum-disjoint parser validation as a separate
  production-promotion dependency.

Release engineering proceeds under
[`release-engineering-roadmap.md`](release-engineering-roadmap.md). The first
candidate must be built from the certified source commit and retain the
local-only, evidence-first, 60/120-second, and exact-artifact boundaries.
