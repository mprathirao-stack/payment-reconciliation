"""Payment reconciliation: processor export vs general ledger."""

import argparse
from pathlib import Path

import duckdb
import polars as pl

from payment_reconciliation import synthetic


def engine_versions() -> dict[str, str]:
    """Return the versions of the data libraries the engine depends on."""
    return {"polars": pl.__version__, "duckdb": duckdb.__version__}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="payment-reconciliation")
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("generate", help="write synthetic processor, ledger and truth CSVs")
    gen.add_argument("--seed", type=int, default=7)
    gen.add_argument("--charges", type=int, default=300)
    gen.add_argument("--out", type=Path, default=Path("data/sample"))
    commands.add_parser("versions", help="print library versions")
    args = parser.parse_args(argv)

    if args.command == "generate":
        data = synthetic.generate(seed=args.seed, n_charges=args.charges)
        for path in synthetic.write(data, args.out):
            print(path)
    else:
        for name, version in engine_versions().items():
            print(f"{name} {version}")
