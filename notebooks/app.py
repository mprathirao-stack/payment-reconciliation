import marimo

__generated_with = "0.26.0"
app = marimo.App(width="medium")


@app.cell
def _():
    import duckdb
    import marimo as mo
    import polars as pl

    return duckdb, mo, pl


@app.cell
def _(duckdb, mo, pl):
    charges = pl.DataFrame({"amount": [10.00, 2.50, 7.25]})
    con = duckdb.connect()
    con.register("charges", charges)
    total = con.execute("select sum(amount) from charges").fetchone()[0]
    mo.md(
        f"Polars {pl.__version__} and DuckDB {duckdb.__version__} loaded. "
        f"Check total: **{total}** (expected 19.75)."
    )
    return


if __name__ == "__main__":
    app.run()
