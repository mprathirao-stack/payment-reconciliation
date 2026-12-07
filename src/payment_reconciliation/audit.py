"""The audit trail: one row per record on each side, saying what was decided and why.

Every processor item and every ledger entry gets exactly one row, either ``matched`` (with the
rule and its counterpart) or ``break`` (with the likely cause). The settings in force are on
every row, so a reviewer can see what tolerance produced each decision.

With a bank statement, the bank leg adds a row for each payout as a deposit (kind ``deposit``) and
one for each bank line: matched, a break, or ``excluded`` for other account activity (payroll,
rent) that a card reconciliation leaves out, so every line of the statement is accounted for.

``primary_break`` marks the rows that count as one issue. A two-sided break (timing, FX, amount
mismatch) flags both records; only the processor row counts, valued at the processor's
settlement amount, so a single late booking is not reported as two problems.
"""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl

from payment_reconciliation.breaks import is_issue
from payment_reconciliation.matching import _to_date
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


def _bank_rows(rec: Reconciliation) -> list[pl.DataFrame]:
    """Matched payout and deposit rows from the bank leg, and the statement's other lines."""
    if rec.bank is None:
        return []
    out = []
    for side, items, own, other in (
        ("processor", rec.bank.payouts, "processor_id", "bank_id"),
        ("bank", rec.bank.deposits, "bank_id", "processor_id"),
    ):
        out.append(
            rec.bank.matches.join(
                items.select("record_id", "date", "amount_cents"), left_on=own, right_on="record_id"
            ).select(
                pl.lit(side).alias("side"),
                pl.col(own).alias("record_id"),
                pl.lit("deposit").alias("kind"),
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
        )
    other_lines = rec.bank.out_of_scope
    if other_lines.height:
        out.append(
            other_lines.select(
                pl.lit("bank").alias("side"),
                pl.col("line_id").cast(pl.String).alias("record_id"),
                pl.lit("other").alias("kind"),
                pl.lit(None, dtype=pl.String).alias("reference"),
                _to_date(other_lines, "posted_on").alias("date"),
                (pl.col("amount").cast(pl.Float64) * 100)
                .round(0)
                .cast(pl.Int64)
                .alias("amount_cents"),
                pl.lit("excluded").alias("outcome"),
                pl.lit(None, dtype=pl.String).alias("rule"),
                pl.lit(None, dtype=pl.String).alias("cause"),
                pl.lit(None, dtype=pl.String).alias("counterpart_id"),
                pl.lit(
                    "Doesn't name the processor: other account activity, outside a card "
                    "reconciliation."
                ).alias("reason"),
                pl.lit(False).alias("primary_break"),
            )
        )
    return out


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
        is_issue(rec.breaks).alias("primary_break"),
    )
    rows = pl.concat(
        [
            _matched_rows(rec, "processor", "processor_id", "ledger_id"),
            _matched_rows(rec, "ledger", "ledger_id", "processor_id"),
            *_bank_rows(rec),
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
