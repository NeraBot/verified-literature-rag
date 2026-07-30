# P2.5 Phase 2 evaluation and activation closeout

Status: **alpha-eligible on the frozen six-case development suite**

P2.5 evaluates the Phase 2 path by component instead of hiding a retrieval,
coverage, evidence, synthesis, abstention, or reviewer failure inside one
end-to-end score.

## Frozen boundary

The development boundary is:

- suite: `docs/evaluation-manifests/p2-5-development-v1.json`;
- observations:
  `docs/evaluation-manifests/p2-5-development-observations-v1.json`;
- suite ID: `p2-5-development-v1`;
- labels: `p2-5-six-case-development-v1`; and
- split: development, with parser promotion validation explicitly pending.

The six cases cover a single-paper method answer, two-paper agreement, qualified
numeric tension, a three-paper selection-budget boundary, a negative control,
and an injected unsafe miscitation that the independent reviewer must capture.
The observation file is deterministic fixture evidence, not a claim that a
production model consumed the recorded time or tokens.

## Evaluation contract

`phase2-component-evaluation-v1` reports separate metrics and gates for:

- relevant-paper retrieval recall and negative-control rejection;
- selected-paper coverage and budget loss;
- verified-evidence precision and recall;
- statement support and citation completeness;
- qualification and contradiction preservation;
- abstention precision and recall;
- reviewer capture, burden, and unsafe escape; and
- wall time, model calls, prompt/completion tokens, CPU/GPU time, and peak
  memory.

Every report binds the complete suite and observations by SHA-256. Migration
`0014_phase2_evaluation_activation.sql` stores the source payloads and report in
an append-only table. An alpha decision and a production-promotion decision are
different fields: development fixtures may authorize bounded alpha use, while
production promotion additionally requires a promotion split and passed
checksum-disjoint parser validation.

## Development result

The first persisted report passed all 14 gates:

- paper retrieval recall: 100%;
- negative-control rejection: 100%;
- selected-paper coverage: 100%, with zero budget loss;
- evidence precision/recall: 100% / 100%;
- statement support and citation completeness: 100% / 100%;
- qualification and contradiction preservation: 100% / 100%;
- abstention precision/recall: 100% / 100%;
- reviewer capture: 100%;
- reviewer burden: 0%;
- reviewer unsafe escape: 0%; and
- fixture accounting: 11 model calls, 1,330 prompt tokens, 252 completion
  tokens, 0.93 seconds total wall time, and 68 MiB peak memory.

The result is alpha-eligible and not production-promotion-eligible. That
distinction remains visible in the persisted report and API.

## Operator commands

```powershell
verified-rag phase2-evaluate `
  --suite docs/evaluation-manifests/p2-5-development-v1.json `
  --observations docs/evaluation-manifests/p2-5-development-observations-v1.json `
  --output data/evaluations/phase2/p2-5-development-v1/report.json
```

`GET /api/evaluations/phase2/latest` returns the latest immutable report.

## Remaining promotion dependency

P2.5 closes the deterministic Phase 2 development milestone. It does not
promote parser generalization. Production promotion remains blocked until the
checksum-disjoint source set is independently human annotated and passes its
parser gate.
