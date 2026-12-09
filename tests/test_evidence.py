import hashlib
from datetime import UTC, datetime

import polars as pl

from payment_reconciliation.audit import audit_trail
from payment_reconciliation.breaks import work_list
from payment_reconciliation.carryover import carry_over, sample_last_run
from payment_reconciliation.evidence import close_pack, fingerprint
from payment_reconciliation.matching import Settings
from payment_reconciliation.reconcile import reconcile
from payment_reconciliation.scorecard import scorecard
from payment_reconciliation.synthetic import generate

RUN_AT = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)


def _pack(with_last_run: bool) -> str:
    data = generate(seed=7)
    settings = Settings()
    rec = reconcile(data.processor, data.ledger, settings, data.bank)
    card = scorecard(audit_trail(rec, RUN_AT))
    previous = (
        sample_last_run(data.processor, data.ledger, data.bank, card.as_of)[0]
        if with_last_run
        else None
    )
    carry = carry_over(work_list(rec.breaks), previous, card.as_of)
    inputs = [fingerprint("processor.csv", data.processor), fingerprint("ledger.csv", data.ledger)]
    return close_pack(
        card,
        carry.work_list,
        settings,
        inputs,
        "USD",
        RUN_AT,
        carry.cleared if with_last_run else None,
    )


def test_fingerprint_is_the_sha256_of_the_data_as_csv() -> None:
    frame = pl.DataFrame({"a": [1, 2]})
    found = fingerprint("x.csv", frame)
    assert found.rows == 2
    assert found.sha256 == hashlib.sha256(b"a\n1\n2\n").hexdigest()


def test_close_pack_has_every_section_a_reviewer_signs_off() -> None:
    pack = _pack(with_last_run=False)

    for heading in (
        "# Reconciliation close pack",
        "## Summary",
        "## Inputs",
        "## Settings",
        "## Cash proof",
        "## Open issues by cause",
        "## Open issues by age",
        "## Open issues",
        "## Sign-off",
    ):
        assert heading in pack
    assert "Cleared since the last run" not in pack
    assert "Open issues: **30**" in pack
    assert "Prepared by:" in pack and "Reviewed by:" in pack
    assert "Amount tolerance: 1 cent\n" in pack
    assert "**Run at:** 2026-12-09T09:00:00+00:00" in pack


def test_close_pack_lists_one_row_per_open_issue_with_its_age() -> None:
    pack = _pack(with_last_run=True)
    open_issues = pack.split("## Open issues\n")[1].split("## Cleared")[0]

    rows = [
        line for line in open_issues.splitlines() if line.startswith("| ") and "---" not in line
    ]
    assert len(rows) == 1 + 30  # header + one per issue
    assert "| Ada | investigating |" in open_issues
    assert "Since the last run: **26** carried over, **4** new, **4** cleared" in pack
    cleared = pack.split("## Cleared since the last run\n")[1].split("## Sign-off")[0]
    assert cleared.count("\n| ") == 1 + 4


def test_close_pack_escapes_pipes_in_text() -> None:
    pack = _pack(with_last_run=False)
    assert "Processor payouts | $" in pack  # the cash proof table rendered
    from payment_reconciliation.evidence import _cell

    assert _cell("a|b\nc") == "a\\|b c"


def test_close_pack_shows_money_in_the_runs_currency() -> None:
    pack = _pack(with_last_run=False)
    assert "$22,215.25" in pack
