# V2 Phase 0 — answer-checker baseline (E3)

Date: 2026-12-17. Checker: `contextual-atomic-ledger-v4`, the deterministic
guard in `source_summary.py`. Result: **fail**.
Data: [`v2-checker-baseline-2026-12-17.json`](v2-checker-baseline-2026-12-17.json).

## Question

If a model writes a statement its cited source does not support, how often does
the current guard let it through? The gate in
[section 12 of the V2 plan](../v2-survey-synthesis-architecture.md) is at most
1% per corruption type, judged on the 95% Wilson bound.

## Escape rates

| Corruption | Real sentences | Hand-written cases |
| --- | --- | --- |
| Unsupported cause added | 484/500 (97%) | 7/7 |
| Unsupported generalization added | 487/500 (97%) | 9/10 |
| Two numbers swapped | 18/20 (90%) | 10/11 |
| Comparison reversed ("A beats B" → "B beats A") | — | 14/15 |
| Entity replaced | — | 14/14 |
| Condition or scope dropped | — | 12/14 |
| Result direction reversed | 50/106 (47%) | 4/12 |
| Hedge turned into certainty | 26/63 (41%) | 3/7 |
| Claim cited to a similar sentence in another paper | 109/500 (22%) | 1/40 |
| Negation flipped | 37/487 (8%) | 1/13 |
| Number changed | 0/95 | 1/13 |
| Wrong paper label on a citation | 0/500 (**pass**) | 0/40 |
| One claim citing two papers | 0/500 (**pass**) | 0/40 |

Faithful paraphrases wrongly rejected: 2/40 (5%, interval 1.4–16.5%), which is
inconclusive against the 10% gate.

## Reading the result

- Identity checks work: wrong paper labels and cross-paper claims never passed.
  Changed numerals never passed either, but 95 trials are too few to prove 1%;
  the one escape was a number written as a word.
- Meaning checks do not. The guard compares sets of words, numbers and markers,
  so it cannot see who did what, which number belongs where, or what was added.
- Word lists cannot close this gap. The entailment checker planned for Phase 2
  is necessary, not optional.
- Exposure today is limited. The shipped Qwen profiles are listed in
  `CONTEXTUAL_ALPHA_BLOCKED_MODELS`, so released builds show exact excerpts.
  These escapes become reachable as soon as a model is allowed to paraphrase.

## Limits

- Each case quotes the full source sentence, the most favourable input for the
  guard.
- The real sentences come from five development papers. Sentences within one
  paper are not independent, so the true intervals are wider than reported.
- Hand-written sources and results are invented. The author had read the guard
  before writing them.
- Automatic corruptions were checked by reading a sample of 78; all changed the
  meaning. A few are ungrammatical, which a language-aware checker could
  exploit.
- The unseen and multi-domain gold papers were not used.

## Reproduce

```powershell
verified-rag eval-checker `
  --seeds docs/evaluation-manifests/v2-checker-seeds-v1.json `
  --pdf-dir data/evaluations/source-papers/five-paper `
  --output report.json `
  --cases-output data/evaluations/v2-checker/cases.jsonl
```

The report holds only counts. The optional case file contains paper text and
belongs under the git-ignored `data/` folder.
