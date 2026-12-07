#!/usr/bin/env bash
# Build the static in-browser demo into site/: the engine as a wheel, then the marimo app
# exported to WebAssembly. marimo copies the wheel (named in the notebook's script metadata)
# into site/public/wheels and installs it in the browser at startup.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf dist site
uv build --wheel --out-dir dist
(cd notebooks && uv run marimo export html-wasm app.py --mode run --output ../site --force)  # from notebooks/, so theme.css is found
rm -f site/CLAUDE.md  # marimo ships its assistant guide in the bundle; not needed on the demo

# Link previews (LinkedIn, Slack) and the app's own icon, in place of marimo's defaults.
# Previews need absolute URLs: change recon.mprathi.com in scripts/site-assets/head.html if the demo moves.
cp scripts/site-assets/favicon.ico scripts/site-assets/favicon-32.png scripts/site-assets/apple-touch-icon.png docs/img/social-preview.png site/
sed -i \
  -e '/<link rel="icon" href=".\/favicon.ico" \/>/d' \
  -e 's|<meta name="description" content="a marimo app" />|<meta name="description" content="Match a payment processor export against the general ledger, explain every break, and keep an audit trail. Runs in your browser on a synthetic month." />|' \
  -e 's|<meta name="theme-color" content="#000000" />|<meta name="theme-color" content="#1f5132" />|' \
  -e '/<meta name="description"/r scripts/site-assets/head.html' \
  -e '/^  <body>$/r scripts/site-assets/loading.html' \
  site/index.html
grep -q 'og:image' site/index.html || { echo "Link-preview tags were not added: marimo's page head changed" >&2; exit 1; }
grep -q 'id="recon-loading"' site/index.html || { echo "The loading screen was not added: marimo's <body> line changed" >&2; exit 1; }
echo "Built site/. Preview: uv run python -m http.server 8765 --directory site"
