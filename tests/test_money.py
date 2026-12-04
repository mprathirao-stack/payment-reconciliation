import polars as pl
import pytest

from payment_reconciliation.money import MIXED, format_money, in_units, run_currency, unit


@pytest.mark.parametrize(
    ("currencies", "expected"),
    [
        (["USD", "USD"], "USD"),
        (["EUR", None, "EUR"], "EUR"),
        (["USD", "EUR"], None),
        ([], None),
    ],
)
def test_run_currency_is_the_single_processor_currency(
    currencies: list[str | None], expected: str | None
) -> None:
    assert run_currency(currencies) == expected


@pytest.mark.parametrize(
    ("cents", "currency", "text"),
    [
        (506776, "USD", "$5,067.76"),
        (123450, "EUR", "EUR 1,234.50"),
        (-4550, "USD", "-$45.50"),
        (-4550, "GBP", "-GBP 45.50"),
        (123450, None, "1,234.50"),
        (0, "USD", "$0.00"),
    ],
)
def test_format_money(cents: int, currency: str | None, text: str) -> None:
    assert format_money(cents, currency) == text


def test_units_for_column_names() -> None:
    assert unit("USD") == "$"
    assert unit("EUR") == "EUR"
    assert unit(None) == MIXED


def test_in_units_renames_and_converts_cents_columns_only() -> None:
    frame = pl.DataFrame({"cause": ["fx"], "value_cents": [12345], "issues": [1]})
    assert in_units(frame, "EUR").to_dicts() == [
        {"cause": "fx", "value (EUR)": 123.45, "issues": 1}
    ]
    assert in_units(frame, "USD").columns == ["cause", "value ($)", "issues"]
    assert in_units(frame, None).columns == ["cause", f"value ({MIXED})", "issues"]


def test_sample_month_is_labelled_in_dollars_despite_its_fx_breaks() -> None:
    from payment_reconciliation.synthetic import generate

    data = generate(seed=7)
    assert "EUR" in set(data.ledger["currency"])  # the planted FX breaks
    assert run_currency(data.processor["currency"]) == "USD"
