# Payment Reconciliation

[![CI](https://github.com/mprathirao-stack/payment-reconciliation/actions/workflows/ci.yml/badge.svg)](https://github.com/mprathirao-stack/payment-reconciliation/actions/workflows/ci.yml)
![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

Matches a payment processor's export against the general ledger and the bank statement (a
three-way match), explains every break with a likely cause, and keeps an audit trail of every
decision. Built for finance operations, payments and accounting teams who reconcile card
activity at month-end close.

![The app on the synthetic sample month: 94.9% of records matched, 30 open issues, all 30 planted mistakes found, and the buttons to download the work list and the close pack for sign-off](docs/img/app.png)

**Try it live at [recon.mprathi.com](https://recon.mprathi.com)**, or run it locally in 60 seconds with the commands [below](#run-it-in-60-seconds). The
static build (`scripts/build-site.sh`) runs entirely in the browser, with no server: uploaded files
never leave the page. To try your own data, download the CSV templates from the app's upload
panel (the bank statement is optional); every upload is checked first, and problems are listed with their line numbers.

## Why I built this

The processor (Stripe, Adyen and the like) and the general ledger never line up one to one.
Payouts land days after the sale, fees are netted out of deposits and booked as one lump per
payout, refunds cross periods, and some entries are duplicated, mistyped or never booked. Then the
cash has to actually reach the bank: deposits arrive late, short by a bank fee, without the payout
id, or not at all. Every unexplained difference slows the close, and auditors want to see how
each item was cleared.

This project is the core of that workflow: match what can be matched automatically, explain what
can't so an analyst knows where to look first, and keep the evidence. It speaks to **technical
program and product roles in payments, fintech, banking and finance-data platforms**: matching
logic, data quality, controls, and audit traceability.

## What I decided

| Decision | Why | Trade-off |
|---|---|---|
| **Rules in ordered passes, not ML** (exact → tolerant → fee rollup) | Every match has to be defensible to an auditor; "the model scored it 0.93" isn't. | Fuzzy cases a model might catch become breaks for a person to clear. A missed match costs review time; a wrong match would hide a mistake. |
| **Tolerances are settings** (date window, amount tolerance) | Businesses accept different limits, and the app should show the effect of each choice. | Loose settings auto-match real mistakes; the app shows this live: at a 10-day window, the sample's three bookings made 8 to 9 days late get "matched" and stop being flagged. |
| **The bank as a third leg, optional** (payout → ledger cash, payout → bank deposit) | Shows that the cash reached the bank as well as being booked; deposits match by payout id, or by amount when the bank dropped the id. | Lines that don't name the processor (rent, payroll) are set aside rather than matched, so a deposit described some other way is set aside too. |
| **Synthetic data with planted breaks** | Real payment data is confidential. Planting known mistakes means tests can measure detection exactly. | Real data is messier, so the app also accepts your own CSVs. |
| **Polars for matching, SQL (DuckDB) for the scorecard** | Polars keeps the matching logic readable; controls are written as SQL because that's how finance-data teams express them. | Two libraries instead of one. |
| **Open breaks carry over between runs** (keyed on side, kind and record id) | A break open since last close is the same piece of work: it keeps its first-flagged date, owner and notes, and the report says how long it has been open and what cleared since. | The history lives in the work list file the team hands back, not a database, so it is only as complete as the file they keep. |
| **A close pack in Markdown, with file fingerprints** | One file a reviewer can read and sign: the scorecard, every open issue, and a SHA-256 of each input so anyone can check later that the evidence matches the data. | Markdown, not a styled PDF: it pastes into a ticket and diffs cleanly; print it for a binder. |
| **Runs in the browser** (marimo exported to WebAssembly) | A free, zero-maintenance demo, and uploaded files stay on the visitor's machine. | The browser runs older Polars/DuckDB, so CI tests every change on both sets of versions. |

The full log, including the browser-specific bugs found and worked around, is in
[`docs/decisions.md`](docs/decisions.md).

## Results (synthetic data)

- **Every planted mistake found with the right cause:** 120 of 120 across four generated months
  (30 per month, 3 of each of 10 kinds, across processor, ledger and bank), with no false
  alarms. Checked by a test on every commit.
- **On the sample month:** 362 of 377 records matched between processor and ledger (227 exact,
  107 within tolerance, 28 payout fee totals rolled up). 25 of 31 payouts matched to a bank
  deposit (15 by payout id, 10 by amount where the bank dropped the id). **94.9%** of all records
  matched; **30 open issues** remain, each with an explanation such as *"The bank received
  USD 3,343.77 for payout po_0005 of USD 3,358.77: -15.00."*
- **Cash proof:** payouts $69,920.95, ledger cash $69,920.95, bank deposits $65,348.78. The
  $4,572.17 gap is exactly the planted bank mistakes (missing payouts and bank fees, less the
  unexpected deposits).
- **Audit trail:** one row for each of the 821 records and statement lines, with the rule or
  cause, the counterpart, the reason and the settings used; 5 non-card bank lines are set aside
  with a reason. The scorecard ties out to the cent on every side.
- **Compared with a run two weeks earlier** (the same sample month as it stood on Nov 24):
  26 issues still open, now 14 days old with their owners kept, 4 new, and 4 cleared because the
  late records arrived.
- **Quality:** 149 automated tests; lint, format and type checks; CI runs them on the current
  library versions and on the versions the browser demo uses.

All numbers come from made-up data. They show the engine works, not how a real company's books look.

## Run it in 60 seconds

Needs [uv](https://docs.astral.sh/uv/). It installs the right Python and everything else.

```bash
git clone https://github.com/mprathirao-stack/payment-reconciliation && cd payment-reconciliation
uv run payment-reconciliation reconcile --bank data/sample/bank.csv --audit audit.csv  # scorecard + audit trail
uv run payment-reconciliation reconcile --bank data/sample/bank.csv \
  --work-list breaks.csv --pack close-pack.md      # work list + close pack for sign-off
uv run marimo run notebooks/app.py                         # the app, in your browser
```

More commands:

```bash
uv run pytest                                      # tests
scripts/test-browser-versions.sh                   # the same tests on the browser's versions
uv run payment-reconciliation generate --seed 42   # a new synthetic month in data/sample/
scripts/build-site.sh                              # the static in-browser demo, in site/
cf deploy site                                     # publish site/ (Cloudflare's cf CLI; cloudflare.config.ts)
```

**Tech stack:** Python · Polars · DuckDB (SQL) · pyarrow · marimo (WebAssembly) · pytest · uv · ruff · ty · GitHub Actions

## How it works

```mermaid
flowchart LR
    P[Processor export<br/>charges, refunds, payouts] --> N[Normalize both sides<br/>+ sum fees per payout]
    L[Ledger extract<br/>sales, refunds, fees, cash] --> N
    N --> M[Match one to one<br/>exact → tolerant → fee rollup]
    K[Bank statement<br/>optional] --> D[Payouts ↔ deposits<br/>by payout id → by amount]
    N --> D
    M --> B[Explain leftovers<br/>likely cause per break]
    D --> B
    M --> A[Audit trail<br/>one row per record]
    D --> A
    B --> A
    A --> S[Scorecard in SQL<br/>match rate, issues by cause and age]
```

1. **Line up both sides.** Processor records and ledger entries are put in the same shape:
   kind, date, amount in cents, currency, reference. The processor reports a fee on every charge,
   but the ledger books one fee entry per payout, so the processor's fees are summed per payout.
2. **Match in passes, one to one.** *Exact*: same kind, reference, currency, amount and day.
   *Tolerant*: the same within the date window and amount tolerance. *Rollup*: a payout's
   summed fees against the ledger fee entry (many to one). When a record has several candidates,
   the closest wins, so a duplicated entry is left over rather than matched twice.
3. **Explain what's left.** Each leftover gets a likely cause: timing, FX, amount mismatch,
   duplicate, missing in the ledger, missing at the processor, or unbooked fee. A two-sided
   break (say, booked late) flags both records and links them, but counts as one issue.
4. **Follow the cash to the bank** (when a bank statement is given). Lines naming the
   processor are its deposits; the rest (rent, payroll) are set aside. A deposit naming its
   payout id matches by that id; one whose id the bank cut off matches on amount within the
   date window. Leftovers become *deposit missing*, *deposit amount differs*, *unexpected
   deposit* or *timing*.
5. **Keep the evidence and report.** The audit trail records every decision. The scorecard is
   five SQL queries over it: headline, per-side tie-out, issues by cause, issue ageing, and a
   cash proof (payouts vs ledger cash vs bank deposits).
   The breaks also download as a **work list**: one row per issue, largest first, with blank
   owner, status and resolution columns, so a team can share out and clear the breaks today.
6. **Carry the work forward.** Give the next run last run's work list (`--previous`, or upload
   it in the app) and every issue still open keeps its first-flagged date, owner, status and
   notes, with how many days and runs it has been open. Issues no longer open are listed as
   cleared. The sample compares itself with the same month two weeks earlier.
7. **Hand over a close pack.** One Markdown file for sign-off: the summary, each input file's
   row count and SHA-256, the settings, the cash proof, issues by cause and age, every open
   issue with its age and owner, what cleared since the last run, and lines for the preparer
   and reviewer to sign.

### Code map

| File | What it does |
|---|---|
| [`synthetic.py`](src/payment_reconciliation/synthetic.py) | Seeded month of processor and ledger data, then plants known breaks and records them in `truth.csv` |
| [`matching.py`](src/payment_reconciliation/matching.py) | Normalizes both sides; the three matching rules |
| [`breaks.py`](src/payment_reconciliation/breaks.py) | Gives each leftover a cause and an explanation |
| [`bank.py`](src/payment_reconciliation/bank.py) | The bank leg: payouts against bank deposits, and a cause for each leftover |
| [`audit.py`](src/payment_reconciliation/audit.py) | The audit trail |
| [`scorecard.py`](src/payment_reconciliation/scorecard.py) | The controls scorecard, in SQL |
| [`carryover.py`](src/payment_reconciliation/carryover.py) | Carries open issues and the team's notes from last run's work list; what cleared since |
| [`evidence.py`](src/payment_reconciliation/evidence.py) | The close pack: one Markdown file for review and sign-off, with input fingerprints |
| [`inputs.py`](src/payment_reconciliation/inputs.py) | Reads uploaded CSVs as text, cleans them, and lists every value it can't read, by line; the CSV templates |
| [`notebooks/app.py`](notebooks/app.py) | The marimo app |

### Data model

| Processor export | Ledger extract | Bank statement (optional) |
|---|---|---|
| `txn_id`, `type` (charge, refund, payout), `created_on`, `amount`, `fee`, `net`, `currency`, `reference` (order or payout id), `payout_id` | `entry_id`, `posted_on`, `kind` (sale, refund, fee, cash), `amount`, `currency`, `reference`, `memo` | `line_id`, `posted_on`, `amount` (deposits positive), `currency`, `description` |

Amounts are signed the same way on both sides: money into the processor balance is positive,
money out (refunds, fees, payouts) negative; the app warns when most money-out rows are positive
(a debit/credit export). Money is shown in the processor's currency ($ for USD, otherwise the
code, such as EUR); a processor file in several currencies is shown at face value, labelled as
mixed. `fee` and `payout_id` are optional; without them ledger fee entries
can't be matched and show as breaks. Dates are `YYYY-MM-DD`; a time and time zone after the date
are ignored, so each record keeps the calendar date written in the file. Amounts may carry a `$`
and thousands commas.

## What's next

The full plan is in [`docs/roadmap.md`](docs/roadmap.md).

- Multi-currency with daily FX rates, so FX breaks can be explained down to the rate used.
- A break workflow in the app: assign, comment, clear with a reason, and sign off (for now the
  downloadable work list carries owner, status and resolution columns).
- Suggested matches from a model, shown next to the rules but never applied automatically.

## What I'd do differently

- **Check the browser early, with realistic data.** A one-line smoke test passed in the browser on
  day one; the crash only showed up once text columns went through the full pipeline. Next time
  the first browser check would run a realistic slice of the real workflow.
- **Pick ids with matching in mind.** A payout's cash and its fee total share an id, which caused
  a bug where one quietly hid the other. A test now covers it, but separate ids would have been
  simpler.

Project docs: [one-pager](docs/prd.md) · [decision log](docs/decisions.md) ·
[roadmap](docs/roadmap.md) · [build plan](plans/2026-12-02-v1.md) ·
[résumé and LinkedIn text](docs/resume-and-linkedin.md)

## License

[MIT](LICENSE)
