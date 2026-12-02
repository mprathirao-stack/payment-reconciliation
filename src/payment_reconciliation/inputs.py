"""Reading and checking CSV files someone uploads, before they reach the engine."""

from __future__ import annotations

import io

import polars as pl

PROCESSOR_REQUIRED = ("txn_id", "type", "created_on", "amount", "currency", "reference")
PROCESSOR_OPTIONAL = ("fee", "payout_id")  # needed only to match fee entries
LEDGER_REQUIRED = ("entry_id", "posted_on", "kind", "amount", "currency", "reference")

PROCESSOR_TYPES = ("charge", "refund", "payout")
LEDGER_KINDS = ("sale", "refund", "fee", "cash")


class InputError(ValueError):
    """An uploaded file cannot be reconciled; the message says how to fix it."""


def read_csv_bytes(contents: bytes, name: str) -> pl.DataFrame:
    try:
        return pl.read_csv(io.BytesIO(contents), try_parse_dates=True)
    except Exception as exc:  # polars raises several types for unreadable files
        raise InputError(f"{name}: could not read it as CSV ({exc}).") from exc


def _check(
    frame: pl.DataFrame, name: str, required: tuple[str, ...], column: str, allowed: tuple
) -> None:
    missing = [c for c in required if c not in frame.columns]
    if missing:
        raise InputError(f"{name} is missing column(s): {', '.join(missing)}.")
    if frame.height == 0:
        raise InputError(f"{name} has no rows.")
    unknown = sorted(set(frame[column].cast(pl.String).drop_nulls()) - set(allowed))
    if unknown:
        raise InputError(
            f"{name} has unexpected {column} value(s): {', '.join(unknown[:5])}. "
            f"Expected: {', '.join(allowed)}."
        )
    ids = required[0]
    if frame[ids].n_unique() != frame.height:
        raise InputError(f"{name} has repeated {ids} values; each row needs its own id.")


def validate(processor: pl.DataFrame, ledger: pl.DataFrame) -> list[str]:
    """Raise InputError for files that can't be used; return warnings for ones that can."""
    _check(processor, "Processor file", PROCESSOR_REQUIRED, "type", PROCESSOR_TYPES)
    _check(ledger, "Ledger file", LEDGER_REQUIRED, "kind", LEDGER_KINDS)
    warnings = []
    absent = [c for c in PROCESSOR_OPTIONAL if c not in processor.columns]
    if absent:
        warnings.append(
            f"Processor file has no {' or '.join(absent)} column, so ledger fee entries "
            "can't be matched and will show as breaks."
        )
    return warnings
