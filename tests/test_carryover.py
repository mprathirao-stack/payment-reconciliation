from datetime import date

import polars as pl
import pytest

from payment_reconciliation.breaks import work_list
from payment_reconciliation.carryover import (
    carry_over,
    exports_as_of,
    first_run,
    read_previous,
    sample_last_run,
)
from payment_reconciliation.inputs import InputError
from payment_reconciliation.reconcile import reconcile
from payment_reconciliation.synthetic import generate

AS_OF = date(2026, 12, 8)


def _issues() -> pl.DataFrame:
    data = generate(seed=7)
    return work_list(reconcile(data.processor, data.ledger, None, data.bank).breaks)


def test_a_first_run_marks_every_issue_new() -> None:
    result = carry_over(_issues(), None, AS_OF)

    assert result.carried == 0
    assert result.new == result.work_list.height == 30
    assert result.cleared.height == 0
    assert set(result.work_list["first_flagged"]) == {AS_OF}
    assert set(result.work_list["runs_open"]) == {1}
    assert set(result.work_list["days_open"]) == {0}


def test_an_issue_still_open_keeps_its_first_date_and_the_teams_notes() -> None:
    issues = _issues()
    earlier = date(2026, 11, 24)
    previous = first_run(issues.head(2), earlier).with_columns(
        pl.Series("owner", ["Ada", ""]),
        pl.Series("status", ["investigating", "open"]),
        pl.Series("resolution", ["Asked the bank for a trace", ""]),
    )

    result = carry_over(issues, previous, AS_OF)
    work = result.work_list

    assert (result.carried, result.new) == (2, 28)
    first, second = work.row(0, named=True), work.row(1, named=True)
    assert (first["first_flagged"], first["runs_open"], first["days_open"]) == (earlier, 2, 14)
    assert (first["owner"], first["status"]) == ("Ada", "investigating")
    assert first["resolution"] == "Asked the bank for a trace"
    # Blank notes last time leave this run's defaults in place.
    assert (second["owner"], second["status"]) == ("", "open")
    assert work.row(2, named=True)["runs_open"] == 1


def test_an_issue_no_longer_open_is_reported_as_cleared() -> None:
    issues = _issues()
    gone = first_run(issues.head(1), date(2026, 11, 24)).with_columns(
        pl.lit("processor:sale:txn_99999").alias("issue_key"), pl.lit("Rex").alias("owner")
    )

    result = carry_over(issues, gone, AS_OF)

    assert result.cleared.height == 1
    assert result.cleared.row(0, named=True)["owner"] == "Rex"
    assert result.new == 30


def test_a_payouts_cash_and_fee_issues_are_kept_apart() -> None:
    # A payout's cash and its fee total share a record id; the key tells them apart.
    keys = _issues()["issue_key"]
    assert keys.n_unique() == keys.len()
    assert all(k.count(":") == 2 for k in keys)


def test_read_previous_round_trips_the_work_list_this_tool_writes() -> None:
    written = first_run(_issues(), date(2026, 11, 24)).write_csv().encode()

    previous = read_previous(written, "last.csv")

    assert previous.height == 30
    assert previous.schema["first_flagged"] == pl.Date
    assert carry_over(_issues(), previous, AS_OF).carried == 30


def test_read_previous_refuses_a_file_from_somewhere_else() -> None:
    with pytest.raises(InputError, match="isn't a work list from this tool"):
        read_previous(b"id,amount\n1,2\n", "other.csv")


def test_read_previous_explains_a_bad_date() -> None:
    bad = first_run(_issues().head(1), AS_OF).with_columns(
        pl.lit("24/11/2026").alias("first_flagged")
    )
    with pytest.raises(InputError, match="YYYY-MM-DD"):
        read_previous(bad.write_csv().encode(), "last.csv")


def test_exports_as_of_drops_records_dated_after_the_cutoff() -> None:
    data = generate(seed=7)
    cutoff = date(2026, 11, 20)

    processor, ledger, bank = exports_as_of(data.processor, data.ledger, data.bank, cutoff)

    assert bank is not None
    for frame, column in ((processor, "created_on"), (ledger, "posted_on"), (bank, "posted_on")):
        assert frame.filter(pl.col(column) > cutoff).height == 0
    assert 0 < processor.height < data.processor.height


def test_the_samples_last_run_has_new_carried_and_cleared_issues() -> None:
    data = generate(seed=7)

    previous, then = sample_last_run(data.processor, data.ledger, data.bank, AS_OF)
    result = carry_over(_issues(), previous, AS_OF)

    assert then == date(2026, 11, 24)
    assert (result.carried, result.new, result.cleared.height) == (26, 4, 4)
    assigned = result.work_list.filter(pl.col("owner") != "")
    assert set(assigned["owner"]) == {"Ada", "Rex"}
    assert set(assigned["status"]) == {"investigating"}
