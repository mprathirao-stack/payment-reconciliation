# Payment Reconciliation

[![CI](https://github.com/mprathirao-stack/payment-reconciliation/actions/workflows/ci.yml/badge.svg)](https://github.com/mprathirao-stack/payment-reconciliation/actions/workflows/ci.yml)

Match a payment processor's export against the general ledger, explain every break, and keep an
audit trail. Work in progress: see `plans/` and `docs/`.

```bash
uv sync
uv run pytest
scripts/test-browser-versions.sh                  # same tests on the demo's versions
uv run payment-reconciliation generate --seed 7   # writes data/sample/*.csv
uv run payment-reconciliation reconcile --audit audit.csv   # scorecard + audit trail
uv run marimo run notebooks/app.py                         # the app, locally
scripts/build-site.sh                                      # static in-browser demo in site/
```
