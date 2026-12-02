"""Give every record the matcher left over a likely cause and a plain-English explanation.

Leftover ledger entries are explained first, because most breaks show up there:

1. An open processor record with the same kind and reference is its counterpart. Then:
   - different currency                       -> ``fx``
   - amount within tolerance, date outside it -> ``timing``
   - otherwise                                -> ``amount_mismatch``
   The counterpart gets the same cause, so both sides of a break carry one label.
2. No counterpart, but an already-matched ledger entry has the same kind, reference and
   amount -> ``duplicate``.
3. Otherwise -> ``missing_at_processor``.

Processor records still unexplained after that:
   - a payout's fee total -> ``unbooked_fee``
   - anything else        -> ``missing_in_ledger``

These are the likely causes an analyst would check first, not a verdict: a person still clears
each break.
"""

from __future__ import annotations

import polars as pl

from payment_reconciliation.matching import Settings

# Causes where both sides are flagged and point at each other. Each counts as one issue.
PAIRED_CAUSES = frozenset({"timing", "fx", "amount_mismatch"})

BREAK_COLUMNS = (
    "side",
    "record_id",
    "kind",
    "reference",
    "date",
    "amount_cents",
    "cause",
    "counterpart_id",
    "explanation",
)


def _money(cents: int, currency: str = "USD") -> str:
    return f"{currency} {cents / 100:,.2f}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def classify_breaks(
    ledger: pl.DataFrame,
    matches: pl.DataFrame,
    unmatched_processor: pl.DataFrame,
    unmatched_ledger: pl.DataFrame,
    settings: Settings,
) -> pl.DataFrame:
    """One row per unmatched record, with its cause and explanation."""
    open_processor = list(unmatched_processor.sort("date", "record_id").iter_rows(named=True))
    claimed: set[tuple[str, str]] = set()  # processor (kind, id) already paired with a ledger break

    matched_gl = ledger.join(
        matches.select("kind", pl.col("ledger_id").alias("record_id")), on=["kind", "record_id"]
    )
    matched_keys: dict[tuple[str, str, int], str] = {}
    for row in matched_gl.iter_rows(named=True):
        key = (row["kind"], row["reference"], row["amount_cents"])
        matched_keys.setdefault(key, row["record_id"])

    rows: list[dict] = []

    def add(side: str, item: dict, cause: str, counterpart: str | None, explanation: str) -> None:
        rows.append(
            {
                "side": side,
                "record_id": item["record_id"],
                "kind": item["kind"],
                "reference": item["reference"],
                "date": item["date"],
                "amount_cents": item["amount_cents"],
                "cause": cause,
                "counterpart_id": counterpart,
                "explanation": explanation,
            }
        )

    for gl in unmatched_ledger.sort("date", "record_id").iter_rows(named=True):
        candidates = [
            p
            for p in open_processor
            if p["kind"] == gl["kind"]
            and p["reference"] == gl["reference"]
            and (p["kind"], p["record_id"]) not in claimed
        ]
        if candidates:
            p = min(
                candidates,
                key=lambda c: (
                    abs(c["amount_cents"] - gl["amount_cents"]),
                    abs((gl["date"] - c["date"]).days),
                ),
            )
            claimed.add((p["kind"], p["record_id"]))
            days = (gl["date"] - p["date"]).days
            diff = gl["amount_cents"] - p["amount_cents"]
            if gl["currency"] != p["currency"]:
                cause = "fx"
                text = (
                    f"Ledger booked {_money(gl['amount_cents'], gl['currency'])}; the processor "
                    f"settled {_money(p['amount_cents'], p['currency'])}."
                )
            elif abs(diff) <= settings.amount_tolerance_cents:
                cause = "timing"
                when = "after" if days > 0 else "before"
                text = (
                    f"Same amount, but the ledger booked it {_plural(abs(days), 'day')} {when} the "
                    f"processor, outside the {settings.date_window_days}-day window."
                )
            else:
                cause = "amount_mismatch"
                text = (
                    f"Ledger has {_money(gl['amount_cents'])}, the processor "
                    f"{_money(p['amount_cents'])}: {diff / 100:+,.2f}."
                )
            add("ledger", gl, cause, p["record_id"], text)
            add("processor", p, cause, gl["record_id"], text)
            continue

        original = matched_keys.get((gl["kind"], gl["reference"], gl["amount_cents"]))
        if original is not None:
            text = f"Same reference and amount as {original}, which is already matched."
            add("ledger", gl, "duplicate", original, text)
        else:
            text = f"No processor record with reference {gl['reference']}."
            add("ledger", gl, "missing_at_processor", None, text)

    for p in open_processor:
        if (p["kind"], p["record_id"]) in claimed:
            continue
        if p["kind"] == "fee":
            txns = _plural(p["parts"], "transaction")
            text = (
                f"Fees of {_money(-p['amount_cents'])} on {txns} in payout "
                f"{p['reference']} have no ledger fee entry."
            )
            add("processor", p, "unbooked_fee", None, text)
        else:
            text = f"No ledger entry for {p['kind']} {p['reference']}."
            add("processor", p, "missing_in_ledger", None, text)

    schema = {c: pl.String for c in BREAK_COLUMNS} | {"date": pl.Date, "amount_cents": pl.Int64}
    return pl.DataFrame(rows, schema=schema, orient="row") if rows else pl.DataFrame(schema=schema)
