from pathlib import Path

import polars as pl
import pytest

from payment_reconciliation.matching import Settings
from payment_reconciliation.reconcile import reconcile
from payment_reconciliation.synthetic import (
    BANK_COLUMNS,
    BREAK_CAUSES,
    LEDGER_COLUMNS,
    PROCESSOR_COLUMNS,
    PROCESSOR_NAME,
    SyntheticData,
    check_against_truth,
    generate,
    write,
)


@pytest.fixture(scope="module")
def data() -> SyntheticData:
    return generate(seed=7)


def test_same_seed_gives_identical_data(data: SyntheticData) -> None:
    again = generate(seed=7)
    assert data.processor.equals(again.processor)
    assert data.ledger.equals(again.ledger)
    assert data.bank.equals(again.bank)
    assert data.truth.equals(again.truth)


def test_different_seed_gives_different_data(data: SyntheticData) -> None:
    assert not data.processor.equals(generate(seed=8).processor)


def test_every_break_cause_is_planted_three_times(data: SyntheticData) -> None:
    counts = dict(data.truth.group_by("cause").len().iter_rows())
    assert counts == dict.fromkeys(BREAK_CAUSES, 3)


def test_each_planted_break_touches_a_different_record(data: SyntheticData) -> None:
    assert data.truth["record_id"].n_unique() == data.truth.height
    # Charge-level breaks also use different orders, so they never mask each other.
    assert data.truth["reference"].n_unique() == data.truth.height


def test_columns_are_stable(data: SyntheticData) -> None:
    assert tuple(data.processor.columns) == PROCESSOR_COLUMNS
    assert tuple(data.ledger.columns) == LEDGER_COLUMNS
    assert tuple(data.bank.columns) == BANK_COLUMNS


def test_ids_are_unique(data: SyntheticData) -> None:
    assert data.processor["txn_id"].is_unique().all()
    assert data.ledger["entry_id"].is_unique().all()
    assert data.bank["line_id"].is_unique().all()


def test_fee_is_card_rate_and_net_is_amount_less_fee(data: SyntheticData) -> None:
    charges = data.processor.filter(pl.col("type") == "charge")
    expected_fee = ((charges["amount"] * 100 * 0.029).round(0) + 30) / 100
    assert ((charges["fee"] - expected_fee).abs() < 0.005).all()
    assert ((charges["amount"] - charges["fee"] - charges["net"]).abs() < 0.005).all()


def test_each_payout_pays_out_the_net_of_its_transactions(data: SyntheticData) -> None:
    activity = data.processor.filter(pl.col("type") != "payout")
    expected = activity.group_by("payout_id").agg(expected=-pl.col("net").sum())
    payouts = data.processor.filter(pl.col("type") == "payout").join(expected, on="payout_id")
    assert payouts.height == data.processor.filter(pl.col("type") == "payout").height
    assert ((payouts["amount"] - payouts["expected"]).abs() < 0.005).all()


def test_planted_records_exist_on_the_side_named(data: SyntheticData) -> None:
    ids = {
        "processor": set(data.processor["txn_id"]),
        "ledger": set(data.ledger["entry_id"]),
        "bank": set(data.bank["line_id"]),
    }
    for row in data.truth.iter_rows(named=True):
        assert row["record_id"] in ids[row["side"]], row


def test_missing_records_really_are_missing(data: SyntheticData) -> None:
    ledger_sales = data.ledger.filter(pl.col("kind") == "sale")["reference"].to_list()
    ledger_fees = data.ledger.filter(pl.col("kind") == "fee")["reference"].to_list()
    processor_refs = set(data.processor["reference"])
    for row in data.truth.iter_rows(named=True):
        if row["cause"] == "missing_in_ledger":
            assert row["reference"] not in ledger_sales
        if row["cause"] == "unbooked_fee":
            assert row["reference"] not in ledger_fees
        if row["cause"] == "missing_at_processor":
            assert row["reference"] not in processor_refs


def test_duplicates_appear_twice_in_the_ledger(data: SyntheticData) -> None:
    sales = data.ledger.filter(pl.col("kind") == "sale")
    for ref in data.truth.filter(pl.col("cause") == "duplicate")["reference"]:
        assert sales.filter(pl.col("reference") == ref).height == 2


def test_clean_sales_match_their_charge_exactly(data: SyntheticData) -> None:
    planted = set(data.truth["reference"])
    charges = data.processor.filter(pl.col("type") == "charge", ~pl.col("reference").is_in(planted))
    sales = data.ledger.filter(pl.col("kind") == "sale", ~pl.col("reference").is_in(planted))
    joined = charges.join(sales, on="reference", suffix="_gl")
    assert joined.height == charges.height == sales.height
    assert ((joined["amount"] - joined["amount_gl"]).abs() < 0.005).all()
    assert ((joined["posted_on"] - joined["created_on"]).dt.total_days() <= 1).all()


def _payout_deposits(data: SyntheticData) -> pl.DataFrame:
    """Bank lines that carry a payout id, joined to their payout."""
    payouts = data.processor.filter(pl.col("type") == "payout")
    return data.bank.with_columns(payout_id=pl.col("description").str.extract(r"(po_\d+)")).join(
        payouts, on="payout_id", suffix="_p"
    )


def test_clean_deposits_equal_their_payout_a_day_later(data: SyntheticData) -> None:
    planted = set(data.truth["reference"])
    clean = _payout_deposits(data).filter(~pl.col("payout_id").is_in(planted))
    assert clean.height > 0
    assert ((clean["amount"] + clean["amount_p"]).abs() < 0.005).all()
    assert ((clean["posted_on"] - clean["created_on"]).dt.total_days() == 1).all()


def test_some_deposits_have_lost_the_payout_id(data: SyntheticData) -> None:
    payout_lines = data.bank.filter(
        pl.col("description").str.starts_with(f"{PROCESSOR_NAME} PAYOUT")
    )
    without_id = payout_lines.filter(~pl.col("description").str.contains("po_"))
    assert 0 < without_id.height < payout_lines.height / 2


def test_planted_bank_breaks_are_what_they_say(data: SyntheticData) -> None:
    deposits = _payout_deposits(data)
    for row in data.truth.iter_rows(named=True):
        if row["cause"] == "deposit_missing":
            payout = data.processor.filter(pl.col("txn_id") == row["record_id"])
            assert payout["type"][0] == "payout"
            # No line has its id, and no id-less line has its amount: it really never arrived.
            assert deposits.filter(pl.col("payout_id") == row["reference"]).height == 0
            assert not ((data.bank["amount"] + payout["amount"][0]).abs() < 0.005).any()
        if row["cause"] == "deposit_mismatch":
            line = deposits.filter(pl.col("line_id") == row["record_id"])
            short_by = round((-line["amount_p"][0] - line["amount"][0]) * 100)
            assert short_by in (1_500, 2_500)
        if row["cause"] == "unexpected_deposit":
            line = data.bank.filter(pl.col("line_id") == row["record_id"])
            assert "RESERVE RELEASE" in line["description"][0]


def test_other_account_activity_does_not_name_the_processor(data: SyntheticData) -> None:
    other = data.bank.filter(~pl.col("description").str.contains(PROCESSOR_NAME))
    assert other.height == 5
    assert set(other["line_id"]).isdisjoint(data.truth["record_id"])


def test_write_round_trips(tmp_path: Path, data: SyntheticData) -> None:
    paths = write(data, tmp_path)
    assert [p.name for p in paths] == ["processor.csv", "ledger.csv", "bank.csv", "truth.csv"]
    back = pl.read_csv(tmp_path / "processor.csv", try_parse_dates=True)
    assert back.height == data.processor.height
    assert ((back["amount"] - data.processor["amount"]).abs() < 0.005).all()


def test_without_a_bank_only_the_bank_breaks_go_unfound() -> None:
    data = generate(seed=7)
    check = check_against_truth(reconcile(data.processor, data.ledger).breaks, data.truth)
    assert (check.found, check.extra_issues) == (21, 0)
    assert check.auto_matched == ["deposit_mismatch", "deposit_missing", "unexpected_deposit"]


@pytest.mark.parametrize(
    ("window", "tolerance", "found", "auto_matched", "extra"),
    [
        (3, 1, 30, [], 0),  # defaults: every planted break, nothing else
        # too strict: everything booked a day late, and every deposit (they arrive a day after
        # the payout), becomes an issue
        (0, 1, 30, [], 132),
        (10, 1, 27, ["timing"], 0),  # too loose: the late bookings get matched
        (3, 500, 29, ["amount_mismatch"], 0),  # a mismatch under $5 is now "close enough"
    ],
)
def test_truth_check_shows_the_cost_of_each_setting(
    window: int, tolerance: int, found: int, auto_matched: list[str], extra: int
) -> None:
    data = generate(seed=7)
    rec = reconcile(data.processor, data.ledger, Settings(window, tolerance), data.bank)
    check = check_against_truth(rec.breaks, data.truth)
    assert (check.planted, check.found, check.auto_matched, check.mislabelled) == (
        30,
        found,
        auto_matched,
        [],
    )
    assert check.extra_issues == extra
