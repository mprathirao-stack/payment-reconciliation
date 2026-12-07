"""Reading, cleaning and checking CSV files someone uploads, before they reach the engine.

Files are read as text first, so nothing is guessed: ids and references keep their leading
zeros, and every date and amount is parsed by one rule the error messages can describe.

Cleaning is deliberately small and predictable:
- column names and values are trimmed; ``type``/``kind`` are lower-cased, ``currency`` upper-cased
- dates: ``YYYY-MM-DD``, optionally followed by a time and zone (``2026-11-10T23:05:00-08:00``).
  The calendar date as written is kept: the time and zone are ignored, so a sale is never moved
  to another day by a time-zone conversion.
- amounts: plain numbers, with an optional ``$`` and thousands commas (``-$1,234.50``); a
  decimal comma (``1.234,50``) is reported rather than guessed at

Anything that still can't be read is reported with its row number, so it can be fixed in the
file. Files that can be used but look odd get a warning instead.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import polars as pl

from payment_reconciliation.bank import DEFAULT_PROCESSOR_NAME

PROCESSOR_REQUIRED = ("txn_id", "type", "created_on", "amount", "currency", "reference")
PROCESSOR_OPTIONAL = ("fee", "payout_id")  # needed only to match fee entries
LEDGER_REQUIRED = ("entry_id", "posted_on", "kind", "amount", "currency", "reference")
BANK_REQUIRED = ("line_id", "posted_on", "amount", "currency", "description")

PROCESSOR_TYPES = ("charge", "refund", "payout")
LEDGER_KINDS = ("sale", "refund", "fee", "cash")

# Money out of the processor balance: negative on both sides (see the README's data model).
MONEY_OUT = {"processor": ("refund", "payout"), "ledger": ("refund", "fee", "cash")}

MAX_ISSUES_SHOWN = 5

# Small files a visitor can download, fill in and upload. Same columns the engine reads.
PROCESSOR_TEMPLATE = """txn_id,type,created_on,amount,fee,currency,reference,payout_id
txn_001,charge,2026-11-03,120.00,3.78,USD,ORD-1001,po_01
txn_002,charge,2026-11-03,45.50,1.62,USD,ORD-1002,po_01
txn_003,refund,2026-11-04,-45.50,0.00,USD,ORD-1002,po_02
txn_004,payout,2026-11-05,-160.10,0.00,USD,po_01,po_01
"""
LEDGER_TEMPLATE = """entry_id,posted_on,kind,amount,currency,reference,memo
JE-001,2026-11-03,sale,120.00,USD,ORD-1001,Card sale
JE-002,2026-11-04,sale,45.50,USD,ORD-1002,Card sale
JE-003,2026-11-04,refund,-45.50,USD,ORD-1002,Card refund
JE-004,2026-11-05,fee,-5.40,USD,po_01,Processing fees
JE-005,2026-11-06,cash,-160.10,USD,po_01,Processor deposit
"""
# The bank names the processor on its deposits (CARDCO in the sample); other lines are left out.
BANK_TEMPLATE = """line_id,posted_on,amount,currency,description
BNK-001,2026-11-01,-1850.00,USD,RENT NOVEMBER
BNK-002,2026-11-06,160.10,USD,CARDCO PAYOUT po_01
"""


class InputError(ValueError):
    """An uploaded file cannot be reconciled; the message says how to fix it."""


@dataclass(frozen=True)
class Prepared:
    processor: pl.DataFrame
    ledger: pl.DataFrame
    warnings: list[str]
    bank: pl.DataFrame | None = None


def read_csv_bytes(contents: bytes, name: str) -> pl.DataFrame:
    """Read a CSV with every column as text and trimmed column names."""
    if not contents.strip():
        raise InputError(f"{name} is empty.")
    try:
        frame = pl.read_csv(io.BytesIO(contents), infer_schema=False)
    except Exception as exc:  # polars raises several types for unreadable files
        raise InputError(f"{name}: could not read it as CSV ({exc}).") from exc
    return frame.rename({c: c.strip() for c in frame.columns})


def _text(column: str) -> pl.Expr:
    """Trimmed text, with blanks as missing."""
    value = pl.col(column).cast(pl.String).str.strip_chars()
    return pl.when(value == "").then(None).otherwise(value)


def _date(frame: pl.DataFrame, column: str) -> pl.Expr:
    dtype = frame.schema[column]
    if dtype == pl.Date:
        return pl.col(column)
    if isinstance(dtype, pl.Datetime):
        return pl.col(column).dt.date()
    value = _text(column)
    return (
        pl.when(value.str.contains(r"^\d{4}-\d{2}-\d{2}([T ].*)?$"))
        .then(value.str.slice(0, 10).str.to_date("%Y-%m-%d", strict=False))
        .otherwise(None)
    )


def _amount(frame: pl.DataFrame, column: str) -> pl.Expr:
    if frame.schema[column].is_numeric():
        return pl.col(column).cast(pl.Float64)
    plain = _text(column).str.replace("$", "", literal=True)
    # Commas only as thousands separators: "1.234,50" (a decimal comma) is rejected, not misread.
    well_formed = plain.str.contains(r"^[-+]?(\d{1,3}(,\d{3})+|\d+)?(\.\d+)?$") & (plain != "-")
    return (
        pl.when(well_formed)
        .then(plain.str.replace_all(",", "", literal=True).cast(pl.Float64, strict=False))
        .otherwise(None)
    )


def clean(frame: pl.DataFrame, side: str) -> pl.DataFrame:
    """Trim, normalize case and parse dates and amounts. Unreadable values become missing."""
    frame = frame.rename({c: c.strip() for c in frame.columns})
    date_col, kind_col = ("created_on", "type") if side == "processor" else ("posted_on", "kind")
    if side == "bank":
        kind_col = ""  # a bank statement has no kind column
    exprs = []
    for c in frame.columns:
        if c == date_col:
            exprs.append(_date(frame, c).alias(c))
        elif c in ("amount", "fee", "net"):
            exprs.append(_amount(frame, c).alias(c))
        elif c == kind_col:
            exprs.append(_text(c).str.to_lowercase().alias(c))
        elif c == "currency":
            exprs.append(_text(c).str.to_uppercase().alias(c))
        elif frame.schema[c] == pl.String:
            exprs.append(_text(c).alias(c))
        else:
            exprs.append(pl.col(c))
    return frame.select(exprs)


def _rows(mask: pl.Series) -> str:
    """CSV line numbers (header is line 1) of the rows where mask is true."""
    lines = [str(i + 2) for i in mask.arg_true().to_list()]
    shown = ", ".join(lines[:MAX_ISSUES_SHOWN])
    more = f" and {len(lines) - MAX_ISSUES_SHOWN} more" if len(lines) > MAX_ISSUES_SHOWN else ""
    return f"line{'s' if len(lines) > 1 else ''} {shown}{more}"


def _quality_issues(raw: pl.DataFrame, cleaned: pl.DataFrame, name: str, required: tuple) -> list:
    """Blank required values, and dates or amounts that could not be read."""
    issues = []
    for c in required:
        was_blank = raw[c].cast(pl.String).str.strip_chars().fill_null("") == ""
        unreadable = cleaned[c].is_null() & ~was_blank
        if was_blank.any():
            issues.append(f"{name}: blank {c} on {_rows(was_blank)}.")
        if unreadable.any():
            hint = "use YYYY-MM-DD" if c in ("created_on", "posted_on") else "use a number"
            issues.append(f"{name}: unreadable {c} on {_rows(unreadable)} ({hint}).")
    if "fee" in cleaned.columns:
        bad_fee = cleaned["fee"].is_null() & (raw["fee"].cast(pl.String).str.strip_chars() != "")
        if bad_fee.any():
            issues.append(f"{name}: unreadable fee on {_rows(bad_fee)} (use a number).")
    return issues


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


def _sign_warning(frame: pl.DataFrame, name: str, side: str, column: str) -> str | None:
    """Most money-out records positive usually means a debit/credit sign convention."""
    out = frame.filter(pl.col(column).is_in(list(MONEY_OUT[side])), pl.col("amount") != 0)
    positive = out.filter(pl.col("amount") > 0).height
    if out.height and positive * 2 > out.height:
        kinds = ", ".join(MONEY_OUT[side])
        return (
            f"{name}: {positive} of {out.height} {kinds} amounts are positive. Money out should "
            "be negative on both sides, or these will show as amount mismatches."
        )
    return None


def validate(processor: pl.DataFrame, ledger: pl.DataFrame) -> list[str]:
    """Raise InputError for files that can't be used; return warnings for ones that can.

    Expects cleaned files (see ``clean``), with dates and amounts already parsed.
    """
    _check(processor, "Processor file", PROCESSOR_REQUIRED, "type", PROCESSOR_TYPES)
    _check(ledger, "Ledger file", LEDGER_REQUIRED, "kind", LEDGER_KINDS)
    warnings = []
    absent = [c for c in PROCESSOR_OPTIONAL if c not in processor.columns]
    if absent:
        warnings.append(
            f"Processor file has no {' or '.join(absent)} column, so ledger fee entries "
            "can't be matched and will show as breaks."
        )
    for frame, name, side, column in (
        (processor, "Processor file", "processor", "type"),
        (ledger, "Ledger file", "ledger", "kind"),
    ):
        warning = _sign_warning(frame, name, side, column)
        if warning:
            warnings.append(warning)
    # The ledger booking a sale in another currency is an FX break the engine explains; the
    # processor settling in several currencies is a different set-up this version doesn't convert.
    currencies = sorted(set(processor["currency"].drop_nulls()))
    if len(currencies) > 1:
        warnings.append(
            f"The processor file settles in more than one currency ({', '.join(currencies)}). "
            "Records only match within a currency, and totals add amounts at face value "
            "without converting them."
        )
    return warnings


def _check_bank(bank: pl.DataFrame, processor_name: str) -> list[str]:
    """Raise InputError for a bank statement that can't be used; return warnings."""
    if bank.height == 0:
        raise InputError("Bank file has no rows.")
    if bank["line_id"].n_unique() != bank.height:
        raise InputError("Bank file has repeated line_id values; each row needs its own id.")
    names = bank["description"].cast(pl.String).fill_null("").str.to_lowercase()
    if not names.str.contains(processor_name.strip().lower(), literal=True).any():
        return [
            f"No line in the bank file names {processor_name}, so none is treated as a processor "
            "deposit and every payout will show as a missing deposit."
        ]
    return []


def prepare(
    processor: pl.DataFrame,
    ledger: pl.DataFrame,
    bank: pl.DataFrame | None = None,
    processor_name: str = DEFAULT_PROCESSOR_NAME,
) -> Prepared:
    """Clean the files and check them; raise InputError listing every problem found.

    The bank statement is optional: without one, the run is the two-way processor ↔ ledger match.
    """
    p_raw = processor.rename({c: c.strip() for c in processor.columns})
    g_raw = ledger.rename({c: c.strip() for c in ledger.columns})
    b_raw = bank.rename({c: c.strip() for c in bank.columns}) if bank is not None else None
    files = [(p_raw, "Processor file", PROCESSOR_REQUIRED), (g_raw, "Ledger file", LEDGER_REQUIRED)]
    if b_raw is not None:
        files.append((b_raw, "Bank file", BANK_REQUIRED))
    for frame, name, required in files:
        missing = [c for c in required if c not in frame.columns]
        if missing:
            raise InputError(f"{name} is missing column(s): {', '.join(missing)}.")
    p, g = clean(p_raw, "processor"), clean(g_raw, "ledger")
    b = clean(b_raw, "bank") if b_raw is not None else None
    issues = _quality_issues(p_raw, p, "Processor file", PROCESSOR_REQUIRED) + _quality_issues(
        g_raw, g, "Ledger file", LEDGER_REQUIRED
    )
    if b_raw is not None and b is not None:
        # A blank description is fine (it just won't name the processor); the rest must be there.
        issues += _quality_issues(b_raw, b, "Bank file", BANK_REQUIRED[:-1])
    if issues:
        raise InputError("Some values need fixing before matching:\n\n- " + "\n- ".join(issues))
    warnings = validate(p, g)
    if b is not None:
        warnings += _check_bank(b, processor_name)
    return Prepared(p, g, warnings, b)
