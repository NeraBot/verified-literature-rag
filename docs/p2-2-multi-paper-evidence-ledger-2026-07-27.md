# P2.2 closeout: deterministic multi-paper evidence ledger

Date: 2026-07-27

P2.2 replaces the previous ad hoc list of per-paper claim matches with a
versioned, canonical evidence ledger. The answer model still receives only
verified claim records; the complete ledger is persisted before generation
and is independently inspectable.

## Ledger contract

`verified-rag-corpus-evidence-ledger-v1` records:

- the question SHA-256 and upstream coverage-manifest SHA-256;
- the corpus-index generation;
- per-paper and total claim budgets;
- every selected paper's active run, document version, and extraction;
- matched verified or qualified claims with structured population, system,
  outcome, metric, value, unit, conditions, hedges, verification diagnostics,
  and exact evidence spans;
- relevant verified study attributes and their evidence;
- structured table-cell records linked to their parent verified claims;
- claims omitted by either the per-paper or total budget;
- papers with no question-matching verified claim;
- deterministic relationship candidates; and
- a SHA-256 over the canonical ledger.

The ledger is stored in `query_runs.retrieval_json`. Its hash is also copied to
`ledger_manifest_sha256`, so query detail can verify the complete round trip.

## Budget and completeness policy

The defaults are five claims per paper and thirty claims in total. Selection
is deterministic:

1. retrieve all question-matching verified or qualified claims per selected
   paper;
2. cap each paper at its configured per-paper limit;
3. reserve one claim for every supported paper;
4. rank remaining claims globally by score, paper ID, and claim ID; and
5. fill the remaining total-budget slots.

If the total budget cannot retain at least one claim for every supported
paper, the ledger is `insufficient_total_budget` and synthesis abstains. If any
coverage-selected paper has no question-matching verified claim, the ledger is
`incomplete_verified_evidence` and synthesis abstains rather than answering
from the remaining papers.

Per-paper states distinguish:

- `selected_with_verified_evidence`;
- `relevant_but_unsupported`; and
- `verified_evidence_budget_blocked`.

No selected paper is silently removed.

## Relationship candidates

P2.2 does not ask a model to infer cross-paper relationships.

- Identical normalized claims with identical values, conditions, hedges, and
  verification status become `exact_statement_agreement`.
- Claims sharing a metric signature but carrying different structured values
  become `unresolved_numeric_tension`.
- Other claims with a shared comparison signature become
  `unresolved_comparison`.

Every relationship remains `candidate_only`. P2.3 must preserve that status
unless a later deterministic or reviewed policy resolves it.

## Regression evidence

Deterministic fixtures verify:

- byte-identical ledger hashes for repeated builds;
- successful two-paper synthesis over verified claims only;
- active run, document, extraction, span, page, section, bbox, table-cell, and
  verification provenance;
- study-attribute and table-cell record inclusion;
- qualification and condition preservation;
- exact-agreement, unresolved-comparison, and numeric-tension candidates;
- abstention when selected papers lack verified support;
- abstention when the total budget cannot retain every paper;
- fair minimum allocation when the total budget is tight;
- durable ledger/hash persistence; and
- continued retrieval-health behavior.

## Gate decision

P2.2 is complete on deterministic fixtures. P2.3 may now replace the current
trial corpus answer schema with a synthesis contract that explicitly consumes
the ledger manifest, qualifications, and candidate-only relationships.
