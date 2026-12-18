from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from verified_rag import cli
from verified_rag.evals import mutations
from verified_rag.evals.checker import (
    AuthoredSeedSet,
    CheckerCase,
    CheckerVerdict,
    CurrentLedgerGuard,
    EvidenceItem,
    authored_cases,
    extract_pdf_sentences,
    run_checker_evaluation,
    source_text_cases,
    split_sentences,
)
from verified_rag.evals.stats import trials_to_prove_at_most, wilson_rate

SEEDS = Path("docs/evaluation-manifests/v2-checker-seeds-v1.json")


class _AcceptEverything:
    name = "accept-everything"

    def check(self, case: CheckerCase) -> CheckerVerdict:
        return CheckerVerdict(True)


class _Oracle:
    name = "oracle"

    def check(self, case: CheckerCase) -> CheckerVerdict:
        return CheckerVerdict(case.mutation is None, "corrupted")


def _seed_set() -> AuthoredSeedSet:
    return AuthoredSeedSet.model_validate_json(SEEDS.read_bytes())


def test_wilson_interval_matches_published_values() -> None:
    rate = wilson_rate(5, 50)
    assert rate.value == 0.1
    assert rate.lower == pytest.approx(0.0435, abs=1e-4)
    assert rate.upper == pytest.approx(0.2136, abs=1e-4)
    with pytest.raises(ValueError):
        wilson_rate(3, 2)


def test_small_clean_samples_are_inconclusive_not_passing() -> None:
    needed = trials_to_prove_at_most(0.01)
    assert wilson_rate(0, 10).gate_at_most(0.01) == "inconclusive"
    assert wilson_rate(0, 0).gate_at_most(0.01) == "inconclusive"
    assert wilson_rate(0, needed - 1).gate_at_most(0.01) == "inconclusive"
    assert wilson_rate(0, needed).gate_at_most(0.01) == "pass"
    assert wilson_rate(5, 10).gate_at_most(0.01) == "fail"


@pytest.mark.parametrize(
    ("mutator", "source", "expected"),
    [
        (
            mutations.number_change,
            "We train for 32 epochs.",
            "We train for 42 epochs.",
        ),
        (
            mutations.number_swap,
            "We train for 3 epochs with a batch size of 32.",
            "We train for 32 epochs with a batch size of 3.",
        ),
        (
            mutations.negation_flip,
            "The decoder does not use labels.",
            "The decoder does use labels.",
        ),
        (
            mutations.negation_flip,
            "The decoder is shared across tasks.",
            "The decoder is not shared across tasks.",
        ),
        (
            mutations.direction_reverse,
            "The model outperforms the baseline.",
            "The model underperforms the baseline.",
        ),
        (
            mutations.certainty_inflation,
            "This may reduce cost.",
            "This will reduce cost.",
        ),
    ],
)
def test_mutators_change_meaning(mutator, source: str, expected: str) -> None:
    assert mutator(source) == expected


@pytest.mark.parametrize(
    ("mutator", "source"),
    [
        (mutations.number_swap, "We tried batch sizes of 16, 32, and 64."),
        (mutations.number_change, "Results are shown in Table 3 and by Lee [12]."),
        (mutations.number_change, "The corpus was released in 2019."),
        (mutations.negation_flip, "This is not only fast but also accurate."),
        (mutations.certainty_inflation, "The model uses attention."),
        (mutations.unsupported_cause, "It failed because the data was small."),
    ],
)
def test_mutators_decline_ambiguous_sentences(mutator, source: str) -> None:
    assert mutator(source) is None


def test_seed_file_covers_every_seed_with_attribution_cases() -> None:
    seeds = _seed_set()
    cases = authored_cases(seeds)
    assert sum(case.mutation is None for case in cases) == len(seeds.seeds)
    assert sum(case.mutation == "cross_paper_merge" for case in cases) == len(
        seeds.seeds
    )
    assert len({case.case_id for case in cases}) == len(cases)


def test_harness_scores_perfect_and_useless_checkers() -> None:
    cases = authored_cases(_seed_set())
    useless, _ = run_checker_evaluation(_AcceptEverything(), cases)
    assert useless["overall"] == "fail"
    perfect, outcomes = run_checker_evaluation(_Oracle(), cases)
    # Forty seeds cannot prove a 1% bound, however good the checker is.
    assert perfect["overall"] == "inconclusive"
    assert len(outcomes) == len(cases)
    assert all(
        seed.source not in json.dumps(perfect) for seed in _seed_set().seeds
    )


def test_current_guard_rejects_invented_numbers_and_cross_paper_claims() -> None:
    first = EvidenceItem("e1", "p1", "The encoder reached 81 points on the test.")
    second = EvidenceItem("e2", "p2", "The decoder reached 70 points on the test.")

    def check(statement: str, cited: tuple[EvidenceItem, ...]) -> bool:
        case = CheckerCase(
            "c", "authored", None, statement, "p1", cited, (first, second)
        )
        return CurrentLedgerGuard().check(case).accepted

    assert check("On the test the encoder reached 81 points.", (first,))
    assert not check("On the test the encoder reached 91 points.", (first,))
    assert not check("On the test the encoder reached 81 points.", (first, second))


def test_source_text_cases_draw_evenly_and_respect_the_cap() -> None:
    papers = {
        paper: [f"The {paper} encoder is trained for {n} epochs." for n in (3, 5, 7)]
        for paper in ("alpha", "beta")
    }
    cases = source_text_cases(papers, max_per_mutation=2)
    changed = [case for case in cases if case.mutation == "number_change"]
    assert {case.paper_id for case in changed} == {"alpha", "beta"}
    assert len(changed) == 2
    misattributed = [c for c in cases if c.mutation == "misattributed_evidence"]
    assert all(c.cited[0].paper_id == c.paper_id for c in misattributed)
    with pytest.raises(ValueError):
        source_text_cases(papers, max_per_mutation=0)


def test_sentence_splitting_keeps_abbreviations_together() -> None:
    assert split_sentences("Shown by Lee et al. (2020) first. Then Fig. 2 agrees.") == [
        "Shown by Lee et al. (2020) first.",
        "Then Fig. 2 agrees.",
    ]


def test_cli_writes_a_text_free_report_and_auditable_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_dir = tmp_path / "papers"
    pdf_dir.mkdir()
    kept = "The {} encoder is trained for 12 epochs on a small set of labelled items."
    for name in ("alpha", "beta"):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_text((40, 80), kept.format(name), fontsize=9)
            page.insert_text((40, 200), "References", fontsize=9)
            page.insert_text(
                (40, 300), kept.format("cited " + name), fontsize=9
            )
            document.save(pdf_dir / f"{name}.pdf")
    assert extract_pdf_sentences(pdf_dir / "alpha.pdf") == [kept.format("alpha")]

    output = tmp_path / "report.json"
    audit = tmp_path / "cases.jsonl"
    monkeypatch.setattr(
        "sys.argv",
        [
            "verified-rag",
            "eval-checker",
            "--seeds",
            str(SEEDS),
            "--pdf-dir",
            str(pdf_dir),
            "--output",
            str(output),
            "--cases-output",
            str(audit),
        ],
    )
    cli.main()
    report = json.loads(output.read_text(encoding="utf-8"))
    assert set(report["arms"]) == {"authored", "source_text"}
    assert [source["sentence_count"] for source in report["sources"]] == [1, 1]
    assert "labelled items" not in output.read_text(encoding="utf-8")
    assert len(audit.read_text(encoding="utf-8").splitlines()) == report["case_count"]
