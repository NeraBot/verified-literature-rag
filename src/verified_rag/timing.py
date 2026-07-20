from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Mapping, Sequence


INGESTION_STEPS = ("I1_parse", "I2_extract", "I3_verify", "I6_activate")

# Conservative laptop baselines. Local completed runs replace these once there
# are at least three usable samples for a stage.
BASELINE_SECONDS: dict[str, tuple[float, float]] = {
    "I1_parse": (30.0, 10.0),
    "I2_extract": (120.0, 75.0),
    "I3_verify": (120.0, 75.0),
    "I6_activate": (10.0, 0.0),
}


def _parse_timestamp(value: object) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _baseline(step: str, page_count: int) -> float:
    fixed, per_page = BASELINE_SECONDS[step]
    return fixed + per_page * max(page_count, 1)


def _historical_rates(
    connection: sqlite3.Connection, *, exclude_run_id: str
) -> dict[str, list[float]]:
    rates = {step: [] for step in INGESTION_STEPS}
    rows = connection.execute(
        """
        SELECT ps.step_name, ps.started_at, ps.finished_at, dv.page_count
        FROM pipeline_steps ps
        JOIN pipeline_runs r ON r.run_id = ps.run_id
        JOIN document_versions dv ON dv.document_version_id = r.document_version_id
        WHERE ps.status = 'completed' AND ps.started_at IS NOT NULL
          AND ps.finished_at IS NOT NULL AND dv.page_count > 0
          AND r.run_kind IN ('ingestion','re_extraction') AND ps.run_id <> ?
          AND ps.step_name IN ('I1_parse','I2_extract','I3_verify','I6_activate')
        """,
        (exclude_run_id,),
    ).fetchall()
    for row in rows:
        started = _parse_timestamp(row["started_at"])
        finished = _parse_timestamp(row["finished_at"])
        if started is None or finished is None:
            continue
        duration = (finished - started).total_seconds()
        if duration > 0:
            rates[row["step_name"]].append(duration / int(row["page_count"]))
    return rates


def estimate_run_timing(
    connection: sqlite3.Connection,
    run: Mapping[str, object],
    steps: Sequence[Mapping[str, object]],
    *,
    now: datetime | None = None,
) -> dict[str, object]:
    """Estimate an ingestion completion window without persisting derived state."""

    current_time = (now or datetime.now(UTC)).astimezone(UTC)
    started_at = _parse_timestamp(run.get("started_at"))
    elapsed_seconds = (
        max(0, round((current_time - started_at).total_seconds())) if started_at else 0
    )
    status = str(run.get("status") or "")
    current_step = run.get("current_step")
    if status in {"active", "completed"}:
        return {
            "elapsed_seconds": elapsed_seconds,
            "eta_lower_seconds": 0,
            "eta_upper_seconds": 0,
            "estimated_completion_at_lower": current_time.isoformat(timespec="seconds"),
            "estimated_completion_at_upper": current_time.isoformat(timespec="seconds"),
            "confidence": "complete",
            "basis": "completed",
            "historical_sample_count": 0,
        }
    if (
        status in {"failed", "cancelled", "paused", "recovery_required"}
        or current_step not in INGESTION_STEPS
    ):
        return {
            "elapsed_seconds": elapsed_seconds,
            "eta_lower_seconds": None,
            "eta_upper_seconds": None,
            "estimated_completion_at_lower": None,
            "estimated_completion_at_upper": None,
            "confidence": "unavailable",
            "basis": "not_running",
            "historical_sample_count": 0,
        }

    page_row = connection.execute(
        "SELECT page_count FROM document_versions WHERE document_version_id = ?",
        (run.get("document_version_id"),),
    ).fetchone()
    page_count = int(page_row["page_count"]) if page_row else 1
    rates = _historical_rates(connection, exclude_run_id=str(run["run_id"]))
    current_index = INGESTION_STEPS.index(str(current_step))
    current_started = None
    current_progress: tuple[int, int] | None = None
    for step in reversed(steps):
        if step.get("step_name") == current_step and step.get("status") == "running":
            current_started = _parse_timestamp(step.get("started_at"))
            progress_current = step.get("progress_current")
            progress_total = step.get("progress_total")
            if (
                progress_current is not None
                and progress_total is not None
                and int(progress_total) > 0
                and 0 < int(progress_current) <= int(progress_total)
            ):
                current_progress = (int(progress_current), int(progress_total))
            break
    current_stage_elapsed = (
        max(0.0, (current_time - current_started).total_seconds())
        if current_started
        else 0.0
    )

    lower_remaining = 0.0
    upper_remaining = 0.0
    history_samples = 0
    history_stages = 0
    remaining_stages = INGESTION_STEPS[current_index:]
    for index, step_name in enumerate(remaining_stages):
        samples = rates[step_name]
        if len(samples) >= 3:
            expected = median(samples) * page_count
            lower = expected * 0.75
            upper = expected * 1.35
            history_samples += len(samples)
            history_stages += 1
        else:
            expected = _baseline(step_name, page_count)
            lower = expected * 0.6
            upper = expected * 2.0
        if index == 0:
            if current_progress is not None and current_stage_elapsed > 0:
                progress_current, progress_total = current_progress
                progress_remaining = (
                    current_stage_elapsed
                    * (progress_total - progress_current)
                    / progress_current
                )
                lower = max(0.0, progress_remaining * 0.7)
                upper = max(expected * 0.1, progress_remaining * 1.6)
            else:
                lower = max(0.0, lower - current_stage_elapsed)
                upper = max(expected * 0.25, upper - current_stage_elapsed)
        lower_remaining += lower
        upper_remaining += upper

    eta_lower = max(5, round(lower_remaining))
    eta_upper = max(eta_lower, round(upper_remaining))
    if history_stages == len(remaining_stages) and history_samples >= 30:
        confidence = "high"
        basis = "local_history"
    elif history_stages == len(remaining_stages):
        confidence = "medium"
        basis = "local_history"
    elif current_progress is not None and history_stages:
        confidence = "medium"
        basis = "checkpoint_progress_and_history"
    elif current_progress is not None:
        confidence = "medium"
        basis = "checkpoint_progress"
    elif history_stages:
        confidence = "low"
        basis = "mixed"
    else:
        confidence = "low"
        basis = "laptop_baseline"
    return {
        "elapsed_seconds": elapsed_seconds,
        "eta_lower_seconds": eta_lower,
        "eta_upper_seconds": eta_upper,
        "estimated_completion_at_lower": (
            current_time + timedelta(seconds=eta_lower)
        ).isoformat(timespec="seconds"),
        "estimated_completion_at_upper": (
            current_time + timedelta(seconds=eta_upper)
        ).isoformat(timespec="seconds"),
        "confidence": confidence,
        "basis": basis,
        "historical_sample_count": history_samples,
    }
