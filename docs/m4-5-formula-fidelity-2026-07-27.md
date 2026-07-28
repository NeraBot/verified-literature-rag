# M4.5 formula fidelity closeout

M4.5 is development-validated on the fixed five-paper `human-gold-v2` set.
Release promotion remains pending checksum-disjoint, independently
human-annotated unseen validation. No additional gold set was created for this
increment.

## What changed

- `formula-symbol-v4` trims prose-only OCR boundary noise from otherwise valid
  specialist formula payloads while retaining mathematical text such as
  `\text{and}` inside the expression.
- Terminal alignment artifacts, standalone equation labels, and dangling
  LaTeX line breaks are removed conservatively.
- A weak-support guard retains the structure payload when boundary repair is
  substantive but cross-parser symbol agreement is insufficient. This prevents
  semantically tempting repairs from regressing raw transcription fidelity.
- Repaired payloads carry reduced confidence unless the change is limited to
  unambiguous terminal syntax.

The checksum-matched replay changed nine formula payloads. Every change was
compared with fixed human gold; token F1, token sequence similarity, and the
worst critical operator/number/signed-number dimension were forbidden to
regress. Parser artifacts were not used as gold.

## Five-paper development score

The scored replay and both clean acquisition profiles are canonically
identical.

| Metric | M4.4 clean | M4.5 clean CPU | M4.5 clean Hybrid | Change |
|---|---:|---:|---:|---:|
| Overall precision | 97.22% | 97.22% | 97.22% | 0.00 pp |
| Overall recall | 96.15% | 96.15% | 96.15% | 0.00 pp |
| Overall F1 | 96.69% | 96.69% | 96.69% | 0.00 pp |
| Page accuracy | 99.60% | 99.60% | 99.60% | 0.00 pp |
| Strict exact content | 41.21% | 41.76% | 41.76% | +0.55 pp |
| Coordinate accuracy | 90.66% | 90.66% | 90.66% | 0.00 pp |
| Formula precision | 92.86% | 92.86% | 92.86% | 0.00 pp |
| Formula recall | 91.55% | 91.55% | 91.55% | 0.00 pp |
| Formula F1 | 92.20% | 92.20% | 92.20% | 0.00 pp |
| Formula strict exact content | 59.15% | 60.56% | 60.56% | +1.41 pp |
| Formula symbol fidelity | 52.11% | 57.75% | 57.75% | +5.63 pp |
| Formula transcription | 48.48% | 54.55% | 54.55% | +6.06 pp |
| Formula mean token F1 | 48.19% | 48.81% | 48.81% | +0.62 pp |
| Formula mean character accuracy | 37.67% | 38.40% | 38.40% | +0.74 pp |

The confusion matrix remains TP 175, FP 5, and FN 7. Detection membership,
page decisions, coordinates, table/figure outputs, and the t-SNE relationship
record are unchanged. Strict correctness was not improved merely by routing an
object to review.

The fidelity gains are meaningful but not a claim that formula transcription
is solved. Character accuracy and token F1 remain the largest measured parser
quality gaps and should continue to be quarantined by the review workflow when
critical symbols are unsupported.

## Clean CPU/Hybrid parity and compute

Both clean profiles completed all five papers with no failure, degradation,
fallback, missing artifact, or process-budget violation. Every one of the 55
execution segments resolved as required:

- CPU: `cpu/cpu`
- Hybrid: `cuda/cpu`

Hardware canonical parity v2 passes 5/5 directly between CPU and Hybrid and
between each clean run and the scored M4.5 replay.

| Profile | Combined processing time | Peak isolated job memory |
|---|---:|---:|
| `portable-cpu-8g-v1` | 114.95 min | 6,646.9 MiB |
| `accelerated-hybrid-8g-v1` | 80.87 min | 8,010.6 MiB |

Hybrid saves 34.08 minutes, is 29.65% faster, and provides 1.421x the
throughput of CPU while producing the same canonical result. The Hybrid peak
leaves about 181 MiB below the enforced 8,192 MiB ceiling, so the ceiling and
isolated-process monitoring remain mandatory. CPU remains the supported
portable path for systems without a compatible GPU.

## Review routing

The strict detection/system promotion view is unchanged:

- error-capture recall: 100%
- unsafe escape rate: 0%
- review precision: 60%
- reviewer burden: 10.42%
- usable-ingestion coverage: 100%

The broader diagnostic risk view remains non-promotional: 55.75% capture,
11.19% unsafe escape, and 19.60% burden. It is retained as honest diagnostic
evidence rather than credited as strict parser-error detection.

## Evidence

- Clean CPU:
  `data/evaluations/parser-ab-five-paper-m4-5-cpu-clean/er-d25c2845-4553-42bb-b913-91da6574739d`
- Clean Hybrid:
  `data/evaluations/parser-ab-five-paper-m4-5-hybrid-clean/er-60174786-ff42-4703-8d3f-75e075464a35`
- Scored replay:
  `data/evaluations/parser-ab-five-paper-m4-5-formula-fidelity-replay-r3/er-c044c34b-4c4a-412a-af8f-ff825fb69685`
- Frozen development manifest:
  `docs/evaluation-manifests/m3-5-development-v1.json`
- Frozen gold SHA-256:
  `F683226171151D769D659CCC67BA697B1258C2D2D4745E87AAEDD89832F72D1D`
  (182 objects)

Status: **human-gold-v2 development-set scored; pending unseen promotion
validation**.
