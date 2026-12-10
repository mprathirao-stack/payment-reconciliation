"""The bank leg of the three-way match: processor payouts against bank statement deposits.

The processor ↔ ledger engine (``matching``, ``breaks``) already checks that each payout was booked
as cash in the ledger. This module checks the third side: that the money arrived at the bank.

1. **Scope.** A bank statement has other activity (payroll, rent, transfers). Only lines whose
   description names the processor are in scope; the rest are kept aside, never flagged.
2. **Reference.** Most deposits name their payout id in the description; some banks cut it off.
   A deposit's reference is the payout id found in its description, or empty.
3. **Match, one to one, in two passes.** ``bank_reference``: the deposit names the payout, within
   the date window and amount tolerance. ``bank_amount``: a deposit with no payout id, matched on
   the same amount within the window (the closest pair wins, as in the ledger leg).
4. **Explain what's left.** A deposit naming an open payout: ``timing`` if the amount agrees,
   otherwise ``deposit_mismatch`` (both sides flagged). A deposit with no id: ``timing`` if an open
   payout has the same amount. Any other deposit: ``unexpected_deposit``. A payout with no deposit:
   ``deposit_missing``.

Payouts are negative at the processor (money out) and deposits positive at the bank (money in),
so a payout's expected deposit is its amount with the sign flipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import polars as pl

from payment_reconciliation.breaks import BREAK_COLUMNS
from payment_reconciliation.matching import Settings, _one_to_one, _to_date

DEFAULT_PROCESSOR_NAME = "CARDCO"  # how the sample's (fictional) processor appears on bank lines
DEPOSIT = "deposit"
BANK_MATCH_COLUMNS = (
    "rule",
    "processor_id",
    "bank_id",
    "reference",
    "days_apart",
    "amount_diff_cents",
    "reason",
)


@dataclass(frozen=True)
class BankResult:
    payouts: pl.DataFrame  # each payout as the deposit the bank should show
    deposits: pl.DataFrame  # bank lines in scope, as items
    out_of_scope: pl.DataFrame  # other account activity, as given
    matches: pl.DataFrame
    breaks: pl.DataFrame


def _cents(column: str) -> pl.Expr:
    return (pl.col(column).cast(pl.Float64) * 100).round(0).cast(pl.Int64)


def _money(cents: int, currency: str) -> str:
    return f"{currency} {cents / 100:,.2f}"


def _days(n: int) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


def payout_items(processor_items: pl.DataFrame) -> pl.DataFrame:
    """Processor payouts as the deposits the bank should show: same id, sign flipped."""
    return processor_items.filter(pl.col("kind") == "cash").with_columns(
        pl.lit(DEPOSIT).alias("kind"), (-pl.col("amount_cents")).alias("amount_cents")
    )


def bank_items(
    bank: pl.DataFrame, payout_references: set[str], processor_name: str
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Split the statement into processor deposits (as items) and other activity."""
    name = processor_name.strip().lower()
    in_scope = (
        pl.col("description").cast(pl.String).str.to_lowercase().str.contains(name, literal=True)
    )
    ours, other = bank.filter(in_scope), bank.filter(~in_scope)
    references = [
        next(
            (t for t in re.findall(r"[A-Za-z0-9_\-]+", text or "") if t in payout_references), None
        )
        for text in ours["description"].cast(pl.String).to_list()
    ]
    items = ours.select(
        pl.col("line_id").cast(pl.String).alias("record_id"),
        pl.lit(DEPOSIT).alias("kind"),
        _to_date(ours, "posted_on").alias("date"),
        _cents("amount").alias("amount_cents"),
        pl.col("currency").cast(pl.String),
        pl.Series("reference", references, dtype=pl.String),
        pl.lit(1, dtype=pl.Int64).alias("parts"),
    )
    return items, other


def _pairs(payouts: pl.DataFrame, deposits: pl.DataFrame, on: list[str]) -> pl.DataFrame:
    """Candidate payout/deposit pairs, in the column names ``_one_to_one`` expects."""
    return (
        payouts.join(deposits, on=on, suffix="_gl")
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


def _reason(rule: str, days: int, diff: int, reference: str, currency: str) -> str:
    when = (
        "the same day" if days == 0 else f"{_days(abs(days))} {'later' if days > 0 else 'earlier'}"
    )
    head = (
        f"Deposit names payout {reference}; arrived {when}"
        if rule == "bank_reference"
        else f"No payout id on the deposit; same amount as payout {reference}, arrived {when}"
    )
    if diff:
        return f"{head}; amounts differ by {currency} {diff / 100:+.2f}, within tolerance."
    return head + "."


def _take(pairs: pl.DataFrame, rule: str) -> pl.DataFrame:
    chosen = _one_to_one(pairs.with_columns(pl.lit(DEPOSIT).alias("kind")))
    reasons = [
        _reason(rule, r["days_apart"], r["amount_diff_cents"], r["reference"], r["currency"])
        for r in chosen.iter_rows(named=True)
    ]
    return chosen.select(
        pl.lit(rule).alias("rule"),
        "processor_id",
        pl.col("ledger_id").alias("bank_id"),
        "reference",
        "days_apart",
        "amount_diff_cents",
        pl.Series("reason", reasons, dtype=pl.String),
    )


def _empty_matches() -> pl.DataFrame:
    numeric = {"days_apart", "amount_diff_cents"}
    return pl.DataFrame(
        schema={c: (pl.Int64 if c in numeric else pl.String) for c in BANK_MATCH_COLUMNS}
    )


def match_bank(
    processor_items: pl.DataFrame,
    bank: pl.DataFrame,
    settings: Settings,
    processor_name: str = DEFAULT_PROCESSOR_NAME,
) -> BankResult:
    """Match payouts to bank deposits and explain every one left over."""
    payouts = payout_items(processor_items)
    deposits, other = bank_items(bank, set(payouts["reference"].drop_nulls()), processor_name)

    by_reference = _take(
        _pairs(payouts, deposits, ["reference", "currency"]).filter(*_within(settings)),
        "bank_reference",
    )
    open_p = payouts.join(
        by_reference.select(pl.col("processor_id").alias("record_id")), on="record_id", how="anti"
    )
    open_b = deposits.join(
        by_reference.select(pl.col("bank_id").alias("record_id")), on="record_id", how="anti"
    )
    no_id = open_b.filter(pl.col("reference").is_null()).drop("reference")
    by_amount = _take(_pairs(open_p, no_id, ["currency"]).filter(*_within(settings)), "bank_amount")
    matches = pl.concat([_empty_matches(), by_reference, by_amount])
    open_p = open_p.join(
        by_amount.select(pl.col("processor_id").alias("record_id")), on="record_id", how="anti"
    )
    open_b = open_b.join(
        by_amount.select(pl.col("bank_id").alias("record_id")), on="record_id", how="anti"
    )
    breaks = _classify(open_p, open_b, matches, settings)
    return BankResult(payouts, deposits, other, matches, breaks)


def _classify(
    open_payouts: pl.DataFrame,
    open_deposits: pl.DataFrame,
    matches: pl.DataFrame,
    settings: Settings,
) -> pl.DataFrame:
    payouts = list(open_payouts.sort("date", "record_id").iter_rows(named=True))
    claimed: set[str] = set()
    matched_line = dict(zip(matches["reference"], matches["bank_id"], strict=True))
    rows: list[dict] = []

    def add(side: str, item: dict, cause: str, counterpart: str | None, text: str) -> None:
        rows.append(
            {
                "side": side,
                "record_id": item["record_id"],
                "kind": DEPOSIT,
                "reference": item["reference"],
                "date": item["date"],
                "amount_cents": item["amount_cents"],
                "currency": item["currency"],
                "cause": cause,
                "counterpart_id": counterpart,
                "explanation": text,
            }
        )

    for d in open_deposits.sort("date", "record_id").iter_rows(named=True):
        open_ones = [p for p in payouts if p["record_id"] not in claimed]
        if d["reference"] is not None:
            same = [p for p in open_ones if p["reference"] == d["reference"]]
        else:
            same = [
                p
                for p in open_ones
                if abs(p["amount_cents"] - d["amount_cents"]) <= settings.amount_tolerance_cents
            ]
        if same:
            p = min(same, key=lambda c: abs((d["date"] - c["date"]).days))
            claimed.add(p["record_id"])
            days = (d["date"] - p["date"]).days
            diff = d["amount_cents"] - p["amount_cents"]
            if abs(diff) <= settings.amount_tolerance_cents:
                cause = "timing"
                text = (
                    f"Payout {p['reference']} reached the bank {_days(abs(days))} "
                    f"{'after' if days > 0 else 'before'} it was sent, outside the "
                    f"{settings.date_window_days}-day window."
                )
            else:
                cause = "deposit_mismatch"
                text = (
                    f"The bank received {_money(d['amount_cents'], d['currency'])} for payout "
                    f"{p['reference']} of {_money(p['amount_cents'], p['currency'])}: "
                    f"{diff / 100:+,.2f}. Possibly a bank fee or a partial return."
                )
            add("bank", d, cause, p["record_id"], text)
            add("processor", p, cause, d["record_id"], text)
        elif d["reference"] in matched_line:
            text = (
                f"Names payout {d['reference']}, which is already matched to "
                f"{matched_line[d['reference']]}: a second deposit for one payout."
            )
            add("bank", d, "unexpected_deposit", matched_line[d["reference"]], text)
        else:
            text = (
                f"No payout at the processor explains this deposit of "
                f"{_money(d['amount_cents'], d['currency'])}."
            )
            add("bank", d, "unexpected_deposit", None, text)

    for p in payouts:
        if p["record_id"] in claimed:
            continue
        text = (
            f"Payout {p['reference']} of {_money(p['amount_cents'], p['currency'])}, sent "
            f"{p['date']}, has no bank deposit."
        )
        add("processor", p, "deposit_missing", None, text)

    schema = {c: pl.String for c in BREAK_COLUMNS} | {"date": pl.Date, "amount_cents": pl.Int64}
    return pl.DataFrame(rows, schema=schema, orient="row") if rows else pl.DataFrame(schema=schema)
