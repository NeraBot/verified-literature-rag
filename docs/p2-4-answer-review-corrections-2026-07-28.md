# P2.4 answer review and correction closeout

Status: **complete on deterministic and adversarial fixtures**

P2.4 adds a deterministic review pass after schema-constrained synthesis. It
does not trust the generation pass merely because P2.3 accepted its schema.
Instead, it reloads the persisted final-answer, evidence-ledger, and coverage
manifests and independently checks their identities and source boundaries.

## Review contract

`answer-review-v1` checks:

- final-answer, ledger, and coverage manifest SHA-256 identities;
- the final answer's binding to its exact evidence ledger;
- stable answer-statement identities and exact persisted claim/span mappings;
- membership of every citation in the bound ledger;
- current active-paper, active-run, extraction, verification, and evidence-span
  integrity for every citation;
- introduced numeric values, unsupported causal force, and unapproved
  cross-paper calculations;
- preservation of qualifications and hedges;
- relationship type, membership, and citation completeness;
- selected-paper coverage at answer level; and
- surfaced versus omitted unresolved numeric tensions.

Blocking integrity or support failures produce `blocked`. Complete but omitted
paper or conflict coverage produces `needs_review`. An answer with neither
class of issue produces `passed`.

## Immutable persistence

Migration `0013_answer_review_revisions.sql` adds:

- `answer_review_runs`, containing the source manifest identities and complete
  hashed reviewer decision;
- `answer_statement_reviews`, containing statement snapshots, verdicts, and
  issue codes; and
- `answer_revisions`, containing accepted corrected answers linked to the
  source answer, source ledger, reviewer decision, and any parent revision.

Database triggers reject updates and deletes on all three histories. The latest
review status may be projected onto `query_runs.reviewer_status`, but the
original `answer_text`, `answer_claims`, verified claims, and evidence spans are
not rewritten.

An accepted revision is validated by the P2.3 generation guard and then by the
independent P2.4 reviewer. Only a `passed` proposal is appended. The API exposes:

- `POST /api/query-runs/{query_run_id}/review`;
- `GET /api/query-runs/{query_run_id}/review-history`; and
- `POST /api/query-runs/{query_run_id}/revisions`.

Normal query detail also includes review and revision history.

## Gate evidence

Adversarial fixtures establish that:

- a complete two-paper answer passes;
- omission of one coverage-selected supported paper is routed;
- a linked correction restores coverage without changing the original answer
  or statement-citation mappings;
- dropped qualification and changed stable statement identity are blocked;
- a claim/span miscitation outside the ledger is blocked;
- a citation whose paper leaves the active boundary is blocked; and
- review and revision rows cannot be mutated in place.

P2.4 remains development-fixture validated. P2.5 must measure reviewer capture,
burden, and unsafe escape on the Phase 2 evaluation suite, and final promotion
still depends on checksum-disjoint human validation.
