# P2.7 closeout: triple synthesis and ledger adjudication

Date: 2026-07-29

Status: **implemented and fixture-validated; standard-profile adjudicator
smoke passed; clean profile-matrix validation pending**

## Runtime contract

An evidence-eligible corpus question now runs four sequential local generation
requests with one resident model:

1. **Direct candidate** — the shortest clear answer supported by the ledger.
2. **Skeptical candidate** — preserves limitations and unresolved differences
   and prefers abstention over inference.
3. **Coverage candidate** — accounts for every supported selected paper.
4. **Adjudicator** — compares accepted candidates against the ledger and
   selects, merges, safely restates, or abstains.

The three candidates are independent. Each receives only the question,
selected-paper boundary, deterministic relationship candidates, and immutable
verified ledger. It never receives another candidate.

Every candidate must pass the existing deterministic P2.3 guard before it can
reach adjudication. The adjudicated answer passes that guard again. These
checks reject out-of-ledger claim/span citations, invented numbers,
unsupported causality, unapproved aggregation, missing qualification,
incorrect relationship type or membership, and duplicate statements.

If the model adjudicator is absent, unavailable, schema-invalid, or produces
an unsafe answer, deterministic fallback can select only a normalized answer
returned identically by at least two accepted candidates. Without that
consensus, the answer is an explicit abstention.

## Provenance and automatic review

Query provenance now includes:

- `verified-rag-triple-synthesis-v1`, with all three perspective outcomes,
  rejected-candidate error classes, accepted final-answer manifests, and
  complete provider traces;
- `verified-rag-synthesis-adjudication-v1`, bound to the candidate-manifest,
  ledger, and final-answer SHA-256 identities; and
- the existing final-answer and evidence-ledger manifests.

After the corpus answer is persisted, `answer-review-v1` runs automatically.
It independently reloads the active claim/span sources and now also verifies
the candidate, adjudication, ledger, and final-answer bindings. The API returns
the automatic decision and a `verified` boolean. The app labels an answer
ledger-reviewed only when the review status is `passed`; `needs_review`,
`blocked`, and reviewer failure remain visible.

Human accepted revisions remain separate from model adjudication. They pass
the P2.3 ledger guard and P2.4 review but are not falsely required to match the
original model-adjudication final-answer hash.

## Access-equity behavior

No profile loads multiple models or runs candidates concurrently. Portable,
standard, and workstation profiles execute the same four calls sequentially.
This deliberately increases latency to preserve the same evidence,
qualification, citation, adjudication, and review standards on lower-memory
hardware.

## Fixture evidence

Focused Phase 2 tests establish that:

- all three perspectives execute and persist independently;
- a schema-valid model adjudication is deterministically revalidated;
- one malformed candidate is excluded while two identical safe candidates
  reach consensus;
- non-identical candidates without a valid adjudicator fail closed to
  abstention;
- automatic review passes a complete answer and routes a safe abstention over
  otherwise answerable evidence;
- tampering with the adjudicator-to-ledger binding is blocked; and
- accepted human revisions remain linked and valid without rewriting history.

## Standard-profile real-provider evidence

The installed `standard-16g-system-v1` 9B artifact completed a real local
ledger-adjudication request on 2026-07-29. It selected one of three identical
safe candidates, reproduced the supported Adam method statement, retained the
fixed claim/span citation and qualification, and passed the strict response
contract.

The request used Ollama's native local `/api/chat` endpoint with
`think=high`, `num_ctx=8192`, and a 6144-token output ceiling. It completed in
129.117 seconds with 5,068 prompt tokens and 218 completion tokens. Provenance
records the native protocol, effective controls, and normalized wire-schema
hash.

This smoke exposed two integration defects that are now guarded:

- Ollama's OpenAI-compatible endpoint ignored the requested context setting,
  leaving the adjudicator at the default 4K total context and returning no
  final payload after reasoning.
- Ollama's grammar engine rejected the full Pydantic schema. Managed profiles
  now receive an inlined, reduced wire schema; the original strict Pydantic
  model and all deterministic ledger checks still validate the response after
  generation.

This is not model certification. P2.6d must still run the installed 4B, 9B, and
27B artifacts through clean real-provider cases and measure all four calls,
semantic outcomes, reviewer behavior, wall time, and peak memory.
