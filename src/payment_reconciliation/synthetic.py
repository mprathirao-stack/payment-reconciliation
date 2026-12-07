"""Seeded synthetic data: a processor export, a general-ledger extract, a bank statement, and
the planted breaks.

The generator first builds data that reconciles perfectly, then plants known breaks and records
each one in a truth table. Tests use the truth table to check the engine finds every break.

Conventions
- Amounts are computed in integer cents and written as dollars with two decimals.
- Both sides use the same sign: money into the processor balance is positive (charges), money
  out is negative (refunds, fees, payouts).
- Ledger kinds: ``sale`` (one per charge), ``refund`` (one per refund), ``fee`` (one per payout,
  the total fees of the charges in it) and ``cash`` (one per payout, the bank deposit).
- The bank statement is the business's account, so a payout arrives as a positive deposit. Its
  description names the processor (``CARDCO``) and, on most lines, the payout id; some banks cut the
  id off. It also has other activity (payroll, rent, a transfer) that has nothing to do with cards.
- The bank statement is generated last, so adding it left the processor and ledger data (and every
  number from v1) exactly as they were.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import polars as pl

from payment_reconciliation.bank import DEFAULT_PROCESSOR_NAME

BREAK_CAUSES: tuple[str, ...] = (
    "timing",
    "unbooked_fee",
    "duplicate",
    "missing_in_ledger",
    "missing_at_processor",
    "fx",
    "amount_mismatch",
    "deposit_missing",
    "deposit_mismatch",
    "unexpected_deposit",
)
BANK_CAUSES = ("deposit_missing", "deposit_mismatch", "unexpected_deposit")  # the bank leg
LEDGER_CAUSES = tuple(c for c in BREAK_CAUSES if c not in BANK_CAUSES)  # v1's processor ↔ ledger

PAYOUT_DELAY_DAYS = 2  # processor pays out a day's balance two days later (T+2)
BANK_DELAY_DAYS = 1  # the deposit posts to the ledger a day after the payout
EUR_TO_USD = 1.08  # fixed rate for planted FX breaks
PROCESSOR_NAME = DEFAULT_PROCESSOR_NAME  # how the (fictional) processor appears on bank lines
NO_REFERENCE_SHARE = 0.2  # share of deposits whose description has lost the payout id

PROCESSOR_COLUMNS = (
    "txn_id",
    "type",
    "created_on",
    "amount",
    "fee",
    "net",
    "currency",
    "presentment_amount",
    "presentment_currency",
    "reference",
    "payout_id",
)
LEDGER_COLUMNS = ("entry_id", "posted_on", "kind", "amount", "currency", "reference", "memo")
BANK_COLUMNS = ("line_id", "posted_on", "amount", "currency", "description")
TRUTH_COLUMNS = ("cause", "side", "record_id", "reference", "amount", "note")


@dataclass(frozen=True)
class SyntheticData:
    processor: pl.DataFrame
    ledger: pl.DataFrame
    bank: pl.DataFrame
    truth: pl.DataFrame


def _fee(amount_cents: int) -> int:
    """Card fee: 2.9% + 30 cents, rounded to the cent."""
    return round(amount_cents * 0.029) + 30


def _dollars(cents: int) -> float:
    return round(cents / 100, 2)


def generate(
    seed: int = 7,
    month_start: date = date(2026, 11, 1),
    n_charges: int = 300,
    refund_rate: float = 0.05,
    breaks_per_cause: int = 3,
) -> SyntheticData:
    """Build one month of processor and ledger data with planted breaks."""
    rng = random.Random(seed)
    days_in_month = 30

    # --- Clean processor data -------------------------------------------------------------
    charges: list[dict] = []
    for i in range(1, n_charges + 1):
        amount = rng.randint(500, 50_000)  # $5 to $500
        fee = _fee(amount)
        charges.append(
            {
                "txn_id": f"txn_{i:05d}",
                "type": "charge",
                "created_on": month_start + timedelta(days=rng.randrange(days_in_month)),
                "amount": amount,
                "fee": fee,
                "net": amount - fee,
                "currency": "USD",
                "presentment_amount": amount,
                "presentment_currency": "USD",
                "reference": f"ORD-{10_000 + i}",
            }
        )

    refunds: list[dict] = []
    for j, charge in enumerate(rng.sample(charges, round(n_charges * refund_rate)), start=1):
        amount = -charge["amount"] if rng.random() < 0.6 else -rng.randint(100, charge["amount"])
        refunds.append(
            {
                "txn_id": f"txn_r{j:04d}",
                "type": "refund",
                "created_on": charge["created_on"] + timedelta(days=rng.randint(1, 5)),
                "amount": amount,
                "fee": 0,  # card fees are not returned on refunds
                "net": amount,
                "currency": "USD",
                "presentment_amount": amount,
                "presentment_currency": "USD",
                "reference": charge["reference"],
            }
        )

    # One payout per day with activity, settling that day's charges and refunds.
    activity = sorted(charges + refunds, key=lambda t: (t["created_on"], t["txn_id"]))
    by_day: dict[date, list[dict]] = {}
    for txn in activity:
        by_day.setdefault(txn["created_on"], []).append(txn)

    payouts: list[dict] = []
    for k, (day, txns) in enumerate(sorted(by_day.items()), start=1):
        payout_id = f"po_{k:04d}"
        for txn in txns:
            txn["payout_id"] = payout_id
        total = -sum(t["net"] for t in txns)
        payouts.append(
            {
                "txn_id": f"txn_p{k:04d}",
                "type": "payout",
                "created_on": day + timedelta(days=PAYOUT_DELAY_DAYS),
                "amount": total,
                "fee": 0,
                "net": total,
                "currency": "USD",
                "presentment_amount": total,
                "presentment_currency": "USD",
                "reference": payout_id,
                "payout_id": payout_id,
                "fees": sum(t["fee"] for t in txns),
            }
        )

    # --- Clean ledger -------------------------------------------------------------------
    ledger: list[dict] = []

    def book(posted_on: date, kind: str, amount: int, reference: str, memo: str) -> dict:
        entry = {
            "entry_id": f"JE-{len(ledger) + 1:06d}",
            "posted_on": posted_on,
            "kind": kind,
            "amount": amount,
            "currency": "USD",
            "reference": reference,
            "memo": memo,
        }
        ledger.append(entry)
        return entry

    sale_entry: dict[str, dict] = {}  # charge txn_id -> its ledger entry
    for c in charges:
        posted = c["created_on"] + timedelta(days=rng.choice((0, 0, 0, 1)))
        sale_entry[c["txn_id"]] = book(posted, "sale", c["amount"], c["reference"], "Card sale")
    for r in refunds:
        book(r["created_on"], "refund", r["amount"], r["reference"], "Card refund")
    fee_entry: dict[str, dict] = {}  # payout_id -> its fee entry
    for p in payouts:
        posted = p["created_on"] + timedelta(days=BANK_DELAY_DAYS)
        book(posted, "cash", p["amount"], p["reference"], "Processor deposit")
        fee_entry[p["payout_id"]] = book(
            p["created_on"], "fee", -p["fees"], p["reference"], "Processing fees"
        )

    # --- Plant breaks -------------------------------------------------------------------
    truth: list[dict] = []

    def record(cause: str, side: str, record_id: str, reference: str, cents: int, note: str):
        truth.append(
            {
                "cause": cause,
                "side": side,
                "record_id": record_id,
                "reference": reference,
                "amount": cents,
                "note": note,
            }
        )

    # Each charge-level break gets its own charges, never a refunded one, so breaks don't overlap.
    refunded = {r["reference"] for r in refunds}
    candidates = [c for c in charges if c["reference"] not in refunded]
    picked = iter(rng.sample(candidates, breaks_per_cause * 5))
    drop_entries: set[str] = set()

    for _ in range(breaks_per_cause):
        c = next(picked)
        entry = sale_entry[c["txn_id"]]
        days = rng.randint(6, 10)
        entry["posted_on"] = c["created_on"] + timedelta(days=days)
        note = f"booked {days} days after the charge"
        record("timing", "ledger", entry["entry_id"], c["reference"], c["amount"], note)

    for _ in range(breaks_per_cause):
        c = next(picked)
        entry = sale_entry[c["txn_id"]]
        dup = book(entry["posted_on"], "sale", entry["amount"], entry["reference"], entry["memo"])
        note = f"second entry for {entry['entry_id']}"
        record("duplicate", "ledger", dup["entry_id"], c["reference"], c["amount"], note)

    for _ in range(breaks_per_cause):
        c = next(picked)
        drop_entries.add(sale_entry[c["txn_id"]]["entry_id"])
        note = "charge never booked in the ledger"
        record("missing_in_ledger", "processor", c["txn_id"], c["reference"], c["amount"], note)

    for _ in range(breaks_per_cause):
        c = next(picked)
        entry = sale_entry[c["txn_id"]]
        eur = round(c["amount"] / EUR_TO_USD)
        c["presentment_amount"] = eur
        c["presentment_currency"] = "EUR"
        entry["amount"] = eur
        entry["currency"] = "EUR"
        note = f"ledger booked EUR {_dollars(eur):.2f} instead of USD {_dollars(c['amount']):.2f}"
        record("fx", "ledger", entry["entry_id"], c["reference"], c["amount"], note)

    for _ in range(breaks_per_cause):
        c = next(picked)
        entry = sale_entry[c["txn_id"]]
        delta = rng.randint(100, 2_000)  # $1 to $20 off, never leaving a negative sale
        if c["amount"] > 2_100 and rng.random() < 0.5:
            delta = -delta
        entry["amount"] = c["amount"] + delta
        note = f"ledger amount off by {_dollars(delta):+.2f}"
        record("amount_mismatch", "ledger", entry["entry_id"], c["reference"], c["amount"], note)

    for p in rng.sample(payouts, breaks_per_cause):
        drop_entries.add(fee_entry[p["payout_id"]]["entry_id"])
        note = f"fees of {_dollars(p['fees']):.2f} for this payout never booked"
        record("unbooked_fee", "processor", p["txn_id"], p["reference"], -p["fees"], note)

    used_refs = {c["reference"] for c in charges}
    for n in range(breaks_per_cause):
        reference = f"ORD-{90_000 + n}"
        assert reference not in used_refs
        posted = month_start + timedelta(days=rng.randrange(days_in_month))
        amount = rng.randint(500, 50_000)
        entry = book(posted, "sale", amount, reference, "Card sale")
        note = "ledger sale with no processor charge"
        record("missing_at_processor", "ledger", entry["entry_id"], reference, amount, note)

    ledger = [e for e in ledger if e["entry_id"] not in drop_entries]

    # --- Bank statement (last, so the data above is the same as before it existed) ---------
    fee_break_payouts = {t["reference"] for t in truth if t["cause"] == "unbooked_fee"}
    eligible = [p for p in payouts if p["payout_id"] not in fee_break_payouts and p["amount"] < 0]
    bank_picks = iter(rng.sample(eligible, breaks_per_cause * 2))
    missing = {next(bank_picks)["payout_id"] for _ in range(breaks_per_cause)}
    short = {next(bank_picks)["payout_id"] for _ in range(breaks_per_cause)}

    deposits: list[dict] = []
    for p in payouts:
        if p["payout_id"] in missing:
            continue
        deposit = -p["amount"]  # money out of the processor is money into the bank
        posted = p["created_on"] + timedelta(days=BANK_DELAY_DAYS)
        keep_id = p["payout_id"] in short or rng.random() >= NO_REFERENCE_SHARE
        label = (
            f"{PROCESSOR_NAME} PAYOUT {p['payout_id']}" if keep_id else f"{PROCESSOR_NAME} PAYOUT"
        )
        if p["payout_id"] in short:
            bank_fee = rng.choice((1_500, 2_500))  # an incoming-transfer fee the bank took
            deposits.append(
                {
                    "posted_on": posted,
                    "amount": deposit - bank_fee,
                    "description": label,
                    "_planted": ("deposit_mismatch", p, bank_fee),
                }
            )
        else:
            deposits.append({"posted_on": posted, "amount": deposit, "description": label})

    payout_amounts = [-p["amount"] for p in payouts]
    for n in range(breaks_per_cause):
        while True:  # a reserve release no payout explains, not close to any payout's amount
            amount = rng.randint(20_000, 200_000)
            if all(abs(amount - a) > 1_000 for a in payout_amounts):
                break
        posted = month_start + timedelta(days=rng.randrange(days_in_month))
        deposits.append(
            {
                "posted_on": posted,
                "amount": amount,
                "description": f"{PROCESSOR_NAME} RESERVE RELEASE RSV-{n + 1:04d}",
                "_planted": ("unexpected_deposit", None, f"RSV-{n + 1:04d}"),
            }
        )

    # Ordinary account activity, out of scope for a card reconciliation.
    for day, amount, description in (
        (1, -1_850_000, "RENT NOVEMBER OFFICE LEASE"),
        (6, 500_000, "TRANSFER FROM SAVINGS"),
        (14, -2_410_000, "PAYROLL ACH"),
        (28, -2_395_000, "PAYROLL ACH"),
        (29, 1_234, "INTEREST PAID"),
    ):
        deposits.append(
            {
                "posted_on": month_start + timedelta(days=day),
                "amount": amount,
                "description": description,
            }
        )

    deposits.sort(key=lambda d: (d["posted_on"], d["description"], d["amount"]))
    for i, d in enumerate(deposits, start=1):
        d["line_id"] = f"BNK-{i:05d}"
        d["currency"] = "USD"
        planted = d.pop("_planted", None)
        if planted is None:
            continue
        cause, p, extra = planted
        if cause == "deposit_mismatch":
            note = f"bank took a {_dollars(extra):.2f} fee from payout {p['payout_id']}"
            record(cause, "bank", d["line_id"], p["payout_id"], -p["amount"], note)
        else:
            note = "reserve release with no payout behind it"
            record(cause, "bank", d["line_id"], extra, d["amount"], note)
    for p in payouts:
        if p["payout_id"] in missing:
            note = f"payout {p['payout_id']} never arrived at the bank"
            record("deposit_missing", "processor", p["txn_id"], p["payout_id"], -p["amount"], note)

    # --- Frames -------------------------------------------------------------------------
    money = ("amount", "fee", "net", "presentment_amount")
    processor_rows = [
        {col: (_dollars(t[col]) if col in money else t[col]) for col in PROCESSOR_COLUMNS}
        for t in sorted(charges + refunds + payouts, key=lambda t: (t["created_on"], t["txn_id"]))
    ]
    ledger_rows = [
        {col: (_dollars(e[col]) if col == "amount" else e[col]) for col in LEDGER_COLUMNS}
        for e in sorted(ledger, key=lambda e: (e["posted_on"], e["entry_id"]))
    ]
    bank_rows = [
        {col: (_dollars(d[col]) if col == "amount" else d[col]) for col in BANK_COLUMNS}
        for d in deposits
    ]
    truth_rows = [{**t, "amount": _dollars(t["amount"])} for t in truth]

    return SyntheticData(
        processor=pl.DataFrame(processor_rows),
        ledger=pl.DataFrame(ledger_rows),
        bank=pl.DataFrame(bank_rows),
        truth=pl.DataFrame(truth_rows).sort("cause", "record_id"),
    )


def write(data: SyntheticData, out_dir: Path) -> list[Path]:
    """Write processor.csv, ledger.csv, bank.csv and truth.csv to ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, frame in (
        ("processor", data.processor),
        ("ledger", data.ledger),
        ("bank", data.bank),
        ("truth", data.truth),
    ):
        path = out_dir / f"{name}.csv"
        frame.write_csv(path, float_precision=2)
        paths.append(path)
    return paths


@dataclass(frozen=True)
class TruthCheck:
    """How a run's breaks compare with the planted ones."""

    planted: int
    found: int  # planted breaks flagged with the planted cause
    auto_matched: list[str]  # causes of planted breaks the matcher paired up instead
    mislabelled: list[str]  # causes of planted breaks flagged with another cause
    extra_issues: int  # issues that don't involve any planted record (false alarms)


def check_against_truth(breaks: pl.DataFrame, truth: pl.DataFrame) -> TruthCheck:
    """Score a run against the answer key."""
    from payment_reconciliation.breaks import is_issue  # breaks imports nothing from here

    # A payout can have a break on each leg (ledger and bank), so a record can carry two causes.
    found: dict[tuple[str, str], set[str]] = {}
    for r in breaks.iter_rows(named=True):
        found.setdefault((r["side"], r["record_id"]), set()).add(r["cause"])
    auto_matched, mislabelled = [], []
    for t in truth.iter_rows(named=True):
        causes = found.get((t["side"], t["record_id"]), set())
        if not causes:
            auto_matched.append(t["cause"])
        elif t["cause"] not in causes:
            mislabelled.append(t["cause"])
    # An issue is planted if it, or the other side of it, is in the answer key with that cause.
    # (Ids alone are not enough: a payout's cash and its fee total share an id.) The other side of
    # a processor record is the bank on the bank leg (kind ``deposit``), the ledger otherwise.
    planted = {(t["side"], t["record_id"], t["cause"]) for t in truth.iter_rows(named=True)}

    def other_side(issue: dict) -> str:
        if issue["side"] != "processor":
            return "processor"
        return "bank" if issue["kind"] == "deposit" else "ledger"

    extra = sum(
        (i["side"], i["record_id"], i["cause"]) not in planted
        and (other_side(i), i["counterpart_id"], i["cause"]) not in planted
        for i in breaks.filter(is_issue(breaks)).iter_rows(named=True)
    )
    return TruthCheck(
        planted=truth.height,
        found=truth.height - len(auto_matched) - len(mislabelled),
        auto_matched=sorted(set(auto_matched)),
        mislabelled=sorted(set(mislabelled)),
        extra_issues=extra,
    )
