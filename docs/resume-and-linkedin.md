# Résumé and LinkedIn text

Every number below comes from this repository's tests and the synthetic sample. None are claims
about a real company's books.

## Résumé bullet

**Short (one line):**
> Built an open-source three-way payment reconciliation engine (Python, Polars, DuckDB SQL) that
> matches processor exports to the general ledger and the bank statement, explains every break and
> keeps a per-record audit trail; it finds all 120 planted mistakes across four test months, with 149
> automated tests in CI.

**Longer (projects section):**
> **Payment Reconciliation** (open source, Python · Polars · DuckDB · marimo)
> - Designed rules-based matching in three passes (exact, tolerance-based, many-to-one payout fee
>   rollup) so every match is explainable to an auditor; matched 94.9% of records on a synthetic month.
> - Built break classification for 10 causes (timing, FX, amount mismatch, duplicate, missing on
>   either side, unbooked fee, and three bank-side causes) with a plain-English explanation per
>   break; 120 of 120 planted mistakes found with the right cause, no false alarms.
> - Added the bank statement as a third source: payouts matched to deposits by payout id, or by
>   amount when the bank drops the id, with a SQL cash proof (payouts vs ledger cash vs deposits).
> - Wrote the controls scorecard in SQL (match rate, tie-out, issues by cause and age) over a
>   one-row-per-record audit trail; shipped it as an in-browser app, with CI testing both the current
>   library versions and the older ones the browser uses.
> - Added month-end close support: open breaks carry from run to run with their owner, notes and
>   days open, and a one-file close pack (with SHA-256 fingerprints of the inputs) for reviewer sign-off.

## LinkedIn "Featured" blurb

> **Payment Reconciliation: a three-way match of processor, ledger and bank**
> Month-end close slows down when card payouts, fees and refunds don't line up with the ledger, or
> the cash doesn't line up with the bank. I built an engine that matches all three automatically,
> labels every remaining difference with a likely cause ("ledger booked EUR 105.99; the processor settled USD 114.47"), and keeps an audit trail of
> every decision. On synthetic test data it finds all 120 planted mistakes with the right cause. It
> runs in the browser, so you can try it with your own CSVs. Python, Polars, DuckDB SQL, marimo.

## Talk track (2 minutes)

1. **Problem:** processor and ledger never match one to one: settlement lag, netted fees,
   refunds, plus human mistakes. Unexplained differences slow the close, and auditors want
   evidence of how each one was cleared.
2. **Decision 1, rules not ML:** every match has to be defensible, so three ordered passes with
   named rules, and the closest candidate wins so duplicates surface instead of being absorbed.
3. **Decision 2, tolerances as settings:** loosening them raises the match rate but can hide real
   mistakes; the app shows that live.
4. **Decision 3, synthetic data with an answer key:** I can't use real payment data, and planting
   known mistakes let me measure detection exactly: 120 of 120 found, tested on every commit.
5. **What surprised me:** the browser demo runs older, 32-bit builds of the data libraries; one
   crashed on text columns. I isolated it with small browser probes and changed how data is handed
   to DuckDB, and CI now tests both versions.
