"""One call from raw exports to matches and explained breaks."""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from payment_reconciliation.bank import DEFAULT_PROCESSOR_NAME, BankResult, match_bank
from payment_reconciliation.breaks import classify_breaks
from payment_reconciliation.matching import Settings, ledger_items, match, processor_items


@dataclass(frozen=True)
class Reconciliation:
    settings: Settings
    processor: pl.DataFrame  # processor items, including one fee total per payout
    ledger: pl.DataFrame  # ledger items
    matches: pl.DataFrame  # processor ↔ ledger
    breaks: pl.DataFrame  # both legs: processor ↔ ledger, and payout ↔ bank when there is a bank
    bank: BankResult | None = None  # the bank leg, when a bank statement was given


def reconcile(
    processor_export: pl.DataFrame,
    ledger_export: pl.DataFrame,
    settings: Settings | None = None,
    bank_statement: pl.DataFrame | None = None,
    processor_name: str = DEFAULT_PROCESSOR_NAME,
) -> Reconciliation:
    """Match the processor against the ledger and, given a bank statement, against the bank."""
    settings = settings or Settings()
    processor = processor_items(processor_export)
    ledger = ledger_items(ledger_export)
    result = match(processor, ledger, settings)
    breaks = classify_breaks(
        ledger, result.matches, result.unmatched_processor, result.unmatched_ledger, settings
    )
    bank = None
    if bank_statement is not None:
        bank = match_bank(processor, bank_statement, settings, processor_name)
        breaks = pl.concat([breaks, bank.breaks])
    return Reconciliation(settings, processor, ledger, result.matches, breaks, bank)
