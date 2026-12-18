from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

Z_95 = 1.959963984540054

GateVerdict = Literal["pass", "fail", "inconclusive"]


@dataclass(frozen=True)
class Rate:
    """An observed proportion with its two-sided 95% Wilson interval."""

    events: int
    trials: int
    lower: float
    upper: float

    @property
    def value(self) -> float | None:
        return self.events / self.trials if self.trials else None

    def gate_at_most(self, limit: float) -> GateVerdict:
        """Decide a "no more than ``limit``" gate from the interval.

        A small sample that cannot settle the question is inconclusive; it is
        never reported as a pass.
        """

        if self.trials == 0:
            return "inconclusive"
        if self.upper <= limit:
            return "pass"
        if self.lower > limit:
            return "fail"
        return "inconclusive"

    def as_dict(self) -> dict[str, object]:
        return {
            "events": self.events,
            "trials": self.trials,
            "rate": self.value,
            "ci95_lower": self.lower,
            "ci95_upper": self.upper,
        }


def wilson_rate(events: int, trials: int) -> Rate:
    if trials < 0 or not 0 <= events <= trials:
        raise ValueError("events must be between zero and the number of trials")
    if trials == 0:
        return Rate(0, 0, 0.0, 1.0)
    proportion = events / trials
    z_squared = Z_95**2
    denominator = 1 + z_squared / trials
    centre = (proportion + z_squared / (2 * trials)) / denominator
    margin = (
        Z_95
        * math.sqrt(
            proportion * (1 - proportion) / trials
            + z_squared / (4 * trials * trials)
        )
        / denominator
    )
    return Rate(
        events,
        trials,
        0.0 if events == 0 else max(0.0, centre - margin),
        1.0 if events == trials else min(1.0, centre + margin),
    )


def trials_to_prove_at_most(limit: float) -> int:
    """Fewest zero-event trials whose upper bound is at or below ``limit``."""

    if not 0 < limit < 1:
        raise ValueError("limit must be between zero and one")
    return math.ceil(Z_95**2 * (1 - limit) / limit - 1e-9)
