# P2.3 closeout: schema-constrained multi-paper synthesis

Date: 2026-07-27

P2.3 replaces the permissive trial corpus-answer call with a versioned
synthesis contract over the frozen P2.2 evidence ledger. The model remains a
language realization component; it cannot select new evidence or invent
cross-paper relationships.

## Output contract

Every answer statement has:

- a stable content-addressed `answer_claim_key`;
- one of `paper_finding`, `cross_paper_agreement`, or
  `cross_paper_difference`;
- one or more exact claim/span citations;
- an explicit qualification when any cited claim is qualified, conditioned,
  or hedged; and
- a relationship ID for every cross-paper statement.

A `paper_finding` may cite only one paper. Cross-paper agreement is permitted
only for a P2.2 `exact_statement_agreement`. Cross-paper difference is
permitted only for an `unresolved_numeric_tension` and must cite every claim in
that candidate. An unresolved comparison cannot be presented as either
agreement or contradiction.

## Deterministic safeguards

After schema validation and before persistence, the application rejects:

- any claim/span citation outside the frozen ledger;
- paper findings that aggregate citations across papers;
- unknown or incomplete relationship citations;
- agreement over a non-agreement relationship;
- difference over a non-numeric-tension relationship;
- qualified evidence summarized without an explicit qualification;
- numeric values absent from the cited verified text;
- causal language absent from the cited verified text;
- cross-paper pooled averages, means, rates, or similar calculations; and
- duplicate answer statements.

The prompt independently instructs the model not to calculate statistics,
infer causality, or resolve candidate-only comparisons. Invalid output becomes
an abstention or a failed query at the existing safety boundary.

## Durable synthesis trace

Every completed model call persists a credential-free
`verified-rag-synthesis-trace-v1` containing:

- `corpus-schema-synthesis-v1`;
- public provider role, location, base URL, and model;
- temperature and maximum output tokens;
- the exact prompt and its SHA-256;
- the exact JSON schema and its SHA-256;
- raw and parsed model output;
- provider usage data when supplied; and
- a SHA-256 over the complete trace.

The final answer is separately frozen as
`verified-rag-final-answer-manifest-v1`, linked to the P2.2 ledger hash and
containing the stable statements, qualifications, relationships, and
citations. Both artifacts persist in `query_runs.retrieval_json`.

When a fixture provider does not expose a model trace, or when generation is
not invoked because the system abstains earlier, the query records a hashed
non-model trace instead of implying that a model call occurred.

## Regression evidence

Fixtures verify:

- schema-constrained two-paper agreement;
- complete relationship citations;
- stable content-addressed answer identities;
- prompt, model, schema, raw-output, usage, and final-answer persistence;
- explicit qualification enforcement;
- numeric-difference synthesis over a numeric-tension candidate;
- rejection of false agreement;
- rejection of unsupported aggregation;
- rejection of invented numbers and causality;
- existing out-of-ledger citation rejection;
- abstention before generation for incomplete coverage or ledgers; and
- unchanged single-paper and retrieval-health behavior.

## Gate decision

P2.3 is complete on deterministic fixtures. P2.4 may now add an independent
reviewer over the immutable coverage, ledger, synthesis-trace, and final-answer
manifests.
