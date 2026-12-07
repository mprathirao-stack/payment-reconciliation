from datetime import date, timedelta

import polars as pl
import pytest

from payment_reconciliation.matching import (
    MatchResult,
    Settings,
    ledger_items,
    match,
    processor_items,
)
from payment_reconciliation.synthetic import LEDGER_CAUSES, generate

DAY = date(2026, 11, 10)


def proc(*rows: tuple) -> pl.DataFrame:
    """Processor rows: (txn_id, type, day offset, amount[, currency])."""
    return processor_items(
        pl.DataFrame(
            [
                {
                    "txn_id": r[0],
                    "type": r[1],
                    "created_on": DAY + timedelta(days=r[2]),
                    "amount": r[3],
                    "currency": r[4] if len(r) > 4 else "USD",
                    "reference": "ORD-1",
                }
                for r in rows
            ]
        )
    )


def gl(*rows: tuple) -> pl.DataFrame:
    """Ledger rows: (entry_id, kind, day offset, amount[, currency])."""
    return ledger_items(
        pl.DataFrame(
            [
                {
                    "entry_id": r[0],
                    "posted_on": DAY + timedelta(days=r[2]),
                    "kind": r[1],
                    "amount": r[3],
                    "currency": r[4] if len(r) > 4 else "USD",
                    "reference": "ORD-1",
                }
                for r in rows
            ]
        )
    )


def pairs(result: MatchResult) -> list[tuple[str, str, str]]:
    return list(result.matches.select("rule", "processor_id", "ledger_id").iter_rows())


def test_same_day_same_amount_is_exact() -> None:
    result = match(proc(("t1", "charge", 0, 25.00)), gl(("J1", "sale", 0, 25.00)))
    assert pairs(result) == [("exact", "t1", "J1")]
    assert result.matches["reason"][0] == "Same reference, amount and day."
    assert result.unmatched_processor.height == result.unmatched_ledger.height == 0


@pytest.mark.parametrize("days", [1, 3, -3])
def test_dates_within_window_match_tolerantly(days: int) -> None:
    result = match(proc(("t1", "charge", 0, 25.00)), gl(("J1", "sale", days, 25.00)))
    assert pairs(result) == [("tolerant", "t1", "J1")]


@pytest.mark.parametrize("days", [4, -4])
def test_dates_just_outside_window_do_not_match(days: int) -> None:
    result = match(proc(("t1", "charge", 0, 25.00)), gl(("J1", "sale", days, 25.00)))
    assert pairs(result) == []
    assert result.unmatched_processor["record_id"].to_list() == ["t1"]
    assert result.unmatched_ledger["record_id"].to_list() == ["J1"]


def test_one_cent_difference_matches_two_cents_does_not() -> None:
    one = match(proc(("t1", "charge", 0, 25.00)), gl(("J1", "sale", 0, 25.01)))
    two = match(proc(("t1", "charge", 0, 25.00)), gl(("J1", "sale", 0, 25.02)))
    assert pairs(one) == [("tolerant", "t1", "J1")]
    assert (
        one.matches["reason"][0] == "Same reference; amounts differ by USD +0.01, within tolerance."
    )
    assert pairs(two) == []


def test_settings_change_what_counts_as_a_match() -> None:
    p, g = proc(("t1", "charge", 0, 25.00)), gl(("J1", "sale", 5, 25.50))
    assert pairs(match(p, g)) == []
    loose = Settings(date_window_days=5, amount_tolerance_cents=50)
    assert pairs(match(p, g, loose)) == [("tolerant", "t1", "J1")]


def test_zero_window_and_tolerance_allow_only_exact_matches() -> None:
    strict = Settings(date_window_days=0, amount_tolerance_cents=0)
    p = proc(("t1", "charge", 0, 25.00), ("t2", "refund", 0, -5.00))
    g = gl(("J1", "sale", 0, 25.00), ("J2", "refund", 1, -5.00))
    assert pairs(match(p, g, strict)) == [("exact", "t1", "J1")]


def test_reason_describes_date_and_amount_differences() -> None:
    result = match(proc(("t1", "charge", 0, 25.00)), gl(("J1", "sale", -1, 24.99)))
    assert result.matches["reason"][0] == (
        "Same reference; ledger booked 1 day earlier; "
        "amounts differ by USD -0.01, within tolerance."
    )


def test_kind_must_agree() -> None:
    # A refund shares its order reference with the sale but is a different transaction.
    result = match(proc(("t1", "refund", 0, -25.00)), gl(("J1", "sale", 0, -25.00)))
    assert pairs(result) == []


def test_currency_must_agree() -> None:
    result = match(proc(("t1", "charge", 0, 25.00)), gl(("J1", "sale", 0, 25.00, "EUR")))
    assert pairs(result) == []


def test_duplicate_ledger_entry_is_left_over_and_earliest_booking_wins() -> None:
    result = match(
        proc(("t1", "charge", 0, 25.00)),
        gl(("J9", "sale", 0, 25.00), ("J2", "sale", 0, 25.00)),
    )
    assert pairs(result) == [("exact", "t1", "J2")]
    assert result.unmatched_ledger["record_id"].to_list() == ["J9"]


def test_exact_pair_beats_a_closer_tolerant_one() -> None:
    # Two charges on one order; each ledger entry goes to the charge it fits best.
    result = match(
        proc(("t1", "charge", 0, 25.00), ("t2", "charge", 2, 25.00)),
        gl(("J1", "sale", 2, 25.00), ("J2", "sale", 0, 25.00)),
    )
    assert sorted(pairs(result)) == [("exact", "t1", "J2"), ("exact", "t2", "J1")]


def test_nothing_is_matched_twice() -> None:
    result = match(
        proc(("t1", "charge", 0, 25.00), ("t2", "charge", 1, 25.00)),
        gl(("J1", "sale", 0, 25.00)),
    )
    assert pairs(result) == [("exact", "t1", "J1")]
    assert result.unmatched_processor["record_id"].to_list() == ["t2"]


def test_negative_settings_are_rejected() -> None:
    with pytest.raises(ValueError):
        Settings(date_window_days=-1)
    with pytest.raises(ValueError):
        Settings(amount_tolerance_cents=-1)


def test_dates_given_as_text_are_parsed() -> None:
    raw = pl.DataFrame(
        {
            "txn_id": ["t1"],
            "type": ["charge"],
            "created_on": ["2026-11-10"],
            "amount": [25.0],
            "currency": ["USD"],
            "reference": ["ORD-1"],
        }
    )
    assert processor_items(raw)["date"].to_list() == [DAY]


def test_generated_month_matches_everything_except_planted_breaks() -> None:
    data = generate(seed=7)
    result = match(processor_items(data.processor), ledger_items(data.ledger))
    truth = data.truth.filter(pl.col("cause").is_in(list(LEDGER_CAUSES)))  # the ledger leg

    planted_ledger = set(truth.filter(pl.col("side") == "ledger")["record_id"])
    planted_processor = set(truth.filter(pl.col("side") == "processor")["record_id"])

    # Every planted ledger break is left over, and no clean ledger entry (fees included) is.
    assert set(result.unmatched_ledger["record_id"]) == planted_ledger

    # Charges whose ledger entry was broken stay open too; every other record matched.
    broken_refs = set(
        truth.filter(pl.col("cause").is_in(["timing", "fx", "amount_mismatch"]))["reference"]
    )
    broken_charges = set(
        data.processor.filter(
            pl.col("reference").is_in(list(broken_refs)), pl.col("type") == "charge"
        )["txn_id"]
    )
    assert set(result.unmatched_processor["record_id"]) == planted_processor | broken_charges

    # Both rules do real work on realistic data.
    rules = dict(result.matches.group_by("rule").len().iter_rows())
    assert rules["exact"] > 100
    assert rules["tolerant"] > 30
    assert rules["rollup"] == data.processor.filter(pl.col("type") == "payout").height - 3


def test_timestamps_are_matched_on_their_calendar_date() -> None:
    from datetime import datetime

    p = pl.DataFrame(
        {
            "txn_id": ["t1"],
            "type": ["charge"],
            "created_on": [datetime(2026, 11, 10, 23, 59)],
            "amount": [25.0],
            "currency": ["USD"],
            "reference": ["ORD-1"],
        }
    )
    g = pl.DataFrame(
        {
            "entry_id": ["J1"],
            "posted_on": ["2026-11-10"],
            "kind": ["sale"],
            "amount": [25.0],
            "currency": ["USD"],
            "reference": ["ORD-1"],
        }
    )
    assert match(processor_items(p), ledger_items(g)).matches["rule"].to_list() == ["exact"]
