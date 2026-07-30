# M4.2 clean CPU/hybrid confirmation

Date: 2026-07-26
Evaluation split: fixed four-paper development subset
Gold: `human-gold-v2`, 135 B4 objects
Gold SHA-256:
`f683226171151d769d659ccc67ba697b1258c2d2d4745e87aaedd89832f72d1d`

## Conditions

The confirmation used fresh acquisition roots and did not replay parser
artifacts:

- portable CPU:
  `er-7d695235-f094-4872-822a-cb3eff364f32`;
- accelerated hybrid:
  `er-9bfbcb65-afb6-4e12-87ab-c5647022d217`.

Both conditions used the same BERT, t-SNE, ResNet, and NLU PDFs,
`region-value-v2`, one-page conversion segments, persistent per-paper workers,
an 8192 MiB isolated Docling job ceiling, and no CPU fallback. The CPU profile
resolved CPU layout/table and CPU formula inference. The hybrid profile
resolved CUDA layout/table and CPU formula inference.

All four pairs completed in each condition. There were no failed pairs,
degraded pairs, fallbacks, or missing terminal artifacts.

## Strict quality

CPU and hybrid produced identical canonical predictions under
`hardware-canonical-parity-v2` (4/4 attempts).

| Metric | CPU | Hybrid |
|---|---:|---:|
| Precision | 98.4962% | 98.4962% |
| Recall | 97.0370% | 97.0370% |
| F1 | 97.7612% | 97.7612% |
| Page accuracy | 99.0338% | 99.0338% |
| Exact-content accuracy | 29.6296% | 29.6296% |
| Coordinate accuracy | 91.8519% | 91.8519% |
| TP / FP / FN | 131 / 2 / 4 | 131 / 2 / 4 |

The hybrid canonical-selection hashes also match the prior M4.2 replay for
every B4 source. Human judgements were reused only after that exact match and
the CPU/hybrid membership, payload, page, and normalized-coordinate parity
check passed.

### Per-kind canonical quality

| Kind | Precision | Recall | F1 | Exact content | Coordinates |
|---|---:|---:|---:|---:|---:|
| Algorithm | 100.00% | 100.00% | 100.00% | 0.00% | 100.00% |
| Figure | 100.00% | 100.00% | 100.00% | 25.00% | 100.00% |
| Formula | 93.55% | 87.88% | 90.63% | 33.33% | 87.88% |
| Prose | 100.00% | 100.00% | 100.00% | 1.75% | 87.72% |
| Table | 100.00% | 100.00% | 100.00% | 95.83% | 100.00% |

There are no chart gold objects in this B4 subset.

## M4.2 review routing

The clean CPU and hybrid outcomes are identical:

| Operational metric | Result |
|---|---:|
| Detection/system error capture | 100.00% |
| Review precision | 85.71% |
| Review burden | 5.11% |
| Unsafe escape | 0.00% |
| Usable-ingestion coverage | 100.00% |
| Coordinate-row capture | 63.64% |
| Coordinate review precision | 70.00% |
| Coordinate-row burden | 7.41% |
| Coordinate unsafe escape | 3.20% |

The four papers contain 155 stable review identities, of which 105 are active
review tasks. They collapse into 49 page/region batches. CPU and hybrid emit
the same canonical batch hash:
`ab8b9654d27029a08e7bcc8973f89e0045e53621cd37bdf5829680eb85a75c2b`.

Per-paper review-identity manifests are also identical across devices:

| Paper | Objects | Active | Manifest SHA-256 |
|---|---:|---:|---|
| BERT | 30 | 17 | `00e42150a1d5205c054b007b18f44d00905a6de47e5e790b0f09ebd7adaa4d23` |
| t-SNE | 75 | 61 | `7bd38b7c566871b6a2371c3741234573baaf2d355c264670f0ee235ea0363723` |
| ResNet | 38 | 23 | `11b61cb3028c5acd2773542c2115958740a00a5035309dbfb3831b32616c2ac4` |
| NLU | 12 | 4 | `eeda924901fdc5c750b8454dbe8e3f2be779d02026d9e681709f6b2d0b42bdca` |

The unified milestone report passes for both conditions.

## Compute and memory

| Measurement | CPU | Hybrid | Hybrid change |
|---|---:|---:|---:|
| Combined parser wall time | 65.64 min | 47.37 min | -18.27 min (-27.83%) |
| Throughput multiplier | 1.000x | 1.386x | +38.6% |
| Peak isolated job memory | 6.440 GiB | 7.824 GiB | +1.384 GiB |
| Routed pages | 43 | 43 | unchanged |
| Model initializations | 4 | 4 | unchanged |
| Persistent worker batches | 4 | 4 | unchanged |

Hybrid retained about 180 MiB of headroom beneath the 8 GiB job ceiling.
Every one of the 43 conversion segments resolved to the requested layout
device and CPU formula device, with zero fallback.

## Decision

The clean confirmation closes the M4.2 CPU/hybrid acquisition and
cross-hardware identity-parity gate on the development set. Both profiles
remain supported: portable CPU preserves GPU-free operation, while accelerated
hybrid preserves the same canonical quality and review workload with a 27.83%
wall-time reduction.

Release promotion is still pending checksum-disjoint, independently
human-annotated unseen validation. The low prose exact-content and remaining
formula fidelity errors also remain real strict-quality targets; review routing
does not relabel them as correct.
