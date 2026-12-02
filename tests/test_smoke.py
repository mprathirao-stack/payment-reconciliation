import duckdb
import polars as pl

from payment_reconciliation import engine_versions


def test_engine_versions_lists_both_libraries() -> None:
    assert set(engine_versions()) == {"polars", "duckdb"}


def test_duckdb_can_query_a_polars_frame() -> None:
    charges = pl.DataFrame({"amount": [10.00, 2.50, 7.25]})
    con = duckdb.connect()
    con.register("charges", charges)
    total = con.execute("select sum(amount) from charges").fetchone()
    assert total == (19.75,)
