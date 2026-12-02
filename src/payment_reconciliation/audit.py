"""The audit trail: one row per record on each side, saying what was decided and why.

Every processor item and every ledger entry gets exactly one row, either ``matched`` (with the
rule and its counterpart) or ``break`` (with the likely cause). The settings in force are on
every row, so a reviewer can see what tolerance produced each decision.

``primary_break`` marks the rows that count as one issue. A two-sided break (timing, FX, amount
mismatch) flags both records; only the processor row counts, valued at the processor's
settlement amount, so a single late booking is not reported as two problems.
"""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl

from payment_reconciliation.breaks import PAIRED_CAUSES
from payment_reconciliation.reconcile import Reconciliation

AUDIT_COLUMNS = (
    "run_at",
    "side",
    "record_id",
    "kind",
    "reference",
    "date",
    "amount_cents",
    "outcome",
    "rule",
    "cause",
    "counterpart_id",
    "reason",
    "primary_break",
    "date_window_days",
    "amount_tolerance_cents",
)


def _matched_rows(rec: Reconciliation, side: str, own: str, other: str) -> pl.DataFrame:
    items = rec.processor if side == "processor" else rec.ledger
    return rec.matches.join(
        items.select("record_id", "kind", "date", "amount_cents"),
        left_on=[own, "kind"],
        right_on=["record_id", "kind"],
    ).select(
        pl.lit(side).alias("side"),
        pl.col(own).alias("record_id"),
        "kind",
        "reference",
        "date",
        "amount_cents",
        pl.lit("matched").alias("outcome"),
        "rule",
        pl.lit(None, dtype=pl.String).alias("cause"),
        pl.col(other).alias("counterpart_id"),
        "reason",
        pl.lit(False).alias("primary_break"),
    )


def audit_trail(rec: Reconciliation, run_at: datetime | None = None) -> pl.DataFrame:
    """One row per record on each side, matched or not."""
    run_at = run_at or datetime.now(UTC).replace(microsecond=0)
    breaks = rec.breaks.select(
        "side",
        "record_id",
        "kind",
        "reference",
        "date",
        "amount_cents",
        pl.lit("break").alias("outcome"),
        pl.lit(None, dtype=pl.String).alias("rule"),
        "cause",
        "counterpart_id",
        pl.col("explanation").alias("reason"),
        ((pl.col("side") == "processor") | ~pl.col("cause").is_in(list(PAIRED_CAUSES))).alias(
            "primary_break"
        ),
    )
    rows = pl.concat(
        [
            _matched_rows(rec, "processor", "processor_id", "ledger_id"),
            _matched_rows(rec, "ledger", "ledger_id", "processor_id"),
            breaks,
        ]
    )
    return (
        rows.with_columns(
            pl.lit(run_at.isoformat()).alias("run_at"),
            pl.lit(rec.settings.date_window_days, dtype=pl.Int64).alias("date_window_days"),
            pl.lit(rec.settings.amount_tolerance_cents, dtype=pl.Int64).alias(
                "amount_tolerance_cents"
            ),
        )
        .select(AUDIT_COLUMNS)
        .sort("side", "date", "record_id", "kind")
    )
