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
