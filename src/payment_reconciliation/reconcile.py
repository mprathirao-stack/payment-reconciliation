"""One call from raw exports to matches and explained breaks."""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from payment_reconciliation.breaks import classify_breaks
from payment_reconciliation.matching import Settings, ledger_items, match, processor_items


@dataclass(frozen=True)
class Reconciliation:
    settings: Settings
    processor: pl.DataFrame  # processor items, including one fee total per payout
    ledger: pl.DataFrame  # ledger items
    matches: pl.DataFrame
    breaks: pl.DataFrame


def reconcile(
    processor_export: pl.DataFrame, ledger_export: pl.DataFrame, settings: Settings | None = None
) -> Reconciliation:
    settings = settings or Settings()
    processor = processor_items(processor_export)
    ledger = ledger_items(ledger_export)
    result = match(processor, ledger, settings)
    breaks = classify_breaks(
        ledger, result.matches, result.unmatched_processor, result.unmatched_ledger, settings
    )
    return Reconciliation(settings, processor, ledger, result.matches, breaks)
