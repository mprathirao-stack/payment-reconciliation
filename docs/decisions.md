# Decision log

**D1. Rules-based matching in ordered passes, not ML.** Each pass is a named rule (exact, tolerant,
many-to-one). Auditors and controllers must be able to see why two records were matched; a model
score can't be defended in an audit. Trade-off: misses some fuzzy cases a model might catch; those
show up as breaks for a person to clear, which is the safe failure.

**D2. Synthetic data with planted breaks.** A seeded generator creates clean data and then injects
known breaks (timing, unbooked fee, duplicate, missing, FX, amount mismatch). Because we know the
truth, tests can measure detection exactly. Trade-off: real data is messier; the upload option lets
people try their own.

**D3. Polars for the engine, DuckDB for the scorecard SQL.** Polars keeps the matching logic
readable and fast; the scorecard is written as SQL because that is how finance-data teams express
controls. Both must run in the browser (Pyodide) for the static demo. Checked on 2026-12-02: they
load, along with pyarrow (DuckDB reads Polars tables through Arrow), but the browser gets older major
versions (Polars 1.33, DuckDB 1.5) than local installs (Polars 2.2, DuckDB 2.0). So the engine sticks
to APIs both majors share. `scripts/test-browser-versions.sh` (also a CI job) runs every test on
the browser's Python 3.14, Polars 1.33 and DuckDB 1.5, and the browser export is re-checked before
each release. (Polars 1.33 misbehaves on Python 3.15, which is why that check pins 3.14.)
In the browser, Polars' Arrow export also crashes ("capacity overflow") on text columns it has
computed, on the 32-bit WebAssembly build only. So the scorecard hands DuckDB an Arrow table built
from plain Python values with a fixed schema; it is slower by a few milliseconds at this size and
behaves the same everywhere, so the local tests cover the browser path.

**D4. marimo app exported to a static site.** The demo runs fully in the visitor's browser on
Cloudflare Pages: no server, no cost, no uploaded data ever leaves the browser. Trade-off: the UI
looks like a notebook app rather than a product; acceptable for v1. The engine ships to the browser as a wheel
(`scripts/build-site.sh`), so the demo runs the same tested code as the CLI rather than a copy.

**D5. Amount tolerance and date window are settings, not constants.** Different businesses accept
different tolerances; exposing them shows the trade-off between auto-match rate and false matches.
Defaults: ±3 days, ±$0.01 after fees.

**D6. Uploads are read as text and parsed by one stated rule.** Letting the CSV reader guess types
lost leading zeros from ids, crashed on timestamps with a time zone, and failed deep inside the
matcher on a "$1,234.50" amount. Now every column is read as text, trimmed, and dates and amounts
are parsed by a rule the error messages can name: `YYYY-MM-DD` (anything after the date is
ignored, so a late-evening sale is never moved to the next day by a time-zone conversion), and
numbers with an optional `$` and thousands commas. Every value that can't be read is listed with
its line number, all at once. Trade-off: a file using another date format or a decimal comma has
to be fixed before upload; guessing between 04/11 and 11/04 is how reconciliations go wrong
quietly.

**D7. A downloadable work list before an in-app workflow.** Clearing breaks needs owners, status
and a reason (roadmap v3). Until then, the Breaks tab exports one row per issue, largest first,
with blank owner, status and resolution columns. It costs nothing to build, works in whatever
tool the team already uses, and shows which fields the in-app workflow will need. Trade-off: no
history or sign-off until v3.

**D8. The planted-break check also counts false alarms.** The demo used to say "all 21 found"
whenever every planted break was flagged, even with a zero-day window that turned 107 routine
entries into issues. The check (`check_against_truth`) now reports both directions: planted
breaks the settings let through, and issues that weren't planted. Both kinds of error are the
point of the tolerance sliders.

**D9. Money is labelled in the processor's currency.** The run's currency is the one the
processor settles in: the ledger booking a sale in EUR is an FX break to explain, not a second
currency for the run. USD shows as "$", others by code ("EUR 1,234.50"). A processor in several
currencies is shown at face value and labelled "mixed currencies" rather than with a symbol that
would be wrong for part of the total. The breaks table shows each break's own currency.

**D10. Its own look, one of a family.** The demo used marimo's default theme. It now has its own:
a receipt mascot in reading glasses, forest-green ink on ledger paper, and Source Serif 4 (OFL,
served with the app, licence in `notebooks/public/fonts/`) for headings. The mascot and the
illustration were made with a local image model and kept as generated (background removed). The
look is one stylesheet, `notebooks/theme.css`, named as the notebook's `css_file`: it sets marimo's
own colour variables (including the blue its sliders and radios use), so no component is
restyled by hand. Trade-offs: the export now runs from `notebooks/`, because marimo finds the
stylesheet relative to where it runs; and a marimo upgrade that renames those variables would
quietly bring the blue back, so check the controls after upgrading.

**D11. Say what is happening while the app starts.** The demo runs Python, Polars and DuckDB in the
visitor's browser. On a first visit that means about 60 MB of downloads (Polars 18 MB, pyarrow
10 MB, DuckDB 9 MB, Python itself about 6 MB) and, measured on the live site, about 18 seconds on
a fast link and about 32 seconds on a 25 Mbit/s home connection. Until then the page was blank,
which reads as broken. Now a plain page arrives at once: the title, what the app does, the three
steps it is going through with a seconds counter, and a picture of the numbers it will show. It
is removed when the app's first numbers appear (marimo draws them inside shadow DOM, so the check
looks there), or after three minutes so an error from the app is never hidden. Trade-offs: the
wait itself is unchanged. Dropping DuckDB and pyarrow for Polars' own SQL would save about 23 MB,
but DuckDB is part of what the project shows, so it stays. The screen is inserted by the build
script, which fails if marimo's page layout changes and the screen can't be added.
