from datetime import date

import polars as pl
import pytest

from payment_reconciliation.bank import bank_items, match_bank, payout_items
from payment_reconciliation.matching import Settings, processor_items
from payment_reconciliation.reconcile import reconcile
from payment_reconciliation.synthetic import PROCESSOR_NAME, check_against_truth, generate


def _processor(*payouts: tuple[str, str, float]) -> pl.DataFrame:
    """Payouts only: (payout id, date, amount as the processor shows it, negative)."""
    return pl.DataFrame(
        {
            "txn_id": [f"txn_{p}" for p, _, _ in payouts],
            "type": ["payout"] * len(payouts),
            "created_on": [date.fromisoformat(d) for _, d, _ in payouts],
            "amount": [a for _, _, a in payouts],
            "currency": ["USD"] * len(payouts),
            "reference": [p for p, _, _ in payouts],
        }
    )


def _bank(*lines: tuple[str, str, float, str]) -> pl.DataFrame:
    """(line id, date, amount, description)."""
    return pl.DataFrame(
        {
            "line_id": [i for i, _, _, _ in lines],
            "posted_on": [date.fromisoformat(d) for _, d, _, _ in lines],
            "amount": [a for _, _, a, _ in lines],
            "currency": ["USD"] * len(lines),
            "description": [t for _, _, _, t in lines],
        }
    )


def _run(processor: pl.DataFrame, bank: pl.DataFrame, settings: Settings | None = None):
    return match_bank(processor_items(processor), bank, settings or Settings())


def _causes(result) -> dict[tuple[str, str], str]:
    return {(r["side"], r["record_id"]): r["cause"] for r in result.breaks.iter_rows(named=True)}


def test_payouts_become_positive_deposits_expected_at_the_bank() -> None:
    items = payout_items(processor_items(_processor(("po_1", "2026-11-03", -100.25))))
    assert items.select("record_id", "kind", "amount_cents", "reference").row(0) == (
        "txn_po_1",
        "deposit",
        10_025,
        "po_1",
    )


def test_only_lines_naming_the_processor_are_in_scope() -> None:
    bank = _bank(
        ("B1", "2026-11-04", 100.25, "CARDCO PAYOUT po_1"),
        ("B2", "2026-11-04", -500.00, "PAYROLL ACH"),
        ("B3", "2026-11-05", 75.00, "cardco payout"),
    )
    in_scope, other = bank_items(bank, {"po_1"}, "CARDCO")
    assert in_scope["record_id"].to_list() == ["B1", "B3"]
    assert in_scope["reference"].to_list() == ["po_1", None]  # B3 has lost the payout id
    assert other["line_id"].to_list() == ["B2"]


def test_a_deposit_naming_its_payout_matches_by_reference() -> None:
    result = _run(
        _processor(("po_1", "2026-11-03", -100.25)),
        _bank(("B1", "2026-11-04", 100.25, "CARDCO PAYOUT po_1")),
    )
    assert result.breaks.height == 0
    match = result.matches.row(0, named=True)
    assert (match["rule"], match["processor_id"], match["bank_id"]) == (
        "bank_reference",
        "txn_po_1",
        "B1",
    )
    assert "po_1" in match["reason"] and "1 day later" in match["reason"]


def test_a_deposit_without_the_id_matches_on_amount_and_date() -> None:
    result = _run(
        _processor(("po_1", "2026-11-03", -100.25), ("po_2", "2026-11-04", -80.00)),
        _bank(
            ("B1", "2026-11-04", 100.25, "CARDCO PAYOUT"),
            ("B2", "2026-11-05", 80.00, "CARDCO PAYOUT po_2"),
        ),
    )
    assert result.breaks.height == 0
    rules = dict(zip(result.matches["bank_id"], result.matches["rule"], strict=True))
    assert rules == {"B1": "bank_amount", "B2": "bank_reference"}


def test_a_payout_that_never_arrived_is_a_missing_deposit() -> None:
    result = _run(_processor(("po_1", "2026-11-03", -100.25)), _bank())
    assert _causes(result) == {("processor", "txn_po_1"): "deposit_missing"}
    assert "no bank deposit" in result.breaks["explanation"][0]


def test_a_short_deposit_is_a_mismatch_on_both_sides() -> None:
    result = _run(
        _processor(("po_1", "2026-11-03", -100.25)),
        _bank(("B1", "2026-11-04", 85.25, "CARDCO PAYOUT po_1")),
    )
    assert _causes(result) == {
        ("processor", "txn_po_1"): "deposit_mismatch",
        ("bank", "B1"): "deposit_mismatch",
    }
    assert "-15.00" in result.breaks["explanation"][0]


def test_a_late_deposit_is_timing() -> None:
    result = _run(
        _processor(("po_1", "2026-11-03", -100.25)),
        _bank(("B1", "2026-11-12", 100.25, "CARDCO PAYOUT po_1")),
    )
    assert set(_causes(result).values()) == {"timing"}
    assert "9 days after" in result.breaks["explanation"][0]


def test_a_deposit_no_payout_explains_is_unexpected() -> None:
    result = _run(
        _processor(("po_1", "2026-11-03", -100.25)),
        _bank(
            ("B1", "2026-11-04", 100.25, "CARDCO PAYOUT po_1"),
            ("B2", "2026-11-06", 933.49, "CARDCO RESERVE RELEASE RSV-0001"),
        ),
    )
    assert _causes(result) == {("bank", "B2"): "unexpected_deposit"}


def test_a_second_deposit_for_one_payout_is_unexpected_and_says_why() -> None:
    result = _run(
        _processor(("po_1", "2026-11-03", -100.25)),
        _bank(
            ("B1", "2026-11-04", 100.25, "CARDCO PAYOUT po_1"),
            ("B2", "2026-11-04", 100.25, "CARDCO PAYOUT po_1"),
        ),
    )
    assert _causes(result) == {("bank", "B2"): "unexpected_deposit"}
    assert "already matched to B1" in result.breaks["explanation"][0]


@pytest.fixture(scope="module")
def sample():
    data = generate(seed=7)
    return data, match_bank(processor_items(data.processor), data.bank, Settings())


def test_on_the_sample_every_planted_bank_break_is_found_and_nothing_else(sample) -> None:
    data, result = sample
    planted = {
        (t["side"], t["record_id"]): t["cause"]
        for t in data.truth.iter_rows(named=True)
        if "deposit" in t["cause"]
    }
    found = _causes(result)
    for key, cause in planted.items():
        assert found.get(key) == cause, key
    # A short deposit flags both its bank line and its payout; nothing else is flagged.
    extra = {k: c for k, c in found.items() if k not in planted}
    assert set(extra.values()) <= {"deposit_mismatch"}
    assert len(extra) == 3


def test_on_the_sample_other_account_activity_is_left_out(sample) -> None:
    _, result = sample
    assert result.out_of_scope.height == 5
    assert not result.out_of_scope["description"].str.contains(PROCESSOR_NAME).any()


@pytest.mark.parametrize("seed", [1, 7, 42, 2026])
def test_every_planted_break_on_both_legs_is_found_with_no_false_alarms(seed: int) -> None:
    data = generate(seed=seed)
    rec = reconcile(data.processor, data.ledger, bank_statement=data.bank)
    check = check_against_truth(rec.breaks, data.truth)
    assert (check.planted, check.found, check.auto_matched, check.mislabelled) == (30, 30, [], [])
    assert check.extra_issues == 0
