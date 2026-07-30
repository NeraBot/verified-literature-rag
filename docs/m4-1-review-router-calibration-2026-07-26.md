# M4.1 review-router calibration — 2026-07-26

## Scope

M4.1 calibrates the deterministic human-review router on the checksum-matched
five-paper development replay. It does not rerun GROBID or Docling, change a
canonical parser selection, or edit `human-gold-v2`.

Definitive replay:

`data/evaluations/parser-ab-five-paper-m4-1-router-calibration-replay/er-0b603de4-84af-4852-8b13-ae3f25f7ebc1`

All five cases completed without failure or degradation. The strict parser
score remains the M3.5 closeout score:

| Metric | Result |
|---|---:|
| Precision | 97.1591% |
| Recall | 93.9560% |
| F1 | 95.5307% |
| Page accuracy | 99.0079% |
| Exact-content accuracy | 39.0110% |
| Coordinate accuracy | 89.5604% |

## Corrected operational contract

The previous milestone report applied the 95% capture and 20% burden gates to
556 check-level rows spanning detection, content, coordinates, and system
integrity. That contract is infeasible on this development set: 130 rows are
strictly wrong, so capturing 95% requires routing at least 124/556 rows, or
22.30%, before any false alarm is possible.

M4.1 therefore publishes three explicit, non-interchangeable views:

1. `promotion_score`: object detection plus parser-system integrity. These are
   the safety gates for accepting or quarantining an ingestion.
2. `risk_score`: all strict detection, content, coordinate, and system rows.
   This remains a diagnostic and is never allowed to become correct merely
   because review was requested.
3. `review_unit_score`: all dimensions deduplicated to one row per annotated
   object, exposing the real object-level review workload.

This is an accounting correction, not a metric relaxation. Strict content and
coordinate accuracy remain visible and unchanged.

## Router changes

- Every candidate declares `queue_disposition=active|telemetry`.
- The zero-yield `visual_candidate_absent` and
  `table_soft_omission_or_conflict` groups are telemetry-only.
- A formula or visual coverage gap becomes active when the GROBID object count
  on a routed page exceeds the specialist count.
- Formula symbol/operator asymmetry creates a page-level region-ambiguity
  search for split or merged formulas.
- A specialist figure that requires a GROBID payload fallback creates a
  page-level visual-region ambiguity search.
- Exact object candidates still require adjudicated canonical links.
- Page-level candidates still match only undetected gold objects; they do not
  fan out to already-detected objects.
- Production persistence ignores telemetry candidates while retaining active
  and telemetry counts.

## Development results

Detection and system promotion scope:

| Metric | M4.0 | M4.1 | Change |
|---|---:|---:|---:|
| Error capture | 56.25% (9/16) | 100.00% (16/16) | +43.75 pp |
| Review precision | 60.00% | 72.73% | +12.73 pp |
| Review burden | 8.02% | 11.76% | +3.74 pp |
| Unsafe escape | 4.07% | 0.00% | -4.07 pp |
| Usable ingestion coverage | 96.26% | 100.00% | +3.74 pp |

The operational promotion report passes all configured strict, review,
reliability, and hardware-parity gates on the development replay.

The all-dimension diagnostic does **not** pass:

| Diagnostic | Result |
|---|---:|
| Error capture | 50.00% (65/130) |
| Review precision | 65.66% |
| Risk-row burden | 17.81% |
| Unsafe escape | 14.22% |
| Usable coverage | 88.31% |
| Coordinate errors captured | 0/19 |

The coordinate count includes errors blocked by missed detection; the
detection router now quarantines those missing objects, but that does not turn
their coordinate judgement into a strict success. The eight detected prose
coordinate errors still lack canonical GROBID prose-object links and remain
the next router-alignment task.

## Candidate inventory

The replay emits 150 active candidates and retains 20 telemetry candidates.
Candidate count is not object review burden: multiple signals may point to one
reviewed object or page. A later UI increment should batch candidates by
document, page, and physical region without changing auditable reason codes.

## Promotion boundary

M4.1 is development-set calibrated and is not release validation. The next
release gate remains the checksum-disjoint, independently human-annotated
unseen corpus. The next implementation increment should add canonical GROBID
prose/metadata object keys, coordinate-consistency signals, and page/region
batching before a clean CPU/hybrid confirmation.
