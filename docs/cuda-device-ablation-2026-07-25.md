# CUDA device and segmentation ablation — 2026-07-25

This development-set experiment isolates the quality drop observed on the
RTX 2070 SUPER. The fixed human gold remained at SHA-256
`F683226171151D769D659CCC67BA697B1258C2D2D4745E87AAEDD89832F72D1D`.
Adam was excluded.

## Controlled acquisition results

| Condition | Scope | Docling wall | Peak job memory | Artifact bytes | t-SNE raw table / figure / formula |
|---|---:|---:|---:|---:|---:|
| M3.5 CPU, 24 GiB | B4 | 3,466.64 s | 20.13 GiB | 1,535,996 | 1 / 5 / 29 |
| CUDA, 8 GiB, 10-page segments | B4 | 216.38 s | 8.32 GiB | 536,332 | 0 / 2 / 13 |
| CUDA, 8 GiB, 4-page segments | B4 | 471.96 s | 8.32 GiB | 972,242 | 1 / 3 / 18 |
| CUDA, 8 GiB, 1-page segments | t-SNE | 492.27 s | 8.05 GiB | 336,950 | 1 / 5 / 29 |
| CUDA layout/table + CPU formula, 1-page | t-SNE | 2,949.13 s | 7.58 GiB | 362,836 | 1 / 5 / 29 |

The one-page CPU, one-page CUDA, and one-page hybrid t-SNE artifacts had
identical formula page, bounding-box, and `orig` keys for all 29 formulas.
Therefore CUDA layout inference itself did not lose any t-SNE formula regions
when page geometry was held constant.

Longer CUDA segments were the dominant cause of the recall loss. Moving from
ten-page to one-page CUDA segments restored t-SNE from 13 to 29 formulas and
from two to five figures. Matching four-page CPU/CUDA runs also produced
identical raw counts for BERT and ResNet.

## Formula-device isolation

The CUDA formula path emitted blank primary text for 22 of 29 t-SNE formulas.
The hybrid CPU formula path emitted nonblank text for all 29 and reproduced the
one-page CPU formula transcriptions exactly, 29/29. The CUDA formula path
matched those CPU transcriptions for only 6/29 formulas.

The hybrid is not an unqualified quality win: CPU CodeFormula output still
contains hallucinated trailing prose on some difficult formulas. The
precision-preserving fusion policy rejects those material conflicts and uses
the aligned GROBID payload. Hybrid and CPU canonical formula payload mappings
were identical; their only selection difference was a non-decision-changing
`0.000001` bounding-box containment variation caused by a fresh GROBID parse.

## Human-gold t-SNE score

The t-SNE annotations reuse M3.5 judgements only where the canonical prediction
was semantically identical. For the CUDA formula run, the two changed page-4
formula transcriptions were explicitly marked inexact.

| One-page t-SNE condition | Precision | Recall | F1 | Exact content | Formula exact content |
|---|---:|---:|---:|---:|---:|
| CUDA formula | 95.74% | 95.74% | 95.74% | 25.53% | 25.00% |
| CPU formula hybrid | 95.74% | 95.74% | 95.74% | 29.79% | 32.14% |

Formula-device choice did not change object detection once segmentation was
controlled. It changed content fidelity by 7.14 percentage points within the
formula slice and 4.26 points across the 47-object t-SNE paper.

## Decision

The original CUDA quality regression is principally a segmentation/batching
problem. Formula inference is a second, independent content-fidelity problem.

Do not promote ten-page CUDA segments. One-page CUDA restores specialist
membership but costs about 3.2 times the t-SNE Docling wall time of four-page
CUDA. CPU formula enrichment restores CPU-equivalent transcriptions and
canonical fallback behavior, but costs about six times the one-page CUDA wall
time on formula-heavy t-SNE.

The next production candidate should use adaptive segmentation: retry
structured pages at one page when a CUDA segment produces suspiciously sparse
tables, figures, or formulas. Keep CUDA formula inference by default, but route
blank, malformed, or low-confidence formula results to CPU enrichment or
GROBID fallback. A full B4 hybrid rerun is not informative because BERT,
ResNet, and NLU produced no specialist formulas in the matching CUDA
acquisitions; it would measure repeated CPU model initialization rather than a
new quality effect.
