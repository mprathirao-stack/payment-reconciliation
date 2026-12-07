import re
from datetime import date

import pytest

from payment_reconciliation.audit import audit_trail
from payment_reconciliation.inputs import (
    BANK_TEMPLATE,
    LEDGER_TEMPLATE,
    PROCESSOR_TEMPLATE,
    InputError,
    Prepared,
    prepare,
    read_csv_bytes,
    validate,
)
from payment_reconciliation.reconcile import reconcile
from payment_reconciliation.scorecard import scorecard
from payment_reconciliation.synthetic import generate

PROCESSOR_CSV = b"""txn_id,type,created_on,amount,currency,reference
t1,charge,2026-11-10,25.00,USD,ORD-1
"""
LEDGER_CSV = b"""entry_id,posted_on,kind,amount,currency,reference
J1,2026-11-10,sale,25.00,USD,ORD-1
"""


def load(processor: bytes, ledger: bytes) -> Prepared:
    return prepare(read_csv_bytes(processor, "p"), read_csv_bytes(ledger, "g"))


def test_generated_files_are_valid_with_no_warnings() -> None:
    data = generate(seed=7)
    assert validate(data.processor, data.ledger) == []
    assert prepare(data.processor, data.ledger).warnings == []


def test_minimal_upload_is_valid_but_warns_about_fees() -> None:
    assert [w.split(",")[0] for w in load(PROCESSOR_CSV, LEDGER_CSV).warnings] == [
        "Processor file has no fee or payout_id column"
    ]


@pytest.mark.parametrize(
    ("processor", "ledger", "message"),
    [
        (PROCESSOR_CSV.replace(b"reference", b"ref"), LEDGER_CSV, "missing column(s): reference"),
        (PROCESSOR_CSV.replace(b"charge", b"chargeback"), LEDGER_CSV, "unexpected type"),
        (PROCESSOR_CSV, LEDGER_CSV.replace(b"J1,", b"J1,2026-11-10,sale,1,USD,X\nJ1,"), "repeated"),
        (PROCESSOR_CSV.split(b"\n")[0] + b"\n", LEDGER_CSV, "has no rows"),
        (b"", LEDGER_CSV, "p is empty"),
        (PROCESSOR_CSV.replace(b"2026-11-10", b"11/10/2026"), LEDGER_CSV, "unreadable created_on"),
        (PROCESSOR_CSV.replace(b"25.00", b"25 USD"), LEDGER_CSV, "unreadable amount on line 2"),
        (PROCESSOR_CSV.replace(b"25.00", b'"1.234,50"'), LEDGER_CSV, "unreadable amount on line 2"),
        (PROCESSOR_CSV.replace(b"25.00", b"-$"), LEDGER_CSV, "unreadable amount on line 2"),
        (PROCESSOR_CSV, LEDGER_CSV.replace(b"ORD-1", b""), "blank reference on line 2"),
    ],
)
def test_bad_uploads_explain_the_problem(processor: bytes, ledger: bytes, message: str) -> None:
    with pytest.raises(InputError, match=re.escape(message)):
        load(processor, ledger)


def test_every_problem_is_listed_with_line_numbers() -> None:
    rows = "".join(f"t{i},charge,soon,25.00,USD,ORD-{i}\n" for i in range(7))
    processor = PROCESSOR_CSV.split(b"\n")[0] + b"\n" + rows.encode()
    with pytest.raises(InputError) as error:
        load(processor, LEDGER_CSV.replace(b"25.00", b"lots"))
    message = str(error.value)
    assert "unreadable created_on on lines 2, 3, 4, 5, 6 and 2 more" in message
    assert "Ledger file: unreadable amount on line 2" in message


def test_common_export_quirks_are_cleaned_not_rejected() -> None:
    # Spaces in headers and values, capitalised kinds, lower-case currency, "$1,234.50",
    # timestamps with a time zone, and an id with leading zeros.
    processor = b"""txn_id , type,created_on,amount,currency,reference
0042, Charge ,2026-11-30T23:30:00-08:00,"$1,234.50",usd,ORD-1
"""
    ledger = b"""entry_id,posted_on,kind,amount,currency,reference
J1,2026-11-30,SALE,1234.50,USD, ORD-1
"""
    files = load(processor, ledger)
    p = files.processor.row(0, named=True)
    assert p == {
        "txn_id": "0042",
        "type": "charge",
        # The calendar date as written: a time zone never moves a sale to another day.
        "created_on": date(2026, 11, 30),
        "amount": 1234.50,
        "currency": "USD",
        "reference": "ORD-1",
    }
    rec = reconcile(files.processor, files.ledger)
    assert rec.matches["rule"].to_list() == ["exact"]


def test_debit_credit_sign_convention_is_flagged() -> None:
    ledger = LEDGER_CSV + b"J2,2026-11-12,refund,25.00,USD,ORD-1\n"
    processor = PROCESSOR_CSV + b"t2,refund,2026-11-12,-25.00,USD,ORD-1\n"
    warnings = load(processor, ledger).warnings
    assert any(w.startswith("Ledger file: 1 of 1 refund, fee, cash amounts") for w in warnings)


def test_processor_in_several_currencies_is_flagged() -> None:
    processor = PROCESSOR_CSV + b"t2,charge,2026-11-12,10.00,EUR,ORD-2\n"
    warnings = load(processor, LEDGER_CSV).warnings
    assert any("more than one currency (EUR, USD)" in w for w in warnings)


def test_templates_reconcile_cleanly() -> None:
    files = load(PROCESSOR_TEMPLATE.encode(), LEDGER_TEMPLATE.encode())
    assert files.warnings == []
    rec = reconcile(files.processor, files.ledger)
    assert rec.breaks.height == 0
    headline = scorecard(audit_trail(rec)).headline.row(0, named=True)
    assert headline["match_rate_pct"] == 100.0


def test_sample_files_round_trip_through_csv() -> None:
    data = generate(seed=7)
    files = load(data.processor.write_csv().encode(), data.ledger.write_csv().encode())
    from_csv = reconcile(files.processor, files.ledger)
    direct = reconcile(data.processor, data.ledger)
    assert from_csv.breaks.equals(direct.breaks)


BANK_CSV = b"""line_id,posted_on,amount,currency,description
B1,2026-11-11,25.00,USD,CARDCO PAYOUT po_1
"""


def test_without_a_bank_file_there_is_no_bank() -> None:
    assert load(PROCESSOR_CSV, LEDGER_CSV).bank is None


def test_a_bank_file_is_cleaned_like_the_others() -> None:
    bank = BANK_CSV.replace(b"25.00", b'" $1,025.00 "').replace(b"2026-11-11", b"2026-11-11T09:30")
    files = prepare(
        read_csv_bytes(PROCESSOR_CSV, "p"),
        read_csv_bytes(LEDGER_CSV, "g"),
        read_csv_bytes(bank, "b"),
    )
    assert files.bank is not None
    assert files.bank.row(0) == ("B1", date(2026, 11, 11), 1025.0, "USD", "CARDCO PAYOUT po_1")


@pytest.mark.parametrize(
    ("bank", "message"),
    [
        (BANK_CSV.replace(b"description", b"memo"), "Bank file is missing column(s): description"),
        (BANK_CSV.split(b"\n")[0] + b"\n", "Bank file has no rows"),
        (BANK_CSV + b"B1,2026-11-12,5.00,USD,X\n", "repeated line_id"),
        (
            BANK_CSV.replace(b"2026-11-11", b"11/11/2026"),
            "Bank file: unreadable posted_on on line 2",
        ),
        (BANK_CSV.replace(b"25.00", b"twenty"), "Bank file: unreadable amount on line 2"),
    ],
)
def test_bad_bank_files_explain_the_problem(bank: bytes, message: str) -> None:
    with pytest.raises(InputError, match=re.escape(message)):
        prepare(
            read_csv_bytes(PROCESSOR_CSV, "p"),
            read_csv_bytes(LEDGER_CSV, "g"),
            read_csv_bytes(bank, "b"),
        )


def test_a_bank_file_that_never_names_the_processor_is_flagged() -> None:
    bank = BANK_CSV.replace(b"CARDCO PAYOUT po_1", b"ACH CREDIT")
    files = prepare(
        read_csv_bytes(PROCESSOR_CSV, "p"),
        read_csv_bytes(LEDGER_CSV, "g"),
        read_csv_bytes(bank, "b"),
    )
    assert any("No line in the bank file names CARDCO" in w for w in files.warnings)


def test_three_templates_reconcile_cleanly() -> None:
    files = prepare(
        read_csv_bytes(PROCESSOR_TEMPLATE.encode(), "p"),
        read_csv_bytes(LEDGER_TEMPLATE.encode(), "g"),
        read_csv_bytes(BANK_TEMPLATE.encode(), "b"),
    )
    assert files.warnings == []
    rec = reconcile(files.processor, files.ledger, bank_statement=files.bank)
    assert rec.breaks.height == 0
    card = scorecard(audit_trail(rec))
    assert card.headline["match_rate_pct"][0] == 100.0
    assert card.cash_proof["vs_payouts_cents"].to_list() == [0, 0, 0]


def test_sample_bank_round_trips_through_csv() -> None:
    data = generate(seed=7)
    files = prepare(
        read_csv_bytes(data.processor.write_csv().encode(), "p"),
        read_csv_bytes(data.ledger.write_csv().encode(), "g"),
        read_csv_bytes(data.bank.write_csv().encode(), "b"),
    )
    assert files.warnings == []
    from_csv = reconcile(files.processor, files.ledger, bank_statement=files.bank)
    direct = reconcile(data.processor, data.ledger, bank_statement=data.bank)
    assert from_csv.breaks.equals(direct.breaks)
