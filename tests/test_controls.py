from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest

from payment_reconciliation.audit import AUDIT_COLUMNS, audit_trail
from payment_reconciliation.matching import Settings
from payment_reconciliation.reconcile import Reconciliation, reconcile
from payment_reconciliation.scorecard import scorecard
from payment_reconciliation.synthetic import BREAK_CAUSES, LEDGER_CAUSES, SyntheticData, generate

RUN_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def data() -> SyntheticData:
    return generate(seed=7)


@pytest.fixture(scope="module")
def rec(data: SyntheticData) -> Reconciliation:
    return reconcile(data.processor, data.ledger)


@pytest.fixture(scope="module")
def audit(rec: Reconciliation) -> pl.DataFrame:
    return audit_trail(rec, run_at=RUN_AT)


def keys(frame: pl.DataFrame) -> list[tuple[str, str]]:
    return sorted(frame.select("kind", "record_id").iter_rows())


def test_every_record_has_exactly_one_audit_row(rec: Reconciliation, audit: pl.DataFrame) -> None:
    assert tuple(audit.columns) == AUDIT_COLUMNS
    assert keys(audit.filter(pl.col("side") == "processor")) == keys(rec.processor)
    assert keys(audit.filter(pl.col("side") == "ledger")) == keys(rec.ledger)


def test_every_row_says_why(audit: pl.DataFrame) -> None:
    assert audit["reason"].null_count() == 0
    matched = audit.filter(pl.col("outcome") == "matched")
    assert matched["rule"].null_count() == 0
    assert matched["counterpart_id"].null_count() == 0
    assert audit.filter(pl.col("outcome") == "break")["cause"].null_count() == 0


def test_audit_records_the_settings_and_run_time(audit: pl.DataFrame) -> None:
    assert set(audit["run_at"]) == {"2026-12-01T09:00:00+00:00"}
    assert set(audit["date_window_days"]) == {3}
    assert set(audit["amount_tolerance_cents"]) == {1}


def test_matched_rows_come_in_pairs(audit: pl.DataFrame) -> None:
    matched = audit.filter(pl.col("outcome") == "matched")
    by_side = dict(matched.group_by("side").len().iter_rows())
    assert by_side["processor"] == by_side["ledger"]


def test_summary_ties_out(audit: pl.DataFrame) -> None:
    summary = scorecard(audit).summary
    for row in summary.iter_rows(named=True):
        assert row["matched"] + row["breaks"] == row["records"]
        assert row["matched_cents"] + row["unreconciled_cents"] == row["total_cents"]
        side = audit.filter(pl.col("side") == row["side"])
        assert row["records"] == side.filter(pl.col("outcome") != "excluded").height
        assert row["total_cents"] == side["amount_cents"].abs().sum()


def test_each_planted_break_is_one_issue(data: SyntheticData, audit: pl.DataFrame) -> None:
    card = scorecard(audit)
    assert dict(card.by_cause.select("cause", "issues").iter_rows()) == dict.fromkeys(
        LEDGER_CAUSES, 3
    )
    headline = card.headline.row(0, named=True)
    assert headline["open_issues"] == 3 * len(LEDGER_CAUSES)
    assert headline["open_issue_cents"] == card.by_cause["value_cents"].sum()


def test_paired_breaks_are_valued_at_the_processor_amount(
    data: SyntheticData, audit: pl.DataFrame
) -> None:
    fx = scorecard(audit).by_cause.filter(pl.col("cause") == "fx")
    planted_usd = round(data.truth.filter(pl.col("cause") == "fx")["amount"].sum() * 100)
    assert fx["value_cents"][0] == planted_usd


def test_aging_buckets_cover_every_issue(audit: pl.DataFrame) -> None:
    card = scorecard(audit)
    assert card.as_of == audit["date"].max()
    assert card.aging["issues"].sum() == card.headline["open_issues"][0]


def test_aging_by_hand() -> None:
    as_of = date(2026, 11, 30)
    p = pl.DataFrame(
        {
            "txn_id": ["t1", "t2", "t3"],
            "type": ["charge"] * 3,
            "created_on": [as_of, as_of - timedelta(days=5), as_of - timedelta(days=40)],
            "amount": [10.0, 20.0, 30.0],
            "currency": ["USD"] * 3,
            "reference": ["A", "B", "C"],
        }
    )
    g = pl.DataFrame(
        schema={
            "entry_id": pl.String,
            "posted_on": pl.Date,
            "kind": pl.String,
            "amount": pl.Float64,
            "currency": pl.String,
            "reference": pl.String,
        }
    )
    card = scorecard(audit_trail(reconcile(p, g, Settings())), as_of=as_of)
    assert list(card.aging.select("age_bucket", "issues", "value_cents").iter_rows()) == [
        ("0-3 days", 1, 1000),
        ("4-7 days", 1, 2000),
        ("over 30 days", 1, 3000),
    ]
    assert card.headline["oldest_issue_days"][0] == 40
    assert card.headline["match_rate_pct"][0] == 0.0


@pytest.fixture(scope="module")
def three_way(data: SyntheticData) -> Reconciliation:
    return reconcile(data.processor, data.ledger, bank_statement=data.bank)


def test_with_a_bank_every_record_has_one_audit_row_per_leg(
    data: SyntheticData, three_way: Reconciliation
) -> None:
    audit = audit_trail(three_way, run_at=RUN_AT)
    assert three_way.bank is not None
    expected = keys(three_way.processor) + keys(three_way.bank.payouts)
    assert keys(audit.filter(pl.col("side") == "processor")) == sorted(expected)
    # Every bank line has a row: matched, a break, or set aside as other activity.
    assert sorted(audit.filter(pl.col("side") == "bank")["record_id"]) == sorted(
        data.bank["line_id"]
    )
    excluded = audit.filter(pl.col("outcome") == "excluded")
    assert excluded.height == 5
    assert excluded["reason"].null_count() == 0
    assert not excluded["primary_break"].any()


def test_with_a_bank_each_planted_break_is_one_issue(
    data: SyntheticData, three_way: Reconciliation
) -> None:
    card = scorecard(audit_trail(three_way, run_at=RUN_AT))
    assert dict(card.by_cause.select("cause", "issues").iter_rows()) == dict.fromkeys(
        BREAK_CAUSES, 3
    )
    assert card.headline["open_issues"][0] == 30


def test_set_aside_lines_are_left_out_of_match_rates(three_way: Reconciliation) -> None:
    summary = scorecard(audit_trail(three_way, run_at=RUN_AT)).summary
    bank = summary.filter(pl.col("side") == "bank").row(0, named=True)
    assert bank["set_aside"] == 5
    assert bank["matched"] + bank["breaks"] == bank["records"]


def test_cash_proof_ties_out_to_the_planted_bank_breaks(
    data: SyntheticData, three_way: Reconciliation
) -> None:
    proof = scorecard(audit_trail(three_way, run_at=RUN_AT)).cash_proof
    rows = {r["source"]: r for r in proof.iter_rows(named=True)}
    assert rows["Ledger cash"]["vs_payouts_cents"] == 0  # no planted break touches ledger cash
    # Deposits are short by the payouts that never arrived and the bank's fees, and over by the
    # deposits no payout explains.
    truth = {
        cause: data.truth.filter(pl.col("cause") == cause)
        for cause in ("deposit_missing", "deposit_mismatch", "unexpected_deposit")
    }
    bank_lines = data.bank.filter(
        pl.col("line_id").is_in(truth["deposit_mismatch"]["record_id"].to_list())
    )
    paid = float(truth["deposit_mismatch"]["amount"].sum())
    fees = round((paid - float(bank_lines["amount"].sum())) * 100)
    expected = (
        -round(float(truth["deposit_missing"]["amount"].sum()) * 100)
        - fees
        + round(float(truth["unexpected_deposit"]["amount"].sum()) * 100)
    )
    assert rows["Bank deposits"]["vs_payouts_cents"] == expected


def test_without_a_bank_the_cash_proof_has_no_bank_row(audit: pl.DataFrame) -> None:
    proof = scorecard(audit).cash_proof
    assert proof["source"].to_list() == ["Processor payouts", "Ledger cash"]


def test_cli_reconcile_with_a_bank_finds_all_thirty(tmp_path, capsys) -> None:
    from payment_reconciliation import main
    from payment_reconciliation.synthetic import write

    write(generate(seed=7), tmp_path)
    main(
        [
            "reconcile",
            "--processor", str(tmp_path / "processor.csv"),
            "--ledger", str(tmp_path / "ledger.csv"),
            "--bank", str(tmp_path / "bank.csv"),
        ]
    )  # fmt: skip
    printed = capsys.readouterr().out
    assert "30 open issues" in printed
    assert "Bank deposits" in printed


def test_cli_reconcile_prints_headline_and_writes_audit(tmp_path, capsys) -> None:
    from payment_reconciliation import main
    from payment_reconciliation.synthetic import write

    write(generate(seed=7), tmp_path)
    out = tmp_path / "audit.csv"
    main(
        [
            "reconcile",
            "--processor", str(tmp_path / "processor.csv"),
            "--ledger", str(tmp_path / "ledger.csv"),
            "--audit", str(out),
        ]
    )  # fmt: skip
    printed = capsys.readouterr().out
    assert "21 open issues" in printed
    assert pl.read_csv(out).height == 754


def test_a_clean_run_gives_typed_empty_tables() -> None:
    # Nothing to clear is the best outcome; the empty tables must still have real column types,
    # or the app can't turn cents into dollars or causes into labels and fails to draw.
    p = pl.DataFrame(
        {
            "txn_id": ["t1"],
            "type": ["charge"],
            "created_on": [date(2026, 11, 10)],
            "amount": [25.0],
            "currency": ["USD"],
            "reference": ["ORD-1"],
        }
    )
    g = pl.DataFrame(
        {
            "entry_id": ["J1"],
            "posted_on": [date(2026, 11, 10)],
            "kind": ["sale"],
            "amount": [25.0],
            "currency": ["USD"],
            "reference": ["ORD-1"],
        }
    )
    card = scorecard(audit_trail(reconcile(p, g)))
    assert card.by_cause.height == card.aging.height == 0
    assert card.by_cause.schema == {"cause": pl.String, "issues": pl.Int64, "value_cents": pl.Int64}
    assert card.aging.schema["value_cents"] == pl.Int64
    assert card.headline.row(0) == (100.0, 0, 0, None)
