"""The controls scorecard, written in SQL and run by DuckDB over the audit trail.

Values are absolute amounts in cents: refunds and payouts are money out, but they are still
volume a controller needs reconciled. The ledger side can include entries booked in another
currency (the FX breaks); those are summed at face value and are always breaks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import duckdb
import polars as pl

# Per side: how many records and how much value matched, and what is left over.
SUMMARY_SQL = """
select
    side,
    count(*)                                                        as records,
    count(*) filter (where outcome = 'matched')                     as matched,
    count(*) filter (where outcome = 'break')                       as breaks,
    round(100.0 * count(*) filter (where outcome = 'matched') / count(*), 1)::double
                                                                    as match_rate_pct,
    sum(abs(amount_cents))::bigint                                  as total_cents,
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
    round(100.0 * count(*) filter (where outcome = 'matched') / count(*), 1)::double
                                                                  as match_rate_pct,
    count(*) filter (where primary_break)                         as open_issues,
    coalesce(sum(abs(amount_cents)) filter (where primary_break), 0)::bigint
                                                                  as open_issue_cents,
    max(datediff('day', date, $as_of::date)) filter (where primary_break)
                                                                  as oldest_issue_days
from audit
"""


@dataclass(frozen=True)
class Scorecard:
    as_of: date
    headline: pl.DataFrame
    summary: pl.DataFrame
    by_cause: pl.DataFrame
    aging: pl.DataFrame


def scorecard(audit: pl.DataFrame, as_of: date | None = None) -> Scorecard:
    """Run the scorecard queries. ``as_of`` defaults to the latest date in the data."""
    if as_of is None:
        latest = audit["date"].max()
        as_of = latest if isinstance(latest, date) else date.today()
    con = duckdb.connect()
    con.register("audit", audit)

    def run(sql: str) -> pl.DataFrame:
        params = {"as_of": as_of} if "$as_of" in sql else None
        # fetchall + description work the same in DuckDB 1.x (browser) and 2.x (local);
        # DuckDB 2 dropped the connection's .pl() shortcut.
        cursor = con.execute(sql, params)
        rows = cursor.fetchall()
        columns = [d[0] for d in cursor.description]
        return pl.DataFrame(rows, schema=columns, orient="row")

    try:
        return Scorecard(
            as_of=as_of,
            headline=run(HEADLINE_SQL),
            summary=run(SUMMARY_SQL),
            by_cause=run(BY_CAUSE_SQL),
            aging=run(AGING_SQL),
        )
    finally:
        con.close()
