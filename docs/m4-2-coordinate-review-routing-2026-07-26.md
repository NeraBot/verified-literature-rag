# M4.2 coordinate review routing — 2026-07-26

## Scope

M4.2 closes the object-alignment gap for detected GROBID prose and metadata
coordinate failures. It does not rerun GROBID or Docling, alter canonical
parser membership, edit `human-gold-v2`, or convert a review request into a
strict success.

Definitive checksum-matched replay:

`data/evaluations/parser-ab-five-paper-m4-2-coordinate-routing-replay/er-c96a3927-86c1-4a70-bc7c-5fb198cf86ae`

All five cases completed without failure or degradation. Frozen
`human-gold-v2` validation passed with 182 objects and SHA-256
`F683226171151D769D659CCC67BA697B1258C2D2D4745E87AAEDD89832F72D1D`.

## Implementation

- `grobid-coordinate-risk-v1` is shared by replay benchmarks and production
  persistence.
- Front-matter identity fields use canonical key
  `grobid-metadata:identity`; keyword groups use
  `grobid-metadata:keywords`.
- Cross-page prose uses deterministic `grobid-chunk:<ordinal>` identities.
- Footnote-bearing prose followed by a same-section cross-page continuation
  uses `grobid-span:<left>-<right>`.
- Every candidate records content and source-anchor SHA-256 values, its
  identity basis, boxes, pages, disposition, and reason code.
- `review-object-identity-v1` freezes the candidate identity manifest in each
  replay attempt and production page map.
- `review-region-batch-v1` groups candidates by document and front-matter,
  page, or page-boundary region while preserving every individual signal.
- `GET /api/parser-review/batches` returns those grouped work units with their
  full constituent item list, highest severity, pages, and reason codes.
- Production persists active candidates and retains telemetry counts and
  identity-manifest checksums.

The active policy is deliberately narrow:

1. parsed author, affiliation, email, or keyword fields without dedicated
   field-level anchors;
2. prose crossing the first physical page boundary;
3. a footnote-bearing paragraph followed by a same-section paragraph crossing
   a page boundary.

Other cross-page prose is retained as telemetry and does not enter the human
queue.

## Explicit adjudication

Eleven new canonical identities were linked to existing detected
human-gold-v2 objects. The links were based on immutable TEI text, metadata,
boxes, pages, and human descriptions. No strict judgement was changed.

One active candidate, BERT `grobid-span:47-48`, is explicitly unlinked because
it covers the SQuAD v1.1 Table 2 discussion on pages 6–7 and the sparse gold
set has no corresponding prose object. It remains an unmatched review task
instead of being assigned to an unrelated gold object.

## Strict quality

Strict parser scores are unchanged:

| Metric | Result |
|---|---:|
| Precision | 97.1591% |
| Recall | 93.9560% |
| F1 | 95.5307% |
| Page accuracy | 99.0079% |
| Exact-content accuracy | 39.0110% |
| Coordinate accuracy | 89.5604% |

## Review-routing result

The eight detected prose-coordinate failures identified after M4.1 are all
captured:

| Detected failure class | Captured |
|---|---:|
| Metadata identity fields without dedicated boxes | 4/4 |
| Keywords without a dedicated box | 1/1 |
| First-page cross-boundary prose | 2/2 |
| Footnote-adjacent cross-boundary prose | 1/1 |
| **Total** | **8/8** |

The coordinate dimension contains 19 strict errors in total. Eleven belong to
objects that were not detected, so they cannot have a strict coordinate
prediction. M4.2 does not double-count a detection alert as a coordinate
prediction.

| Coordinate diagnostic | M4.1 | M4.2 | Change |
|---|---:|---:|---:|
| Captured coordinate errors | 0/19 | 8/19 | +8 |
| Coordinate capture | 0.00% | 42.11% | +42.11 pp |
| Coordinate review precision | n/a | 72.73% | new |
| Coordinate-row burden | 0.00% | 6.04% | +6.04 pp |
| Coordinate unsafe escape | 10.44% | 6.43% | -4.01 pp |

All-dimension diagnostics also improve:

| Diagnostic | M4.1 | M4.2 | Change |
|---|---:|---:|---:|
| Risk-row capture | 50.00% | 56.15% | +6.15 pp |
| Risk review precision | 65.66% | 66.36% | +0.70 pp |
| Risk-row burden | 17.81% | 19.78% | +1.98 pp |
| Risk unsafe escape | 14.22% | 12.78% | -1.44 pp |
| Review-unit capture | 69.00% | 78.00% | +9.00 pp |

Detection/system promotion metrics remain unchanged at 100% capture, 72.73%
review precision, 11.46% burden, and zero unsafe escapes. The unified
development milestone still passes.

## Batching and workload

The complete active queue contains 162 auditable candidates represented by 62
review batches. The batch-level precision is 62.90%, compared with 46.30% at
the individual-signal level. M4.2 adds 12 active coordinate candidates but
only 11 new region batches because the t-SNE front-matter identity and keyword
signals share a batch.

## Promotion boundary

This is development-set evidence. M4.2 still requires:

- a clean CPU and accelerated-hybrid confirmation to verify production
  persistence and cross-hardware identity parity;
- review-UI consumption of the batch endpoint as a single work unit;
- checksum-disjoint, independently human-annotated unseen validation.

The next formula/notation increment may reuse these identities, link
adjudications, and review batches, but it may not weaken strict formula,
content, or coordinate scoring.
