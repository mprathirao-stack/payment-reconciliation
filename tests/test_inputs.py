import re

import pytest

from payment_reconciliation.inputs import InputError, read_csv_bytes, validate
from payment_reconciliation.synthetic import generate

PROCESSOR_CSV = b"""txn_id,type,created_on,amount,currency,reference
t1,charge,2026-11-10,25.00,USD,ORD-1
"""
LEDGER_CSV = b"""entry_id,posted_on,kind,amount,currency,reference
J1,2026-11-10,sale,25.00,USD,ORD-1
"""


def test_generated_files_are_valid_with_no_warnings() -> None:
    data = generate(seed=7)
    assert validate(data.processor, data.ledger) == []


def test_minimal_upload_is_valid_but_warns_about_fees() -> None:
    p = read_csv_bytes(PROCESSOR_CSV, "processor.csv")
    g = read_csv_bytes(LEDGER_CSV, "ledger.csv")
    assert [w.split(",")[0] for w in validate(p, g)] == [
        "Processor file has no fee or payout_id column"
    ]


@pytest.mark.parametrize(
    ("processor", "ledger", "message"),
    [
        (PROCESSOR_CSV.replace(b"reference", b"ref"), LEDGER_CSV, "missing column(s): reference"),
        (PROCESSOR_CSV.replace(b"charge", b"chargeback"), LEDGER_CSV, "unexpected type"),
        (PROCESSOR_CSV, LEDGER_CSV.replace(b"J1,", b"J1,2026-11-10,sale,1,USD,X\nJ1,"), "repeated"),
        (PROCESSOR_CSV.split(b"\n")[0] + b"\n", LEDGER_CSV, "has no rows"),
    ],
)
def test_bad_uploads_explain_the_problem(processor: bytes, ledger: bytes, message: str) -> None:
    with pytest.raises(InputError, match=re.escape(message)):
        validate(read_csv_bytes(processor, "p"), read_csv_bytes(ledger, "g"))
