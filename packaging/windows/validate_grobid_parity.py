from __future__ import annotations

import argparse
import json
from pathlib import Path

from verified_rag.grobid_parity import validate_grobid_packaging_parity


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate packaged GROBID output against the fixed baseline."
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--source-directory", type=Path, required=True)
    parser.add_argument("--baseline-run", type=Path, required=True)
    parser.add_argument("--candidate-url", required=True)
    parser.add_argument("--output-report", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=float, default=300.0)
    args = parser.parse_args()

    report = validate_grobid_packaging_parity(
        manifest_path=args.manifest,
        source_directory=args.source_directory,
        baseline_run=args.baseline_run,
        candidate_url=args.candidate_url,
        timeout_seconds=args.timeout_seconds,
    )
    args.output_report.parent.mkdir(parents=True, exist_ok=True)
    args.output_report.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
