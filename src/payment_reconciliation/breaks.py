"""Give every record the matcher left over a likely cause and a plain-English explanation.

Leftover ledger entries are explained first, because most breaks show up there:

1. An open processor record with the same kind and reference is its counterpart. Then:
   - different currency                       -> ``fx``
   - amount within tolerance, date outside it -> ``timing``
   - otherwise                                -> ``amount_mismatch``
   The counterpart gets the same cause, so both sides of a break carry one label.
2. No counterpart, but another ledger entry (already matched, or explained earlier in this
   pass) has the same kind, reference, currency and amount -> ``duplicate``.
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
PAIRED_CAUSES = frozenset({"timing", "fx", "amount_mismatch", "deposit_mismatch"})

CAUSE_LABELS = {
    "timing": "Timing",
    "fx": "FX / currency",
    "amount_mismatch": "Amount mismatch",
    "duplicate": "Duplicate",
    "missing_in_ledger": "Missing in ledger",
    "missing_at_processor": "Missing at processor",
    "unbooked_fee": "Unbooked fee",
    # The bank leg (see bank.py).
    "deposit_missing": "Deposit missing",
    "deposit_mismatch": "Deposit amount differs",
    "unexpected_deposit": "Unexpected deposit",
}

WORK_LIST_COLUMNS = (
    "issue",
    "cause",
    "amount",
    "currency",
    "reference",
    "date",
    "record_id",
    "counterpart_id",
    "explanation",
    "owner",
    "status",
    "resolution",
    "issue_key",
)

BREAK_COLUMNS = (
    "side",
    "record_id",
    "kind",
    "reference",
    "date",
    "amount_cents",
    "currency",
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

    def key(row: dict) -> tuple[str, str, str, int]:
        return (row["kind"], row["reference"], row["currency"], row["amount_cents"])

    matched_keys: dict[tuple[str, str, str, int], str] = {}
    for row in matched_gl.iter_rows(named=True):
        matched_keys.setdefault(key(row), row["record_id"])
    # Ledger breaks already explained, so a copy of one of them is still seen as a duplicate.
    seen_keys: dict[tuple[str, str, str, int], str] = {}
    # Processor records already matched, by kind and reference: says why an entry has no partner.
    matched_processor = {
        (m["kind"], m["reference"]): m["ledger_id"] for m in matches.iter_rows(named=True)
    }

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
                "currency": item["currency"],
                "cause": cause,
                "counterpart_id": counterpart,
                "explanation": explanation,
            }
        )

    for gl in unmatched_ledger.sort("date", "record_id").iter_rows(named=True):
        seen_keys.setdefault(key(gl), gl["record_id"])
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
                    f"Ledger has {_money(gl['amount_cents'], gl['currency'])}, the processor "
                    f"{_money(p['amount_cents'], p['currency'])}: {diff / 100:+,.2f}."
                )
            add("ledger", gl, cause, p["record_id"], text)
            add("processor", p, cause, gl["record_id"], text)
            continue

        original = matched_keys.get(key(gl))
        earlier = seen_keys[key(gl)]
        already = (gl["kind"], gl["reference"])
        if original is not None:
            text = f"Same reference and amount as {original}, which is already matched."
            add("ledger", gl, "duplicate", original, text)
        elif earlier != gl["record_id"]:
            text = (
                f"Same reference and amount as {earlier}, which is also unmatched; "
                "clear that one first."
            )
            add("ledger", gl, "duplicate", earlier, text)
        elif already in matched_processor:
            text = (
                f"The processor's {gl['kind']} for {gl['reference']} is already matched to "
                f"{matched_processor[already]}, so nothing is left to match this entry."
            )
            add("ledger", gl, "missing_at_processor", None, text)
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


def is_issue(breaks: pl.DataFrame) -> pl.Series:
    """Which break rows count as an issue: a two-sided break is counted on its processor row."""
    return breaks.select(
        (pl.col("side") == "processor") | ~pl.col("cause").is_in(list(PAIRED_CAUSES))
    ).to_series()


def work_list(breaks: pl.DataFrame) -> pl.DataFrame:
    """The breaks as a work list to hand out: one row per issue, largest first.

    ``owner``, ``status`` and ``resolution`` are left blank for the team to fill in, so the file
    can be used to assign and clear breaks until the app has a workflow of its own.
    ``issue_key`` (side, kind and record id) names the issue from one run to the next, so the
    next run can carry the team's notes forward (see carryover.py).
    """
    issues = breaks.filter(is_issue(breaks)).sort(
        pl.col("amount_cents").abs(), "record_id", descending=[True, False]
    )
    return issues.select(
        pl.int_range(1, pl.len() + 1).alias("issue"),
        pl.col("cause").replace(CAUSE_LABELS),
        (pl.col("amount_cents") / 100).round(2).alias("amount"),
        "currency",
        "reference",
        "date",
        "record_id",
        "counterpart_id",
        "explanation",
        pl.lit("").alias("owner"),
        pl.lit("open").alias("status"),
        pl.lit("").alias("resolution"),
        pl.concat_str("side", "kind", "record_id", separator=":").alias("issue_key"),
    )
