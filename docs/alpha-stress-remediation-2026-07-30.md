# Alpha stress remediation

Status: **implemented, rerun passed, and v2 alpha-certified**

The first ten isolated alpha trials proved the mechanical pipeline but failed
the interactive release boundary:

- 10/10 upload, GROBID parse, parser-grounded I2/I3, activation, indexing, and
  restart paths completed;
- only 1/10 queries met the 60-second target and 4/10 met the 120-second
  cutoff;
- 6/10 returned an answer, but 0/6 passed strict human relevance review;
- exact accepted-object citations were present in every returned answer; and
- 47 pending parser reviews across the trials had no evidence-object link.

The remediation changes the normal query and review paths:

1. Hybrid BGE-M3/LanceDB dense and lexical retrieval remains the broad
   candidate generator.
2. Paper relevance is deterministic from title and retrieved factual evidence.
   The local model judge is optional, explicitly injected, and bounded to
   40 seconds total.
3. Accepted evidence ranking favors title, abstract, introduction, method,
   algorithm, page-one, and author-contribution language. It penalizes
   background, related work, references, footnotes, and method-query table
   matches.
4. Extractive sentence selection independently favors author statements such
   as “we introduce” and “we propose.”
5. Rendered multi-paper answers prefix every exact excerpt with its paper
   title while preserving structured `paper_id` attribution and immutable
   evidence citations.
6. Parser reviews now link through source-region IDs, direct object keys,
   parser chunk ordinals, adjacent chunk spans, and the canonical metadata
   object. Pending linked evidence becomes `needs_review` and is excluded from
   the active index.
7. `alpha-readiness-v4` accepts only
   `evidence-first-alpha-promotion-v2` certification. That report requires ten
   unique passing trials, the 60/120-second policy, measured benefit for any
   second-minute extension, exact citations, requested-paper coverage, strict
   manual relevance audit, unsupported-question abstention, local-only
   execution, and zero retries, duplicates, or unlinked pending reviews.
   End-user human relevance and usability validation are disclosed as pending
   alpha outcomes.

## Isolated remediation canary

A copied trial database was realigned and reindexed without altering the
original stress artifacts:

- all 5 pending review items linked;
- 7 affected evidence objects moved from `accepted` to `needs_review`;
- unlinked pending review count became 0;
- the query “What methods do Adam and BERT use?” completed in 1.015 seconds;
- both requested papers were selected;
- the answer used explicit Adam and BERT labels;
- each excerpt was a central page-one author statement; and
- both claims cited exact accepted evidence-object IDs.

The full automated test suite and Ruff F/E9 checks pass. This canary validated
the targeted defects but did not replace the required fresh ten-run
upload-to-query promotion rerun.

## Fresh ten-trial rerun

The clean rerun at `tmp/alpha-stress-v2-r2-20260730` covered all ten unordered
pairs of the five development papers. Every trial used a fresh isolated data
root and exercised upload, real local GROBID parsing, parser-grounded I2/I3,
activation, BGE-M3/LanceDB indexing, supported and unsupported API prompts,
restart/backfill, and duplicate-upload handling.

- 10/10 automated trials passed;
- supported-query latency was 1.007-1.198 seconds, with a 1.070-second mean;
- all twenty returned paper statements were exact accepted-source excerpts;
- all requested papers were covered and explicitly labeled;
- all unsupported questions abstained with zero answer claims;
- restart answer identity and duplicate-upload rejection passed in every run;
- failed runs, retries, duplicate accepted records, off-device requests, and
  unlinked pending reviews were all zero; and
- peak observed test-process memory was 428,879,872 bytes.

Codex manually audited all ten responses for semantic relevance and found no
added interpretation. The user explicitly chose to validate broader human
relevance during alpha. Certification therefore records the manual audit as
the pre-alpha gate and keeps end-user relevance validation pending.

V2 certification `er-28321de4-98ef-4e28-958f-859f0cd81e6b` was persisted for
report SHA-256
`5edef059d71a2b8e5370b333f6f268826c20baf3f3ff186ef1872ec91312a892`.
The live `alpha-readiness-v4` result is `ready` with zero blockers. The stable
result summary is
[`evaluation-manifests/evidence-first-alpha-stress-v2.json`](evaluation-manifests/evidence-first-alpha-stress-v2.json).
