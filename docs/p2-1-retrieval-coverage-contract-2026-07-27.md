# P2.1 closeout: retrieval and coverage contract

Date: 2026-07-27

P2.1 closes the corpus-retrieval boundary that feeds multi-paper synthesis.
Parser behavior remains frozen at M4.5; this increment changes retrieval,
coverage, abstention, and provenance only.

## Implemented contract

Each successful corpus search now emits a canonical
`verified-rag-retrieval-manifest-v1` containing:

- the corpus-index generation and hash of its stored index manifest;
- the embedding model and `corpus-hybrid-rrf-v2` policy;
- a SHA-256 fingerprint of the normalized query;
- the requested and per-channel limits plus the RRF constant;
- the ordered active paper/run boundary;
- channel result counts;
- the final paper ordering, channel ranks, record identities, and evidence
  roles; and
- a SHA-256 hash over the complete canonical manifest.

The search is fail-closed. If the index generation's active run set differs
from SQLite's current active paper/run set, retrieval returns
`corpus_index_unavailable` and requires an index rebuild. It no longer returns
an empty or partial result with only `generation_current=false`.

Every nominated record is labelled:

- `factual` for verified or qualified claim, summary, table-cell, or study
  attribute evidence; or
- `nomination_only` for chunks, navigation summaries, and any record that has
  not crossed the verification boundary.

Navigation text may still help find a paper, but it is not factual answer
evidence.

Each coverage check emits a canonical
`verified-rag-coverage-manifest-v1` containing the retrieval-manifest hash,
relevance model, limits, every paper decision, selected paper identities,
relevant-but-unselected identities, coverage status, synthesis eligibility,
and its own SHA-256 hash.

Coverage has three explicit outcomes:

| Status | Synthesis |
|---|---:|
| `complete` | allowed |
| `no_relevant_papers` | abstain |
| `incomplete_selection_budget` | abstain until the budget includes every relevant paper |

Duplicate, missing, or extra relevance decisions are rejected. Corpus Ask
persists both manifests in `query_runs.coverage_json`, copies their hashes into
`retrieval_json`, and does not invoke the answer model unless
`synthesis_eligible=true`. The later per-paper ledger remains restricted to
verified claims, and citation validation still rejects any claim/span pair
outside that ledger.

## Regression evidence

Focused Phase 2 tests cover:

- deterministic retrieval- and coverage-manifest hashes;
- active-run/index parity and stale-index HTTP 409 behavior;
- factual versus nomination-only record roles;
- a no-relevance negative control that abstains before generation;
- relevant-but-unselected budget loss that abstains before generation;
- durable manifest persistence and query-detail round trip;
- duplicate relevance-decision rejection; and
- successful multi-paper synthesis over selected verified ledgers.

The frozen fast health tier remains exact: every positive must recover its
expected paper by rank 5, and the negative relevance control must select no
paper. Per-question failures retain question identity, result status, and
error type in the isolated evaluation database; public health surfaces expose
aggregates only.

## Gate decision

P2.1 is complete on deterministic fixtures. P2.2 may build the multi-paper
evidence ledger on this contract. Retrieval-health evaluation must continue
to pass whenever P2.2 changes budgets or evidence selection.
