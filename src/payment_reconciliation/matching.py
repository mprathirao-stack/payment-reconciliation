"""One-to-one matching of processor records to ledger entries, in ordered passes.

Both inputs are first turned into "items" with the same columns, so every rule compares like
with like:

    record_id, kind, date, amount_cents, currency, reference, parts

Processor fees are not separate records: each charge carries its own fee, while the ledger books
one fee entry per payout. So the processor side also gets one ``fee`` item per payout, the sum of
the fees on the transactions in it (``parts`` says how many).

Rules run in order. Each one only sees records that earlier rules left unmatched, and each record
is matched at most once:

1. ``exact``:    same kind, reference, currency and amount, on the same day.
2. ``tolerant``: same kind, reference and currency; dates within the window and amounts within
                 the tolerance set in ``Settings``.
3. ``rollup``:   a payout's summed fees against the ledger's fee entry for that payout (many
                 processor fees to one ledger entry), with the same window and tolerance.

Where a record has more than one candidate (for example a duplicated ledger entry), the closest
pair wins: fewest days apart, then smallest amount difference, then the earliest-booked record.
The engine never uses ids to decide whether something matches, only to break exact ties.

Only APIs shared by Polars 1.x and 2.x are used, because the browser demo runs Polars 1.x.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import polars as pl

KIND_BY_PROCESSOR_TYPE = {"charge": "sale", "refund": "refund", "payout": "cash"}
ITEM_COLUMNS = ("record_id", "kind", "date", "amount_cents", "currency", "reference", "parts")
MATCH_COLUMNS = (
    "rule",
    "processor_id",
    "ledger_id",
    "kind",
    "reference",
    "days_apart",
    "amount_diff_cents",
    "reason",
)


@dataclass(frozen=True)
class Settings:
    """How far apart two records may be and still count as the same transaction."""

    date_window_days: int = 3
    amount_tolerance_cents: int = 1

    def __post_init__(self) -> None:
        if self.date_window_days < 0:
            raise ValueError("date_window_days must be zero or more")
        if self.amount_tolerance_cents < 0:
            raise ValueError("amount_tolerance_cents must be zero or more")


@dataclass(frozen=True)
class MatchResult:
    matches: pl.DataFrame
    unmatched_processor: pl.DataFrame
    unmatched_ledger: pl.DataFrame


def _to_date(frame: pl.DataFrame, column: str) -> pl.Expr:
    """Accept dates already parsed, timestamps (kept as their calendar date) or ISO text."""
    dtype = frame.schema[column]
    if dtype == pl.Date:
        return pl.col(column)
    if isinstance(dtype, pl.Datetime):
        return pl.col(column).dt.date()
    return pl.col(column).cast(pl.String).str.slice(0, 10).str.to_date("%Y-%m-%d")


def _cents(column: str) -> pl.Expr:
    return (pl.col(column).cast(pl.Float64) * 100).round(0).cast(pl.Int64)


def processor_items(processor: pl.DataFrame) -> pl.DataFrame:
    """Charges, refunds and payouts from the processor export, plus one fee item per payout."""
    records = processor.filter(pl.col("type").is_in(list(KIND_BY_PROCESSOR_TYPE))).select(
        pl.col("txn_id").cast(pl.String).alias("record_id"),
        pl.col("type").replace_strict(KIND_BY_PROCESSOR_TYPE).alias("kind"),
        _to_date(processor, "created_on").alias("date"),
        _cents("amount").alias("amount_cents"),
        pl.col("currency").cast(pl.String),
        pl.col("reference").cast(pl.String),
        pl.lit(1, dtype=pl.Int64).alias("parts"),
    )
    return pl.concat([records, _fee_rollups(processor)])


def _fee_rollups(processor: pl.DataFrame) -> pl.DataFrame:
    """One item per payout: the fees on its charges and refunds, summed (negative, money out)."""
    if not {"fee", "payout_id"} <= set(processor.columns):
        return pl.DataFrame(schema=_item_schema())
    fees = (
        processor.filter(
            pl.col("type").is_in(["charge", "refund"]), pl.col("payout_id").is_not_null()
        )
        .group_by("payout_id")
        .agg(
            amount_cents=(-_cents("fee")).sum(),
            parts=pl.len().cast(pl.Int64),
            currency=pl.col("currency").first().cast(pl.String),
        )
    )
    payouts = processor.filter(pl.col("type") == "payout").select(
        pl.col("txn_id").cast(pl.String).alias("record_id"),
        pl.col("payout_id").cast(pl.String),
        _to_date(processor, "created_on").alias("date"),
    )
    return payouts.join(fees, on="payout_id").select(
        "record_id",
        pl.lit("fee").alias("kind"),
        "date",
        pl.col("amount_cents").cast(pl.Int64),
        "currency",
        pl.col("payout_id").alias("reference"),
        "parts",
    )


def _item_schema() -> dict[str, type[pl.DataType]]:
    types = {"date": pl.Date, "amount_cents": pl.Int64, "parts": pl.Int64}
    return {c: types.get(c, pl.String) for c in ITEM_COLUMNS}


def ledger_items(ledger: pl.DataFrame) -> pl.DataFrame:
    """Every ledger entry, as items."""
    return ledger.select(
        pl.col("entry_id").cast(pl.String).alias("record_id"),
        pl.col("kind").cast(pl.String),
        _to_date(ledger, "posted_on").alias("date"),
        _cents("amount").alias("amount_cents"),
        pl.col("currency").cast(pl.String),
        pl.col("reference").cast(pl.String),
        pl.lit(1, dtype=pl.Int64).alias("parts"),
    )


def _candidates(processor: pl.DataFrame, ledger: pl.DataFrame) -> pl.DataFrame:
    """Every processor/ledger pair that shares kind, reference and currency."""
    return (
        processor.join(ledger, on=["kind", "reference", "currency"], suffix="_gl")
        .with_columns(
            days_apart=(pl.col("date_gl") - pl.col("date")).dt.total_days().cast(pl.Int64),
            amount_diff_cents=pl.col("amount_cents_gl") - pl.col("amount_cents"),
        )
        .rename({"record_id": "processor_id", "record_id_gl": "ledger_id"})
    )


def _within(settings: Settings) -> list[pl.Expr]:
    return [
        pl.col("days_apart").abs() <= settings.date_window_days,
        pl.col("amount_diff_cents").abs() <= settings.amount_tolerance_cents,
    ]


def _exact(candidates: pl.DataFrame, settings: Settings) -> pl.DataFrame:
    return candidates.filter(
        pl.col("kind") != "fee", pl.col("days_apart") == 0, pl.col("amount_diff_cents") == 0
    )


def _tolerant(candidates: pl.DataFrame, settings: Settings) -> pl.DataFrame:
    return candidates.filter(pl.col("kind") != "fee", *_within(settings))


def _rollup(candidates: pl.DataFrame, settings: Settings) -> pl.DataFrame:
    return candidates.filter(pl.col("kind") == "fee", *_within(settings))


RULES: tuple[tuple[str, Callable[[pl.DataFrame, Settings], pl.DataFrame]], ...] = (
    ("exact", _exact),
    ("tolerant", _tolerant),
    ("rollup", _rollup),
)


def _reason(
    rule: str, days_apart: int, amount_diff_cents: int, n: int, reference: str, currency: str
) -> str:
    if rule == "exact":
        return "Same reference, amount and day."
    if rule == "rollup":
        txns = "1 transaction" if n == 1 else f"{n} transactions"
        head = f"Fees on {txns} in payout {reference} add up to the ledger fee entry"
    else:
        head = "Same reference"
    parts = [head]
    if days_apart:
        word = "day" if abs(days_apart) == 1 else "days"
        when = "later" if days_apart > 0 else "earlier"
        parts.append(f"ledger booked {abs(days_apart)} {word} {when}")
    if amount_diff_cents:
        parts.append(f"amounts differ by {currency} {amount_diff_cents / 100:+.2f}")
    if len(parts) == 1:
        return head + "."
    return "; ".join(parts) + ", within tolerance."


def _one_to_one(pairs: pl.DataFrame) -> pl.DataFrame:
    """Keep the closest pair for each record so nothing is matched twice."""
    ordered = pairs.with_columns(
        _days=pl.col("days_apart").abs(), _diff=pl.col("amount_diff_cents").abs()
    ).sort(["_days", "_diff", "date_gl", "ledger_id", "processor_id"])
    # A payout's cash and its fee total share an id, so records are keyed by (kind, id).
    used_processor: set[tuple[str, str]] = set()
    used_ledger: set[tuple[str, str]] = set()
    keep: list[bool] = []
    for kind, p_id, gl_id in zip(
        ordered["kind"], ordered["processor_id"], ordered["ledger_id"], strict=True
    ):
        p, gl = (kind, p_id), (kind, gl_id)
        take = p not in used_processor and gl not in used_ledger
        if take:
            used_processor.add(p)
            used_ledger.add(gl)
        keep.append(take)
    return ordered.filter(pl.Series(keep, dtype=pl.Boolean)).drop("_days", "_diff")


def _drop_matched(items: pl.DataFrame, pairs: pl.DataFrame, id_column: str) -> pl.DataFrame:
    """Remove matched items, by kind and id together."""
    matched = pairs.select("kind", pl.col(id_column).alias("record_id"))
    return items.join(matched, on=["kind", "record_id"], how="anti")


def _empty_matches() -> pl.DataFrame:
    numeric = {"days_apart", "amount_diff_cents"}
    schema = {c: (pl.Int64 if c in numeric else pl.String) for c in MATCH_COLUMNS}
    return pl.DataFrame(schema=schema)


def match(
    processor: pl.DataFrame, ledger: pl.DataFrame, settings: Settings | None = None
) -> MatchResult:
    """Match processor items to ledger items, one to one, rule by rule."""
    settings = settings or Settings()
    open_p, open_gl = processor, ledger
    found = [_empty_matches()]
    for rule, select in RULES:
        pairs = _one_to_one(select(_candidates(open_p, open_gl), settings))
        if pairs.height == 0:
            continue
        reasons = [
            _reason(
                rule,
                r["days_apart"],
                r["amount_diff_cents"],
                r["parts"],
                r["reference"],
                r["currency"],
            )
            for r in pairs.iter_rows(named=True)
        ]
        found.append(
            pairs.with_columns(
                rule=pl.lit(rule), reason=pl.Series(reasons, dtype=pl.String)
            ).select(MATCH_COLUMNS)
        )
        open_p = _drop_matched(open_p, pairs, "processor_id")
        open_gl = _drop_matched(open_gl, pairs, "ledger_id")
    return MatchResult(
        matches=pl.concat(found),
        unmatched_processor=open_p,
        unmatched_ledger=open_gl,
    )
