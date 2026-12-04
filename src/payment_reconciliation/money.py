"""How money is labelled on screen: in the data's own currency, never "$" by assumption.

The run's currency is the one the processor settles in. The ledger may book a sale in another
currency, but that is an FX break the engine explains, not a second currency for the run. When
the processor settles in several currencies the totals add amounts at face value, so they are
shown without a currency (and the upload check warns about it).
"""

from __future__ import annotations

from collections.abc import Iterable

import polars as pl

SYMBOLS = {"USD": "$"}
MIXED = "mixed currencies"


def run_currency(processor_currencies: Iterable[str | None]) -> str | None:
    """The single currency the processor settles in, or None if there are several (or none)."""
    found = {c for c in processor_currencies if c}
    return found.pop() if len(found) == 1 else None


def unit(currency: str | None) -> str:
    """The unit for a column name: "$" for USD, the code for others, a neutral word if mixed."""
    if currency is None:
        return MIXED
    return SYMBOLS.get(currency, currency)


def format_money(cents: int, currency: str | None) -> str:
    """Cents as text: "$1,234.50", "EUR 1,234.50", or "1,234.50" when currencies are mixed."""
    sign = "-" if cents < 0 else ""
    number = f"{abs(cents) / 100:,.2f}"
    if currency is None:
        return f"{sign}{number}"
    symbol = SYMBOLS.get(currency)
    return f"{sign}{symbol}{number}" if symbol else f"{sign}{currency} {number}"


def in_units(frame: pl.DataFrame, currency: str | None) -> pl.DataFrame:
    """Every ``*_cents`` column as whole units, named "<name> (<unit>)": "amount ($)"."""
    return frame.select(
        [
            (pl.col(c) / 100).round(2).alias(f"{c.removesuffix('_cents')} ({unit(currency)})")
            if c.endswith("_cents")
            else pl.col(c)
            for c in frame.columns
        ]
    )
