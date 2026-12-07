from datetime import date, timedelta

import polars as pl
import pytest

from payment_reconciliation.matching import Settings
from payment_reconciliation.reconcile import reconcile
from payment_reconciliation.synthetic import LEDGER_CAUSES, generate

DAY = date(2026, 11, 10)


def processor(*rows: dict) -> pl.DataFrame:
    defaults = {"type": "charge", "currency": "USD", "reference": "ORD-1", "fee": 0.0}
    return pl.DataFrame(
        [{**defaults, **r, "created_on": DAY + timedelta(days=r.get("day", 0))} for r in rows]
    ).drop("day", strict=False)


def ledger(*rows: dict) -> pl.DataFrame:
    defaults = {"kind": "sale", "currency": "USD", "reference": "ORD-1"}
    return pl.DataFrame(
        [{**defaults, **r, "posted_on": DAY + timedelta(days=r.get("day", 0))} for r in rows]
    ).drop("day", strict=False)


def ledger_leg(truth: pl.DataFrame) -> pl.DataFrame:
    """The planted breaks a processor ↔ ledger run can see (no bank statement given)."""
    return truth.filter(pl.col("cause").is_in(list(LEDGER_CAUSES)))


def causes(p: pl.DataFrame, g: pl.DataFrame) -> list[tuple[str, str, str]]:
    breaks = reconcile(p, g).breaks.sort("side", "record_id")
    return list(breaks.select("side", "record_id", "cause").iter_rows())


@pytest.mark.parametrize("seed", [1, 7, 42, 2026])
def test_every_planted_break_is_found_with_its_cause(seed: int) -> None:
    data = generate(seed=seed)
    breaks = reconcile(data.processor, data.ledger).breaks
    truth = ledger_leg(data.truth)

    found = {(r["side"], r["record_id"]): r["cause"] for r in breaks.iter_rows(named=True)}
    for t in truth.iter_rows(named=True):
        assert found.get((t["side"], t["record_id"])) == t["cause"], t

    # Nothing else is flagged, except the other side of a planted break.
    planted = set(truth["record_id"])
    for b in breaks.iter_rows(named=True):
        assert b["record_id"] in planted or b["counterpart_id"] in planted, b

    assert set(breaks["cause"]) == set(LEDGER_CAUSES)


def test_timing_break_pairs_both_sides() -> None:
    result = reconcile(
        processor({"txn_id": "t1", "amount": 25.0}),
        ledger({"entry_id": "J1", "amount": 25.0, "day": 8}),
    )
    b = result.breaks.sort("side")
    assert list(b.select("side", "cause", "counterpart_id").iter_rows()) == [
        ("ledger", "timing", "t1"),
        ("processor", "timing", "J1"),
    ]
    assert b["explanation"][0] == (
        "Same amount, but the ledger booked it 8 days after the processor, "
        "outside the 3-day window."
    )


def test_fx_break_names_both_currencies() -> None:
    result = reconcile(
        processor({"txn_id": "t1", "amount": 108.0}),
        ledger({"entry_id": "J1", "amount": 100.0, "currency": "EUR"}),
    )
    assert set(result.breaks["cause"]) == {"fx"}
    assert result.breaks["explanation"][0] == (
        "Ledger booked EUR 100.00; the processor settled USD 108.00."
    )


def test_amount_mismatch_shows_the_difference() -> None:
    result = reconcile(
        processor({"txn_id": "t1", "amount": 25.0}), ledger({"entry_id": "J1", "amount": 27.5})
    )
    assert set(result.breaks["cause"]) == {"amount_mismatch"}
    assert (
        result.breaks["explanation"][0] == "Ledger has USD 27.50, the processor USD 25.00: +2.50."
    )


def test_duplicate_points_at_the_matched_original() -> None:
    p = processor({"txn_id": "t1", "amount": 25.0})
    g = ledger({"entry_id": "J1", "amount": 25.0}, {"entry_id": "J2", "amount": 25.0})
    breaks = reconcile(p, g).breaks
    assert list(breaks.select("record_id", "cause", "counterpart_id").iter_rows()) == [
        ("J2", "duplicate", "J1")
    ]


def test_missing_on_either_side() -> None:
    p = processor({"txn_id": "t1", "amount": 25.0, "reference": "ORD-1"})
    g = ledger({"entry_id": "J1", "amount": 40.0, "reference": "ORD-2"})
    assert causes(p, g) == [
        ("ledger", "J1", "missing_at_processor"),
        ("processor", "t1", "missing_in_ledger"),
    ]


def test_payout_fees_roll_up_to_one_ledger_entry_and_unbooked_fees_are_flagged() -> None:
    p = processor(
        {"txn_id": "t1", "amount": 25.0, "fee": 1.03, "payout_id": "po_1"},
        {"txn_id": "t2", "amount": 10.0, "fee": 0.59, "payout_id": "po_1"},
        {
            "txn_id": "p1",
            "type": "payout",
            "amount": -33.38,
            "reference": "po_1",
            "payout_id": "po_1",
            "day": 2,
        },
        {"txn_id": "t3", "amount": 50.0, "fee": 1.75, "payout_id": "po_2", "reference": "ORD-3"},
        {
            "txn_id": "p2",
            "type": "payout",
            "amount": -48.25,
            "reference": "po_2",
            "payout_id": "po_2",
            "day": 2,
        },
    )
    g = ledger(
        {"entry_id": "J1", "amount": 25.0},
        {"entry_id": "J2", "amount": 10.0},
        {"entry_id": "J3", "kind": "cash", "amount": -33.38, "reference": "po_1", "day": 3},
        {"entry_id": "J4", "kind": "fee", "amount": -1.62, "reference": "po_1", "day": 2},
        {"entry_id": "J5", "amount": 50.0, "reference": "ORD-3"},
        {"entry_id": "J6", "kind": "cash", "amount": -48.25, "reference": "po_2", "day": 3},
    )
    result = reconcile(p, g)
    rollup = result.matches.filter(pl.col("rule") == "rollup")
    assert list(rollup.select("processor_id", "ledger_id").iter_rows()) == [("p1", "J4")]
    assert rollup["reason"][0] == (
        "Fees on 2 transactions in payout po_1 add up to the ledger fee entry."
    )
    # The payout's cash and its fee total share an id; both must still be matched or flagged.
    assert result.matches.filter(pl.col("processor_id") == "p2")["kind"].to_list() == ["cash"]
    assert list(result.breaks.select("record_id", "kind", "cause").iter_rows()) == [
        ("p2", "fee", "unbooked_fee")
    ]
    assert result.breaks["explanation"][0] == (
        "Fees of USD 1.75 on 1 transaction in payout po_2 have no ledger fee entry."
    )


def test_clean_data_has_no_breaks() -> None:
    p = processor({"txn_id": "t1", "amount": 25.0})
    g = ledger({"entry_id": "J1", "amount": 25.0, "day": 1})
    result = reconcile(p, g)
    assert result.breaks.height == 0
    assert result.breaks.columns == [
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
    ]


def test_copy_of_a_late_booking_is_a_duplicate_not_missing() -> None:
    # Both ledger entries are outside the window, so neither matches. The first pairs with the
    # charge as a timing break; the second is a copy of it, not a sale the processor never saw.
    result = reconcile(
        processor({"txn_id": "t1", "amount": 25.0}),
        ledger(
            {"entry_id": "J1", "amount": 25.0, "day": 8},
            {"entry_id": "J2", "amount": 25.0, "day": 8},
        ),
    )
    b = result.breaks.sort("side", "record_id")
    assert list(b.select("record_id", "cause", "counterpart_id").iter_rows()) == [
        ("J1", "timing", "t1"),
        ("J2", "duplicate", "J1"),
        ("t1", "timing", "J1"),
    ]
    assert b["explanation"][1] == (
        "Same reference and amount as J1, which is also unmatched; clear that one first."
    )


def test_every_planted_break_is_found_with_a_zero_day_window() -> None:
    data = generate(seed=7)
    breaks = reconcile(data.processor, data.ledger, Settings(date_window_days=0)).breaks
    found = {(r["side"], r["record_id"]): r["cause"] for r in breaks.iter_rows(named=True)}
    for t in ledger_leg(data.truth).iter_rows(named=True):
        assert found.get((t["side"], t["record_id"])) == t["cause"], t


def test_extra_entry_for_a_matched_reference_says_where_the_partner_went() -> None:
    result = reconcile(
        processor({"txn_id": "t1", "amount": 25.0}),
        ledger({"entry_id": "J1", "amount": 25.0}, {"entry_id": "J2", "amount": 40.0}),
    )
    b = result.breaks.row(0, named=True)
    assert (b["record_id"], b["cause"]) == ("J2", "missing_at_processor")
    assert b["explanation"] == (
        "The processor's sale for ORD-1 is already matched to J1, so nothing is left to match "
        "this entry."
    )


def test_amount_mismatch_names_the_currency() -> None:
    result = reconcile(
        processor({"txn_id": "t1", "amount": 25.0, "currency": "EUR"}),
        ledger({"entry_id": "J1", "amount": 27.0, "currency": "EUR"}),
    )
    assert (
        result.breaks["explanation"][0] == "Ledger has EUR 27.00, the processor EUR 25.00: +2.00."
    )


def test_work_list_has_one_row_per_open_issue_largest_first() -> None:
    from payment_reconciliation.audit import audit_trail
    from payment_reconciliation.breaks import work_list
    from payment_reconciliation.scorecard import scorecard

    data = generate(seed=7)
    rec = reconcile(data.processor, data.ledger)
    issues = work_list(rec.breaks)
    headline = scorecard(audit_trail(rec)).headline.row(0, named=True)

    assert issues.height == headline["open_issues"] == 21
    assert round(issues["amount"].abs().sum() * 100) == headline["open_issue_cents"]
    assert issues["issue"].to_list() == list(range(1, 22))
    assert issues["amount"].abs().to_list() == sorted(issues["amount"].abs(), reverse=True)
    assert set(issues["status"]) == {"open"}
    # A two-sided break is one row, from the processor side, pointing at the ledger entry.
    timing = issues.filter(pl.col("cause") == "Timing")
    assert timing.height == 3
    assert all(r.startswith("txn_") for r in timing["record_id"])
    assert all(c.startswith("JE-") for c in timing["counterpart_id"])
