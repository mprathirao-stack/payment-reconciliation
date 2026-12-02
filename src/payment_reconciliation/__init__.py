"""Payment reconciliation: processor export vs general ledger."""

import duckdb
import polars as pl


def engine_versions() -> dict[str, str]:
    """Return the versions of the data libraries the engine depends on."""
    return {"polars": pl.__version__, "duckdb": duckdb.__version__}


def main() -> None:
    for name, version in engine_versions().items():
        print(f"{name} {version}")
