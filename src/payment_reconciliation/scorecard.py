"""The controls scorecard, written in SQL and run by DuckDB over the audit trail.

Values are absolute amounts in cents: refunds and payouts are money out, but they are still
volume a controller needs reconciled. The ledger side can include entries booked in another
currency (the FX breaks); those are summed at face value and are always breaks.

Bank lines set aside as other account activity (``outcome = 'excluded'``) are counted on their own
and left out of match rates: they were never part of the card reconciliation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import duckdb
import polars as pl
import pyarrow as pa

from payment_reconciliation.audit import AUDIT_COLUMNS

# Column types for the table DuckDB reads (see _as_arrow).
_ARROW_TYPES = {
    "date": pa.date32(),
    "amount_cents": pa.int64(),
    "primary_break": pa.bool_(),
    "date_window_days": pa.int64(),
    "amount_tolerance_cents": pa.int64(),
}
AUDIT_ARROW_SCHEMA = pa.schema([(c, _ARROW_TYPES.get(c, pa.string())) for c in AUDIT_COLUMNS])

# Per side: how many records and how much value matched, and what is left over.
SUMMARY_SQL = """
select
    side,
    count(*) filter (where outcome <> 'excluded')                   as records,
    count(*) filter (where outcome = 'matched')                     as matched,
    count(*) filter (where outcome = 'break')                       as breaks,
    count(*) filter (where outcome = 'excluded')                    as set_aside,
    round(100.0 * count(*) filter (where outcome = 'matched')
          / count(*) filter (where outcome <> 'excluded'), 1)::double
                                                                    as match_rate_pct,
    coalesce(sum(abs(amount_cents)) filter (where outcome <> 'excluded'), 0)::bigint
                                                                    as total_cents,
    coalesce(sum(abs(amount_cents)) filter (where outcome = 'matched'), 0)::bigint
                                                                    as matched_cents,
    coalesce(sum(abs(amount_cents)) filter (where outcome = 'break'), 0)::bigint
                                                                    as unreconciled_cents
from audit
group by side
order by side
"""

# Open issues by likely cause, each counted once (see audit.primary_break).
BY_CAUSE_SQL = """
select
    cause,
    count(*)                         as issues,
    sum(abs(amount_cents))::bigint   as value_cents
from audit
where primary_break
group by cause
order by value_cents desc, cause
"""

# Open issues by age on the as-of date: the older a break, the harder it is to clear.
AGING_SQL = """
with aged as (
    select amount_cents, datediff('day', date, $as_of::date) as age_days
    from audit
    where primary_break
)
select
    case
        when age_days <= 3  then '0-3 days'
        when age_days <= 7  then '4-7 days'
        when age_days <= 14 then '8-14 days'
        when age_days <= 30 then '15-30 days'
        else 'over 30 days'
    end                              as age_bucket,
    count(*)                         as issues,
    sum(abs(amount_cents))::bigint   as value_cents,
    max(age_days)                    as oldest_days
from aged
group by age_bucket
order by min(age_days)
"""

# The headline a controller reads first.
HEADLINE_SQL = """
select
    round(100.0 * count(*) filter (where outcome = 'matched')
          / count(*) filter (where outcome <> 'excluded'), 1)::double
                                                                  as match_rate_pct,
    count(*) filter (where primary_break)                         as open_issues,
    coalesce(sum(abs(amount_cents)) filter (where primary_break), 0)::bigint
                                                                  as open_issue_cents,
    max(datediff('day', date, $as_of::date)) filter (where primary_break)
                                                                  as oldest_issue_days
from audit
"""


# The cash proof: the same money seen three ways. Payouts the processor sent, cash the ledger
# booked, deposits the bank received, each total compared with the payouts. A difference is what
# the breaks on that leg add up to. The bank row only appears when there is a bank statement.
CASH_PROOF_SQL = """
with totals as (
    select 1 as step, 'Processor payouts' as source, coalesce(sum(-amount_cents), 0) as total_cents
    from audit where side = 'processor' and kind = 'cash'
    union all
    select 2, 'Ledger cash', coalesce(sum(-amount_cents), 0)
    from audit where side = 'ledger' and kind = 'cash'
    union all
    select 3, 'Bank deposits', coalesce(sum(amount_cents), 0)
    from audit where side = 'bank' and kind = 'deposit'
    having count(*) > 0
)
select
    source,
    total_cents::bigint                                                         as total_cents,
    (total_cents - first_value(total_cents) over (order by step))::bigint       as vs_payouts_cents
from totals
order by step
"""


# DuckDB column types as Polars types, so a query with no rows (nothing left to clear) still
# returns typed columns instead of ones Polars can't do arithmetic or text replacement on.
_POLARS_TYPES: dict[str, type[pl.DataType]] = {
    "VARCHAR": pl.String,
    "BIGINT": pl.Int64,
    "INTEGER": pl.Int64,
    "HUGEINT": pl.Int64,
    "DOUBLE": pl.Float64,
    "BOOLEAN": pl.Boolean,
    "DATE": pl.Date,
}


def _as_arrow(audit: pl.DataFrame) -> pa.Table:
    """The audit trail as an Arrow table built from plain Python values.

    DuckDB reads Arrow. Polars' own Arrow export crashes ("capacity overflow") on text columns in
    the browser's 32-bit WebAssembly build, so the table is rebuilt from Python lists with a fixed
    schema instead. It costs a little speed and works the same locally and in the browser.
    """
    return pa.table(audit.select(AUDIT_COLUMNS).to_dict(as_series=False), schema=AUDIT_ARROW_SCHEMA)


@dataclass(frozen=True)
class Scorecard:
    as_of: date
    headline: pl.DataFrame
    summary: pl.DataFrame
    by_cause: pl.DataFrame
    aging: pl.DataFrame
    cash_proof: pl.DataFrame


def scorecard(audit: pl.DataFrame, as_of: date | None = None) -> Scorecard:
    """Run the scorecard queries. ``as_of`` defaults to the latest date in the data."""
    if as_of is None:
        latest = audit["date"].max()
        as_of = latest if isinstance(latest, date) else date.today()
    con = duckdb.connect()
    con.register("audit", _as_arrow(audit))

    def run(sql: str) -> pl.DataFrame:
        params = {"as_of": as_of} if "$as_of" in sql else None
        # fetchall + description work the same in DuckDB 1.x (browser) and 2.x (local);
        # DuckDB 2 dropped the connection's .pl() shortcut.
        cursor = con.execute(sql, params)
        rows = cursor.fetchall()
        schema = {d[0]: _POLARS_TYPES.get(str(d[1]), pl.String) for d in cursor.description}
        return pl.DataFrame(rows, schema=schema, orient="row")

    try:
        return Scorecard(
            as_of=as_of,
            headline=run(HEADLINE_SQL),
            summary=run(SUMMARY_SQL),
            by_cause=run(BY_CAUSE_SQL),
            aging=run(AGING_SQL),
            cash_proof=run(CASH_PROOF_SQL),
        )
    finally:
        con.close()
