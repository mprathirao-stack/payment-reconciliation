import importlib.util
from pathlib import Path

APP = Path(__file__).parents[1] / "notebooks" / "app.py"


def test_app_runs_on_the_sample_and_finds_every_planted_break() -> None:
    spec = importlib.util.spec_from_file_location("reconciliation_app", APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    _, defs = module.app.run()

    headline = defs["card"].headline.row(0, named=True)
    assert headline["open_issues"] == 30  # both legs: the sample includes a bank statement
    assert defs["audit"].height == 821
    assert defs["card"].cash_proof.height == 3
    assert defs["warnings"] == []
    # The sample compares itself with the same month two weeks earlier.
    carry = defs["carry"]
    assert (carry.carried, carry.new, carry.cleared.height) == (26, 4, 4)
    assert defs["pack"].startswith("# Reconciliation close pack")


def test_app_tables_render_when_there_is_nothing_to_clear() -> None:
    from payment_reconciliation.audit import audit_trail
    from payment_reconciliation.inputs import (
        LEDGER_TEMPLATE,
        PROCESSOR_TEMPLATE,
        prepare,
        read_csv_bytes,
    )
    from payment_reconciliation.reconcile import reconcile
    from payment_reconciliation.scorecard import scorecard

    spec = importlib.util.spec_from_file_location("reconciliation_app", APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    files = prepare(
        read_csv_bytes(PROCESSOR_TEMPLATE.encode(), "p"),
        read_csv_bytes(LEDGER_TEMPLATE.encode(), "g"),
    )
    card = scorecard(audit_trail(reconcile(files.processor, files.ledger)))
    for table in (card.by_cause, card.aging, card.summary, card.cash_proof):
        assert module.with_money(table, "USD").height == table.height


def test_app_labels_money_in_the_uploaded_currency() -> None:
    import polars as pl

    spec = importlib.util.spec_from_file_location("reconciliation_app", APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    frame = pl.DataFrame({"cause": ["fx"], "value_cents": [12345]})
    assert module.with_money(frame, "EUR").to_dicts() == [
        {"cause": "FX / currency", "value (EUR)": 123.45}
    ]
