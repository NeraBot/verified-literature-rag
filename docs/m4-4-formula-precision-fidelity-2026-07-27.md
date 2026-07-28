# M4.4 formula precision and fidelity closeout

M4.4 is development-validated on the fixed five-paper `human-gold-v2` set.
Release promotion remains pending checksum-disjoint, independently
human-annotated unseen validation.

## What changed

- `formula-symbol-v3` rejects the malformed Adam Lemma 10.3 native-display
  duplicate while retaining the valid canonical formula.
- `inline-formula-consensus-v2` retains all three BERT inline/compound
  recoveries introduced in M4.3.
- `formula-relationship-v1` records the t-SNE diffusion-map kernel as
  `formula-relationship:diffusion-map:19-20:14-15`. The relationship carries
  the split/partial-overlap evidence without adding a duplicate canonical
  formula.
- Formula payload selection now protects the structure source when specialist
  output contains pathological filler, a split/merge symbol-count imbalance,
  or an unsupported critical numeric/operator conflict. Independently
  supported specialist improvements remain eligible.
- Formula token diagnostics now preserve recursive fraction semantics and
  sanitize repeated trailing `\text`/`\intertext` filler.

The Adam and t-SNE boundary decisions were checked against the fixed human
gold and original PDFs. Gold was not edited, recreated, or inferred from
parser output.

## Five-paper development score

The final replay and both clean acquisition profiles are canonically
identical.

| Metric | M4.3 clean Hybrid | M4.4 clean CPU | M4.4 clean Hybrid | M4.4 change |
|---|---:|---:|---:|---:|
| Overall precision | 96.67% | 97.22% | 97.22% | +0.56 pp |
| Overall recall | 95.60% | 96.15% | 96.15% | +0.55 pp |
| Overall F1 | 96.13% | 96.69% | 96.69% | +0.55 pp |
| Page accuracy | 99.60% | 99.60% | 99.60% | 0.00 pp |
| Strict exact content | 39.56% | 41.21% | 41.21% | +1.65 pp |
| Coordinate accuracy | 90.66% | 90.66% | 90.66% | 0.00 pp |
| Formula precision | 91.43% | 92.86% | 92.86% | +1.43 pp |
| Formula recall | 90.14% | 91.55% | 91.55% | +1.41 pp |
| Formula F1 | 90.78% | 92.20% | 92.20% | +1.42 pp |
| Formula strict exact content | 54.93% | 59.15% | 59.15% | +4.23 pp |
| Formula symbol fidelity | 45.07% | 52.11% | 52.11% | +7.04 pp |
| Formula transcription | 42.42% | 48.48% | 48.48% | +6.06 pp |

The final overall confusion counts are TP 175, FP 5, and FN 7. Formula
content diagnostics are 48.19% mean token F1 and 37.67% mean character
accuracy. These are meaningful improvements, but formula transcription and
symbol fidelity remain the principal quality weaknesses.

## Clean CPU/Hybrid parity and compute

Both clean profiles completed all five papers with no failed pair,
degradation, CPU fallback, missing artifact, or process-budget violation.
Hardware parity v2 passed 5/5, and the clean Hybrid output also matches the
final M4.4 replay 5/5.

| Profile | Execution/formula device | Routed segments | Combined processing time | Peak isolated job memory |
|---|---|---:|---:|---:|
| `portable-cpu-8g-v1` | CPU / CPU | 55 | 116.40 min | 6,641.0 MiB |
| `accelerated-hybrid-8g-v1` | CUDA / CPU | 55 | 82.28 min | 8,012.2 MiB |

Hybrid saves 34.12 minutes, is 29.31% faster, and provides 1.415x the
throughput of CPU while producing the same canonical result. Its peak is
within the 8,192 MiB ceiling but leaves only about 180 MiB of headroom, so the
memory limit must remain enforced and monitored. CPU remains the portable
profile for systems without a compatible GPU.

The first launch attempt stopped at the GROBID health preflight because Docker
Desktop was not running. No parser benchmark started or failed. GROBID was
recovered, health-checked, and the unchanged clean sequence then completed.

## Review routing

The strict detection/system promotion view routes 20 of 192 units:

- error capture recall: 100%
- unsafe escape rate: 0%
- review precision: 60%
- reviewer burden: 10.42%
- usable-ingestion coverage: 100%

The broader diagnostic risk view is intentionally not promoted: it has 56.41%
capture, 11.41% unsafe escape, and 19.60% burden. This distinction prevents
general content-risk alerts from being credited as strict parser-error
detection.

## Evidence

- Clean CPU:
  `data/evaluations/parser-ab-five-paper-m4-4-cpu-clean/er-5e623b19-ed21-456a-8f4a-297ce3ad455f`
- Clean Hybrid:
  `data/evaluations/parser-ab-five-paper-m4-4-hybrid-clean/er-3266cd0f-55cd-47ea-997c-c9521baeaec3`
- Final replay:
  `data/evaluations/parser-ab-five-paper-m4-4-final-replay/er-b76d2bda-2607-43ad-8872-23e02b839c05`
- Frozen development manifest:
  `docs/evaluation-manifests/m3-5-development-v1.json`
- Frozen gold SHA-256:
  `F683226171151D769D659CCC67BA697B1258C2D2D4745E87AAEDD89832F72D1D`
  (182 objects)

Status: **human-gold-v2 development-set scored; pending unseen promotion
validation**.
