# M4.3 inline-formula recovery — 2026-07-26

## Scope

This increment recovers equations that Docling retained in ordinary body-text
items instead of labelling as formulas. It does not rerun or alter the frozen
human gold, and it does not duplicate an existing equation merely to satisfy a
split/relationship annotation.

Policy: `inline-formula-consensus-v1`.

Hybrid-source replay:

`data/evaluations/parser-ab-b4-m4-3-inline-formula-replay/er-b2670130-cc45-491b-bebe-c4b22d22d8d9`

CPU-source replay:

`data/evaluations/parser-ab-b4-m4-3-inline-formula-cpu-replay/er-f0cdb4a7-6bf8-4a8c-8bf0-daa99c91678a`

Clean five-paper accelerated-hybrid run:

`data/evaluations/parser-ab-five-paper-m4-3-inline-formula-hybrid-clean/er-5352f4ee-5d95-4e92-9661-c51bf10c3eac`

Frozen gold: `human-gold-v2`, SHA-256
`F683226171151D769D659CCC67BA697B1258C2D2D4745E87AAEDD89832F72D1D`.

## Recovery contract

- Require an explicit equation-introducing cue and symbol-dense expression.
- Ignore ordinary variable-heavy prose and text embedded inside pictures or
  tables.
- Preserve the original body text and PDF-page boxes.
- Normalize only deterministic notation artifacts such as separated
  subscripts, multiplication dots, summation subscripts, and decomposed
  accents.
- Group related equation and decision-rule fragments on the same page.
- Mark the recovery policy in the formula object and emit auditable review
  diagnostics.
- Let the existing `formula-symbol-v2` reconciliation decide whether
  cross-parser evidence is exact, equivalent, conflicting, or insufficient.
- Never let review routing change strict correctness.

## Recovered objects

The B4 replay emitted exactly three new candidates, all in BERT:

1. page 5: `log(softmax(C W^T))`;
2. page 6: the start-probability softmax, candidate-span score, and `j ≥ i`
   constraint; and
3. page 7: the no-answer score, best non-null score, and threshold decision
   rule.

No new candidates were emitted for t-SNE, ResNet, or NLU. The t-SNE
diffusion-map kernel relationship remains the only formula false negative. It
is represented in the PDF by explanatory prose spanning already-detected
adjacent displays; manufacturing a duplicate formula would raise the headline
recall by weakening the object model, so it remains a review/adjudication case.

## B4 quality result

| Metric | M4.2 clean | M4.3 replay | Delta |
|---|---:|---:|---:|
| Precision | 98.4962% | 98.5294% | +0.0332 pp |
| Recall | 97.0370% | 99.2593% | +2.2223 pp |
| F1 | 97.7612% | 98.8930% | +1.1318 pp |
| Page accuracy | 99.0338% | 99.7585% | +0.7247 pp |
| Strict exact content | 29.6296% | 30.3704% | +0.7408 pp |
| Coordinate accuracy | 91.8519% | 93.3333% | +1.4814 pp |
| TP / FP / FN | 131 / 2 / 4 | 134 / 2 / 1 | +3 / 0 / -3 |

Formula-only metrics:

| Metric | M4.2 clean | M4.3 replay | Delta |
|---|---:|---:|---:|
| Precision | 93.5484% | 94.1176% | +0.5692 pp |
| Recall | 87.8788% | 96.9697% | +9.0909 pp |
| F1 | 90.6250% | 95.5224% | +4.8974 pp |
| Strict exact content | 33.3333% | 36.3636% | +3.0303 pp |
| Coordinate accuracy | 87.8788% | 93.9394% | +6.0606 pp |

Tables, figures, prose, and algorithms are unchanged. CPU- and hybrid-source
replays pass `hardware-canonical-parity-v2` for all four papers.

## Clean five-paper quality result

The clean accelerated-hybrid run completed all five papers, including Adam,
with no failed or degraded pair, no fallback, and no missing terminal
artifact. All 55 routed pages resolved CUDA for layout/table inference and CPU
for formula inference. The isolated job peak was 7.8383 GiB under the 8 GiB
budget.

The BERT, t-SNE, ResNet, and NLU canonical-selection hashes exactly match the
scored M4.3 B4 replay. Adam's raw Docling JSON and Markdown hashes exactly
match M4.2. Its parsed GROBID structure is also unchanged; the raw TEI differs
only in a timestamp and funder-element order. This allowed existing judgements
to be retained while explicitly reviewing the one new Adam prediction against
the original PDF.

| Metric | M4.2 five-paper | M4.3 clean | Delta |
|---|---:|---:|---:|
| Precision | 97.1591% | 96.6667% | -0.4924 pp |
| Recall | 93.9560% | 95.6044% | +1.6484 pp |
| F1 | 95.5307% | 96.1326% | +0.6019 pp |
| Page accuracy | 99.0079% | 99.6032% | +0.5953 pp |
| Strict exact content | 39.0110% | 39.5604% | +0.5494 pp |
| Coordinate accuracy | 89.5604% | 90.6593% | +1.0989 pp |
| TP / FP / FN | 171 / 5 / 11 | 174 / 6 / 8 | +3 / +1 / -3 |

Formula-only results:

| Metric | M4.2 five-paper | M4.3 clean | Delta |
|---|---:|---:|---:|
| Precision | 92.4242% | 91.4286% | -0.9956 pp |
| Recall | 85.9155% | 90.1408% | +4.2253 pp |
| F1 | 89.0511% | 90.7801% | +1.7290 pp |
| Strict exact content | 53.5211% | 54.9296% | +1.4085 pp |
| Coordinate accuracy | 85.9155% | 88.7324% | +2.8169 pp |
| Symbol-fidelity check | 40.8451% | 45.0704% | +4.2253 pp |
| Transcription check | 37.8788% | 42.4242% | +4.5454 pp |

The three BERT candidates remain true-positive recoveries. Adam emitted one
additional page-12 candidate from the Lemma 10.3 prose line:

`t,i = [g1,i, g2,i, ..., gt,i] Lemma 10.3 ... Then ...`

Direct inspection of the source page shows that this malformed fragment
duplicates the already-matched Lemma 10.3 statement/display object. It is
therefore an explicit false positive (`specialist:21`), not a new gold object.
This explains the small precision regression while preserving the larger
recall, F1, exact-content, coordinate, symbol-fidelity, and transcription
improvements.

Across the five papers, `formula-symbol-v2` emitted 61
`material_conflict` and 9 `insufficient` verdicts, with no `exact` or
`normalized_equivalent` verdicts. Emission alone was not counted as symbol
verification.

## Review accounting

The operational detection/system score reports:

- review capture: 100%;
- unsafe escape rate: 0%;
- usable-ingestion coverage: 100%;
- review burden: 4.2553%; and
- review precision: 50%.

The precision value is intentionally conservative. The three recovered formulas
are correct detections, but their inferred/transcription-risk provenance sends
them to review. Detection-only accounting therefore treats those useful
content reviews as false detection alarms. They are not counted as strict
errors or silently promoted to exact content. The multidimensional review-unit
diagnostic remains the appropriate place to evaluate content-fidelity review.

On the clean five-paper run, detection/system review capture remains 100%,
unsafe escape remains 0%, usable-ingestion coverage remains 100%, and burden
is 11.3990%. Review precision is 63.6364% because the router captures all 14
strict errors while also retaining content/transcription review for correct
recoveries. The new Adam false positive is routed rather than escaping.

## Verification

- 43 focused Docling tests passed.
- The complete repository suite passed: 191 tests.
- B4 CPU and hybrid acquisition replays completed 4/4 with no failures or
  degradation.
- Hardware canonical parity passed 4/4.
- The clean five-paper run completed 5/5 with no failure, degradation, or
  fallback.
- The three focused pause/resume, crash-recovery, and checkpoint-integrity
  tests passed again on 2026-07-27.
- The gold file was not edited or inferred from parser artifacts.

## Promotion status

The clean five-paper development result passes the strict precision, recall,
F1, reliability, and review-routing gates. The unified milestone report does
not mark full promotion because this increment has no matched clean five-paper
CPU run for a new hardware-parity measurement. B4 CPU/hybrid parity remains
valid for the four checksum-identical papers, but it is not silently extended
to Adam.

M4.3 is development-validated and remains pending the separately
human-adjudicated, checksum-disjoint unseen promotion set. Strict correctness
and the one reviewed Adam false positive remain fully visible.
