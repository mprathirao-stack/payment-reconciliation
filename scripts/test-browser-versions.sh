#!/usr/bin/env bash
# Run the tests on the Python and library versions the in-browser demo uses (Pyodide 314:
# Python 3.14, Polars 1.33, DuckDB 1.5), outside the project's own environment so the newer
# local versions can't leak in. Update the pins when marimo's Pyodide is upgraded.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$(mktemp -d)"
PYTHONPATH="$root/src" uv run --no-project --isolated --python 3.14 \
  --with 'polars==1.33.1' --with 'duckdb==1.5.1' --with pyarrow --with pytest --with marimo \
  python -m pytest -q -p no:cacheprovider --rootdir "$root" "$root/tests"
