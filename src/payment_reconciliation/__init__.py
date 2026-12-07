"""Payment reconciliation: processor export vs general ledger."""

import argparse
import sys
from pathlib import Path

import duckdb
import polars as pl

from payment_reconciliation import synthetic
from payment_reconciliation.audit import audit_trail
from payment_reconciliation.inputs import InputError, prepare, read_csv_bytes
from payment_reconciliation.matching import Settings
from payment_reconciliation.money import format_money, run_currency
from payment_reconciliation.reconcile import reconcile
from payment_reconciliation.scorecard import scorecard


def engine_versions() -> dict[str, str]:
    """Return the versions of the data libraries the engine depends on."""
    return {"polars": pl.__version__, "duckdb": duckdb.__version__}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="payment-reconciliation")
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser(
        "generate", help="write synthetic processor, ledger, bank and truth CSVs"
    )
    gen.add_argument("--seed", type=int, default=7)
    gen.add_argument("--charges", type=int, default=300)
    gen.add_argument("--out", type=Path, default=Path("data/sample"))
    rec = commands.add_parser(
        "reconcile",
        help="match the processor and ledger CSVs (and a bank CSV); print the scorecard",
    )
    rec.add_argument("--processor", type=Path, default=Path("data/sample/processor.csv"))
    rec.add_argument("--ledger", type=Path, default=Path("data/sample/ledger.csv"))
    rec.add_argument("--bank", type=Path, help="bank statement CSV, for the three-way match")
    rec.add_argument("--days", type=int, default=3, help="date window in days")
    rec.add_argument("--cents", type=int, default=1, help="amount tolerance in cents")
    rec.add_argument("--audit", type=Path, help="also write the audit trail to this CSV")
    commands.add_parser("versions", help="print library versions")
    args = parser.parse_args(argv)

    if args.command == "generate":
        data = synthetic.generate(seed=args.seed, n_charges=args.charges)
        for path in synthetic.write(data, args.out):
            print(path)
    elif args.command == "reconcile":
        _reconcile(args)
    else:
        for name, version in engine_versions().items():
            print(f"{name} {version}")


def _reconcile(args: argparse.Namespace) -> None:
    try:
        files = prepare(
            read_csv_bytes(args.processor.read_bytes(), args.processor.name),
            read_csv_bytes(args.ledger.read_bytes(), args.ledger.name),
            read_csv_bytes(args.bank.read_bytes(), args.bank.name) if args.bank else None,
        )
    except (InputError, OSError) as error:
        sys.exit(f"Can't reconcile: {error}")
    for warning in files.warnings:
        print(f"Warning: {warning}")
    result = reconcile(files.processor, files.ledger, Settings(args.days, args.cents), files.bank)
    audit = audit_trail(result)
    card = scorecard(audit)
    head = card.headline.row(0, named=True)
    money = format_money(head["open_issue_cents"], run_currency(files.processor["currency"]))
    print(f"As of {card.as_of}: {head['match_rate_pct']}% of records matched")
    print(
        f"{head['open_issues']} open issue{'' if head['open_issues'] == 1 else 's'} worth "
        f"{money}; oldest {head['oldest_issue_days']} days\n"
    )
    with pl.Config(tbl_hide_dataframe_shape=True, tbl_hide_column_data_types=True):
        print(card.summary, card.by_cause, card.aging, card.cash_proof, sep="\n\n")
    if args.audit:
        audit.write_csv(args.audit)
        print(f"\nAudit trail: {args.audit} ({audit.height} rows)")
