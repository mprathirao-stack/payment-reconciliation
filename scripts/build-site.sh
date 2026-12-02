#!/usr/bin/env bash
# Build the static in-browser demo into site/: the engine as a wheel, then the marimo app
# exported to WebAssembly. marimo copies the wheel (named in the notebook's script metadata)
# into site/public/wheels and installs it in the browser at startup.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf dist site
uv build --wheel --out-dir dist
uv run marimo export html-wasm notebooks/app.py --mode run --output site --force
rm -f site/CLAUDE.md  # marimo ships its assistant guide in the bundle; not needed on the demo
echo "Built site/. Preview: uv run python -m http.server 8765 --directory site"
