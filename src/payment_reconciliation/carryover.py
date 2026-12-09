"""Carry open breaks from one run to the next, and say how long each has stayed open.

A reconciliation is run again at every close (or every week). An issue that was open last time
and is still open now is the same piece of work, so it keeps what the team wrote against it:
its owner, status and resolution notes, and the date it was first flagged. The new work list
then shows, for every issue:

- ``first_flagged``: the as-of date of the first run that flagged it
- ``runs_open``: how many runs in a row it has been open (1 = new this run)
- ``days_open``: days from ``first_flagged`` to this run's as-of date

Issues on last run's list that are no longer open are reported as cleared since last run, with
what the team wrote about them, so nothing drops off the list without a trace.

An issue is the same issue when its ``issue_key`` (side, kind and record id) is the same. Its
likely cause may change between runs: a ledger entry that arrives late turns "missing in
ledger" into "timing". It is still the same open item, so it keeps its history.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import polars as pl

from payment_reconciliation.inputs import InputError, read_csv_bytes

CARRY_COLUMNS = ("first_flagged", "runs_open", "days_open")
# What a team fills in on the work list, carried to the next run.
TEAM_COLUMNS = ("owner", "status", "resolution")
# What a previous work list must have to be carried forward.
PREVIOUS_REQUIRED = ("issue_key", "first_flagged", "runs_open", *TEAM_COLUMNS)


@dataclass(frozen=True)
class CarryOver:
    work_list: pl.DataFrame  # this run's issues, with history columns
    cleared: pl.DataFrame  # last run's issues that are no longer open
    carried: int  # issues open last run and still open
    new: int  # issues first flagged this run


def first_run(issues: pl.DataFrame, as_of: date) -> pl.DataFrame:
    """History columns for a run with nothing before it: everything is new."""
    return issues.with_columns(
        pl.lit(as_of).alias("first_flagged"),
        pl.lit(1).alias("runs_open"),
        pl.lit(0).alias("days_open"),
    )


def read_previous(contents: bytes, name: str) -> pl.DataFrame:
    """Read last run's work list (the CSV this tool writes), keeping only what is carried."""
    frame = read_csv_bytes(contents, name)
    missing = [c for c in PREVIOUS_REQUIRED if c not in frame.columns]
    if missing:
        raise InputError(
            f"{name} isn't a work list from this tool: it has no {', '.join(missing)} "
            "column. Use the work list downloaded from the previous run."
        )
    try:
        return frame.select(
            "issue_key",
            pl.col("first_flagged").str.to_date("%Y-%m-%d"),
            pl.col("runs_open").cast(pl.Int64),
            *[pl.col(c).fill_null("") for c in TEAM_COLUMNS],
            *[c for c in ("cause", "amount", "currency", "reference") if c in frame.columns],
        )
    except pl.exceptions.PolarsError as exc:
        raise InputError(
            f"{name}: first_flagged must be dates (YYYY-MM-DD) and runs_open whole numbers."
        ) from exc


def carry_over(issues: pl.DataFrame, previous: pl.DataFrame | None, as_of: date) -> CarryOver:
    """Join this run's issues to last run's work list on ``issue_key``."""
    if previous is None:
        return CarryOver(first_run(issues, as_of), previous_cleared_empty(), 0, issues.height)

    history = previous.select(
        "issue_key",
        pl.col("first_flagged").alias("_first"),
        pl.col("runs_open").alias("_runs"),
        *[pl.col(c).alias(f"_{c}") for c in TEAM_COLUMNS],
    )
    joined = issues.join(history, on="issue_key", how="left")
    seen = pl.col("_first").is_not_null()
    work = joined.with_columns(
        pl.when(seen).then(pl.col("_first")).otherwise(pl.lit(as_of)).alias("first_flagged"),
        pl.when(seen).then(pl.col("_runs") + 1).otherwise(1).alias("runs_open"),
        # Keep what the team wrote; a new issue starts blank and open.
        *[
            pl.when(seen & (pl.col(f"_{c}") != ""))
            .then(pl.col(f"_{c}"))
            .otherwise(pl.col(c))
            .alias(c)
            for c in TEAM_COLUMNS
        ],
    ).with_columns((pl.lit(as_of) - pl.col("first_flagged")).dt.total_days().alias("days_open"))
    work = work.select(*issues.columns, *CARRY_COLUMNS)
    carried = int(joined.select(seen.sum()).item())

    still_open = issues.select("issue_key")
    cleared = previous.join(still_open, on="issue_key", how="anti").select(
        *[c for c in ("cause", "amount", "currency", "reference") if c in previous.columns],
        "issue_key",
        "first_flagged",
        "runs_open",
        *TEAM_COLUMNS,
    )
    return CarryOver(work, cleared, carried, issues.height - carried)


def previous_cleared_empty() -> pl.DataFrame:
    """An empty 'cleared since last run' table, for a first run."""
    return pl.DataFrame(
        schema={
            "issue_key": pl.String,
            "first_flagged": pl.Date,
            "runs_open": pl.Int64,
            **{c: pl.String for c in TEAM_COLUMNS},
        }
    )


def exports_as_of(
    processor: pl.DataFrame,
    ledger: pl.DataFrame,
    bank: pl.DataFrame | None,
    cutoff: date,
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame | None]:
    """The same exports as they stood on an earlier date: records dated after it are dropped.

    Used to show a "last run" for the sample month without asking for a second set of files.
    """
    from payment_reconciliation.matching import _to_date

    def upto(frame: pl.DataFrame, column: str) -> pl.DataFrame:
        return frame.filter(_to_date(frame, column) <= cutoff)

    return (
        upto(processor, "created_on"),
        upto(ledger, "posted_on"),
        None if bank is None else upto(bank, "posted_on"),
    )


# The sample's "last run" is two weeks before the sample month's as-of date: far enough back that
# some of today's issues are new and some of that run's issues have since cleared.
SAMPLE_WEEKS_BACK = 2
# Who the sample's last run assigned its largest issues to (synthetic names).
SAMPLE_OWNERS = ("Ada", "Rex")


def sample_last_run(
    processor: pl.DataFrame,
    ledger: pl.DataFrame,
    bank: pl.DataFrame | None,
    as_of: date,
    settings: object | None = None,
) -> tuple[pl.DataFrame, date]:
    """A previous work list for the sample month: the same data two weeks earlier.

    Its four largest issues are assigned (to the synthetic owners above) and marked as being
    investigated, so the next run shows the team's notes carried forward.
    """
    from datetime import timedelta

    from payment_reconciliation.audit import audit_trail
    from payment_reconciliation.breaks import work_list
    from payment_reconciliation.matching import Settings
    from payment_reconciliation.reconcile import reconcile
    from payment_reconciliation.scorecard import scorecard

    cutoff = as_of - timedelta(weeks=SAMPLE_WEEKS_BACK)
    p, g, b = exports_as_of(processor, ledger, bank, cutoff)
    rec = reconcile(p, g, settings if isinstance(settings, Settings) else None, b)
    then = scorecard(audit_trail(rec)).as_of
    issues = first_run(work_list(rec.breaks), then)
    # Issues 1-4 (the largest): odd ones to the first owner, even ones to the second.
    assigned = pl.col("issue") <= 4
    owner = pl.when(pl.col("issue") % 2 == 1).then(pl.lit(SAMPLE_OWNERS[0]))
    issues = issues.with_columns(
        pl.when(assigned)
        .then(owner.otherwise(pl.lit(SAMPLE_OWNERS[1])))
        .otherwise("owner")
        .alias("owner"),
        pl.when(assigned).then(pl.lit("investigating")).otherwise("status").alias("status"),
    )
    return issues, then
