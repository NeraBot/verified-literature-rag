# Persistent Docling worker benchmark — 2026-07-25

This development-set benchmark tests whether Docling can preserve one-page
conversion geometry while reusing initialized models across all routed pages
of a paper. It compares matched clean CPU and hybrid runs under the same
8 GiB isolated-process ceiling. The hybrid uses CUDA for layout/table
acquisition and CPU for formula enrichment.

The frozen `human-gold-v2` file remained at SHA-256
`F683226171151D769D659CCC67BA697B1258C2D2D4745E87AAEDD89832F72D1D`.
The scored B4 subset contains 135 objects from BERT, t-SNE, ResNet, and NLU;
Adam is excluded. Both conditions completed 4/4 papers without failure,
degradation, retry, or CPU fallback.

## Matched configuration

| Setting | CPU | Hybrid |
|---|---|---|
| Layout/table profile | CPU | CUDA device 0 |
| Formula profile | CPU | CPU |
| Conversion segment | 1 page | 1 page |
| Worker batch | Up to 100 pages | Up to 100 pages |
| Isolated memory ceiling | 8,192 MiB | 8,192 MiB |
| Routing and fusion | `region-value-v2`, `review-aware-fusion-v4`, `table-cell-v3` | Same |

One worker batch and one model initialization were recorded for each paper,
while the conversion envelope retained 42 one-page segments. This separates
quality-preserving page geometry from model lifecycle.

## Strict human-gold score

CPU and hybrid received identical judgments and scores.

| Metric | CPU | Hybrid | Difference |
|---|---:|---:|---:|
| Precision | 98.43% | 98.43% | 0.00 pp |
| Recall | 92.59% | 92.59% | 0.00 pp |
| F1 | 95.42% | 95.42% | 0.00 pp |
| Page accuracy | 98.55% | 98.55% | 0.00 pp |
| Exact-content accuracy | 28.89% | 28.89% | 0.00 pp |
| Coordinate accuracy | 88.89% | 88.89% | 0.00 pp |
| True / false positive / false negative | 125 / 2 / 10 | 125 / 2 / 10 | Identical |

Compared with the full-utilization M3.5 clean run, precision, recall, F1,
page accuracy, and coordinate accuracy are unchanged. Exact-content accuracy
improves from 26.67% to 28.89% (+2.22 percentage points): three additional
tables are strictly exact after the current cell-aware specialist selection.

### Per-kind score

| Kind | Precision | Recall | F1 | Exact content | Coordinates |
|---|---:|---:|---:|---:|---:|
| Algorithm | 100.00% | 100.00% | 100.00% | 0.00% | 100.00% |
| Figure | 100.00% | 95.00% | 97.44% | 25.00% | 95.00% |
| Formula | 93.55% | 87.88% | 90.63% | 33.33% | 87.88% |
| Prose | 100.00% | 91.23% | 95.41% | 0.00% | 82.46% |
| Table | 100.00% | 100.00% | 100.00% | 95.83% | 100.00% |

The remaining strict-content deficit is concentrated in prose, formula, and
figure transcription. Table cell text, grid structure, ordering, presence,
page, and coordinates are all 24/24; table transcription is 14/15.

## Compute and memory

| Measurement | CPU | Hybrid | Hybrid change |
|---|---:|---:|---:|
| Total wall time | 64m 53.22s | 45m 19.74s | -19m 33.49s (-30.14%) |
| Docling wall time | 64m 04.96s | 44m 35.38s | -19m 29.58s (-30.42%) |
| Throughput | 1.00x | 1.43x | +43.15% |
| Peak isolated job memory | 6.41 GiB | 7.84 GiB | +1.43 GiB (+22.23%) |
| 8 GiB ceiling use | 80.14% | 97.96% | +17.82 pp |
| Ceiling headroom | 1,627 MiB | 167 MiB | -1,460 MiB |

Per-paper Docling wall-time reductions were 71.44% for BERT, 27.56% for
t-SNE, 41.69% for ResNet, and 66.84% for NLU. The hybrid is materially faster,
but its 167 MiB measured headroom is too small to treat the 8 GiB ceiling as
comfortable across arbitrary hardware and PDFs. Memory-limit recovery and
lower-batch fallback remain required production safeguards.

Persistent batching also reduced the historical one-page t-SNE hybrid time
from 2,949.13 seconds to 2,493.25 seconds (-15.46%). The historical CPU recovery
numbers are not a clean matched baseline because they include failed
multi-page attempts and a GROBID service interruption.

## Parity audit

CPU and hybrid have identical:

- GROBID prose projections;
- canonical object counts and semantic membership;
- table, figure, and formula payload/transcription content;
- strict correctness and coordinate-correctness judgments; and
- per-paper/per-kind human-gold scores.

The byte-level `document.hybrid-selection.json` SHA-256 values differ for BERT,
t-SNE, and ResNet, and match for NLU. Record-level inspection attributes the
differences only to CPU/CUDA floating-point bounding boxes; payload content is
identical for every changed record. Consequently, semantic quality parity
passes, but strict byte-for-byte canonical hash parity does not.

Promotion should keep these as separate gates: exact artifact reproducibility
must not be claimed until canonical coordinate serialization is made
device-stable (for example, a documented fixed precision), while semantic
hardware parity can compare content and coordinates under the scorer's
established tolerance.

## Decision

The hybrid profile is the preferred accelerated candidate for the next unseen
benchmark because it preserves the matched development score while reducing
wall time by about 30%. It is not fully promoted: unseen human-gold validation,
memory-headroom stress testing, and a device-stable canonical signature remain
open. CPU remains the conservative compatibility profile.
