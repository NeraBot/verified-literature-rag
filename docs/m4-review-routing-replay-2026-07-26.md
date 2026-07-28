# M4.0 review-routing replay — 2026-07-26

## Scope

This is the first review-routing implementation and a checksum-matched artifact
replay. It does not rerun GROBID or Docling and does not alter `human-gold-v2`.

Source acquisition:

`data/evaluations/parser-ab-five-paper-m35-closeout-hybrid-clean/er-5970b952-ce5f-45ce-b87f-36e440cdd127`

M4.0 replay:

`data/evaluations/parser-ab-five-paper-m4-review-routing-replay/er-91baa326-dcc6-44c4-bf44-4cc8f944c895`

All five replay cases completed. Canonical selection membership and payload
parity passed 5/5 after excluding the independently versioned review-candidate
diagnostics from the canonical parity signature.

## Implemented behavior

- Object-specific candidates require an adjudicated canonical prediction key.
- Page matching is limited to explicit missing-object alerts and undetected
  gold objects.
- Detection, materially meaningful content checks, coordinates, and system
  integrity are evaluated separately.
- The historical detection score remains available beside combined risk rows.
- Actual review tasks are deduplicated from object-risk rows.
- Unlinked candidates produce an adjudication queue instead of guessed matches.
- Formula sign, number, and operator conflicts are critical; other formula
  disagreements are ranked using alignment, equation-label, token, and operator
  evidence.
- Candidate evidence carries target scope and source boxes.
- Production parsing now creates the same missing-formula/missing-visual page
  tasks as benchmark replay.

## Candidate inventory

| Reason | Tasks |
|---|---:|
| Formula material conflict | 59 |
| Formula candidate absent | 19 |
| Figure payload fallback | 16 |
| Table soft omission/conflict | 10 |
| Visual candidate absent | 10 |
| Formula insufficient | 7 |
| Table material omission veto | 3 |
| **Total** | **124** |

Severity after semantic prioritization is 8 critical, 90 high, and 26 medium.
Critical classification requires a localized sign, number, or operator conflict
within an otherwise substantially aligned symbol sequence; broad parser
disagreement alone is high rather than critical.

## Honest unlinked replay result

The historical scorer annotations do not contain canonical prediction keys.
Consequently, object-specific candidates cannot yet be credited. The v3 output
contains 95 object-link adjudication tasks. The remaining unmatched review
tasks are page-level missing-object searches, not candidate-to-object links.

Detection-only, using only the links that can be proven without inference:

| Metric | Result |
|---|---:|
| Error capture | 25.00% (4/16) |
| Review precision | 100.00% (4/4 routed object rows) |
| Object review burden | 2.14% (4/187) |
| Unsafe escape rate | 6.56% (12/183 auto-accepted rows) |

These numbers are **not** a promotion comparison with the previous
kind-plus-page router. The old router reported 50.00% capture and 14.97% burden
by fanning one task out to every compatible object on the page. The new result
withholds credit for 95 unresolved canonical links. It is a lower bound pending
link adjudication, not evidence that the underlying uncertainty signals became
worse.

Across all dimensions there are 130 risk rows: 16 detection errors, 95
material-content/check errors, and 19 coordinate errors; all five parser-system
rows are healthy. Four are currently provably captured. This combined score is
also a lower bound until the 95 candidate links are adjudicated.

## Completed object-link adjudication

The 95 canonical objects were adjudicated against the immutable acquisition
artifacts, existing scorer judgements, reviewed false positives, and original
PDF pages. The result is explicitly labelled
`codex_adjudicated_pending_human_confirmation`.

- 95 canonical objects were linked.
- 93 assignments point to already-existing detected gold judgements.
- 5 assignments point to already-reviewed false positives.
- Three merged regions legitimately support multiple existing gold items.
- No promoted gold content or correctness judgement was edited.
- The generated linked scorer-annotation copy targets the replay evaluation ID.
- The remaining object-link adjudication queue is empty.

The strict score is unchanged by linking:

| Metric | Result |
|---|---:|
| Precision | 97.1591% |
| Recall | 93.9560% |
| F1 | 95.5307% |
| Page accuracy | 99.0079% |
| Exact content | 39.0110% |
| Coordinate accuracy | 89.5604% |

Detection-only review routing after exact linking:

| Metric | Result |
|---|---:|
| Error capture | 56.25% (9/16) |
| Review precision | 60.00% (9/15 routed rows) |
| Object review burden | 8.02% (15/187) |
| Unsafe escape rate | 4.07% |
| Usable ingestion coverage | 96.26% |

Across detection, content, coordinates, and system integrity:

| Metric | Result |
|---|---:|
| Error capture | 44.62% (58/130) |
| Review precision | 56.86% |
| Risk-row burden | 18.35% |
| Unsafe escape rate | 15.86% |
| Usable ingestion coverage | 87.05% |

All 124 deterministic tasks are now classified: 58 capture at least one strict
error and 66 are development-set false alarms. There are no unresolved task
links. The 25 page-level missing-object searches that matched no human-gold miss
are counted as false alarms, not hidden as ambiguous links.

The linked replay does **not** pass M4.0 promotion. Strict precision, recall,
F1, reliability, hardware parity, and the 20% combined-risk burden gate pass.
Review capture, unsafe escape, and usable-ingestion gates fail. Coordinate
routing is the largest blind spot: none of the 19 coordinate errors is
currently captured. Content routing captures 49 of 95 material-content errors.

Artifacts:

- `scoring/review-object-link-adjudication-v1.json`
- `scoring/human-gold-v2-linked-annotations.json`
- `scoring/score-linked.json`
- `review-outcomes-v3-linked.json`
- `scoring/milestone-report-linked.json`

## Next gate

Calibrate the router rather than widening page-level fan-out:

1. add coordinate-risk signals based on canonical source-box consistency;
2. add content-risk signals for currently unsafe exact-content/check failures;
3. suppress the zero-yield visual-absence and soft-table groups;
4. retain all critical sign, numeric, operator, and system-integrity alerts;
5. evaluate a deduplicated object-level queue under the 20% burden cap.

Promotion targets remain:

- at least 95% error capture;
- no more than 1% unsafe escape;
- no more than 20% object review burden;
- 100% capture of critical sign, numeric, operator, and system-integrity risks;
- preferably 50–60% or better task review precision.

Only after those development gates pass should the project spend compute on one
clean portable-CPU/accelerated-hybrid confirmation. Release promotion still
requires the checksum-disjoint unseen human annotation set.
