# /// script
# requires-python = ">=3.14"
# dependencies = [
#     "duckdb",
#     "marimo",
#     "payment-reconciliation",
#     "polars",
#     "pyarrow",
# ]
#
# [tool.uv.sources]
# payment-reconciliation = { path = "../dist/payment_reconciliation-0.1.0-py3-none-any.whl" }
# ///

import marimo

__generated_with = "0.26.0"
app = marimo.App(width="medium", app_title="Payment Reconciliation")

with app.setup:
    import marimo as mo
    import polars as pl

    from payment_reconciliation.audit import audit_trail
    from payment_reconciliation.inputs import InputError, read_csv_bytes, validate
    from payment_reconciliation.matching import Settings
    from payment_reconciliation.reconcile import reconcile
    from payment_reconciliation.scorecard import scorecard
    from payment_reconciliation.synthetic import generate

    CAUSE_LABELS = {
        "timing": "Timing",
        "fx": "FX / currency",
        "amount_mismatch": "Amount mismatch",
        "duplicate": "Duplicate",
        "missing_in_ledger": "Missing in ledger",
        "missing_at_processor": "Missing at processor",
        "unbooked_fee": "Unbooked fee",
    }


@app.function
def with_dollars(frame: pl.DataFrame) -> pl.DataFrame:
    """Show every *_cents column as dollars, named "<name> ($)", and causes as plain labels."""
    out = frame.select(
        [
            (pl.col(c) / 100).round(2).alias(c.removesuffix("_cents") + " ($)")
            if c.endswith("_cents")
            else pl.col(c)
            for c in frame.columns
        ]
    )
    if "cause" in out.columns:
        out = out.with_columns(pl.col("cause").replace(CAUSE_LABELS))
    return out


@app.cell
def _():
    mo.md(r"""
    # Payment Reconciliation

    Matches a payment processor's export (charges, refunds, fees, payouts) against the general
    ledger, explains every difference with a likely cause, and keeps an audit trail of every
    decision. Everything runs in your browser: uploaded files never leave this page.

    The sample is **synthetic**: one month of made-up card payments with 21 planted mistakes
    (3 of each kind) so you can see whether the engine finds them.
    """)


@app.cell
def _():
    source = mo.ui.radio(
        options=["Sample month (synthetic)", "Upload my own CSVs"],
        value="Sample month (synthetic)",
        label="Data",
        inline=True,
    )
    seed = mo.ui.number(start=1, stop=9999, value=7, label="Sample seed")
    window = mo.ui.slider(0, 10, value=3, label="Date window (days)", show_value=True)
    tolerance = mo.ui.slider(0, 500, value=1, label="Amount tolerance (cents)", show_value=True)
    processor_file = mo.ui.file(filetypes=[".csv"], label="Processor export (CSV)")
    ledger_file = mo.ui.file(filetypes=[".csv"], label="Ledger extract (CSV)")
    return ledger_file, processor_file, seed, source, tolerance, window


@app.cell
def _(ledger_file, processor_file, seed, source, tolerance, window):
    _inputs = (
        [seed]
        if source.value.startswith("Sample")
        else [mo.hstack([processor_file, ledger_file], justify="start", wrap=True)]
    )
    mo.vstack(
        [
            source,
            *_inputs,
            mo.hstack([window, tolerance], justify="start", gap=2, wrap=True),
            mo.md(
                "<small>Wider limits match more automatically, but risk pairing records "
                "that aren't the same transaction.</small>"
            ),
        ]
    )


@app.cell
def _(ledger_file, processor_file, seed, source):
    if source.value.startswith("Sample"):
        sample = generate(seed=int(seed.value))
        processor, ledger, truth, warnings = sample.processor, sample.ledger, sample.truth, []
    else:
        mo.stop(
            not (processor_file.value and ledger_file.value),
            mo.callout(
                mo.md(
                    "Upload both files to start. Download the sample files below to see "
                    "the columns each one needs."
                ),
                kind="info",
            ),
        )
        try:
            processor = read_csv_bytes(processor_file.contents(), processor_file.name())
            ledger = read_csv_bytes(ledger_file.contents(), ledger_file.name())
            warnings = validate(processor, ledger)
        except InputError as error:
            mo.stop(True, mo.callout(mo.md(str(error)), kind="danger"))
        truth = None
    return ledger, processor, truth, warnings


@app.cell
def _(ledger, processor, tolerance, window):
    rec = reconcile(processor, ledger, Settings(int(window.value), int(tolerance.value)))
    audit = audit_trail(rec)
    card = scorecard(audit)
    return audit, card, rec


@app.cell
def _(card, warnings):
    _h = card.headline.row(0, named=True)
    _oldest = _h["oldest_issue_days"]
    mo.vstack(
        [
            *[mo.callout(mo.md(w), kind="warn") for w in warnings],
            mo.hstack(
                [
                    mo.stat(f"{_h['match_rate_pct']}%", label="Records matched"),
                    mo.stat(str(_h["open_issues"]), label="Open issues"),
                    mo.stat(f"${_h['open_issue_cents'] / 100:,.2f}", label="Value of open issues"),
                    mo.stat(
                        "none" if _oldest is None else f"{_oldest} days",
                        label=f"Oldest issue (as of {card.as_of})",
                    ),
                ],
                wrap=True,  # two by two on a phone instead of a cut-off row
                gap=1.5,
            ),
        ]
    )


@app.cell
def _(rec, truth):
    mo.stop(truth is None)
    _found = {(r["side"], r["record_id"]): r["cause"] for r in rec.breaks.iter_rows(named=True)}
    _missed = [
        t
        for t in truth.iter_rows(named=True)
        if _found.get((t["side"], t["record_id"])) != t["cause"]
    ]
    if not _missed:
        _msg = mo.callout(
            mo.md(f"All **{truth.height}** planted mistakes found, each with the right cause."),
            kind="success",
        )
    else:
        _causes = sorted({CAUSE_LABELS[t["cause"]] for t in _missed})
        _msg = mo.callout(
            mo.md(
                f"**{truth.height - len(_missed)} of {truth.height}** planted mistakes found. "
                f"Missed: {', '.join(_causes)}. Wider limits auto-matched them, which is the "
                "risk of loose tolerances."
            ),
            kind="warn",
        )
    _msg


@app.cell
def _(audit, card, ledger, processor, rec):
    _breaks = with_dollars(
        rec.breaks.select(
            "cause",
            "amount_cents",
            "explanation",
            "side",
            "record_id",
            "reference",
            "date",
            "counterpart_id",
            "kind",
        )
    )
    _matches = rec.matches.group_by("rule").len("records").sort("rule")
    _how = mo.md(r"""
    **1. Line up both sides.** Processor charges, refunds and payouts, and ledger entries, are put
    in the same shape. Each payout's fees are summed, because the ledger books one fee entry per
    payout.

    **2. Match in passes, one to one.**
    *Exact*: same kind, reference, currency, amount and day.
    *Tolerant*: the same, within the date window and amount tolerance above.
    *Rollup*: a payout's summed fees against the ledger's fee entry.
    When a record has several candidates, the closest wins, so duplicates are left over.

    **3. Explain what's left.** Each leftover gets a likely cause: timing, FX, amount mismatch,
    duplicate, missing on either side, or an unbooked fee. These are where an analyst should
    look first, not a verdict.

    **4. Keep the evidence.** The audit trail has one row per record with the rule or cause, the
    counterpart, the reason and the settings used. The scorecard is SQL over that trail.
    """)
    mo.ui.tabs(
        {
            "Breaks": mo.ui.table(_breaks, page_size=15, selection=None),
            "By cause": mo.ui.table(with_dollars(card.by_cause), selection=None),
            "Aging": mo.ui.table(with_dollars(card.aging), selection=None),
            "By side": mo.vstack(
                [
                    mo.ui.table(with_dollars(card.summary), selection=None),
                    mo.md("Matches by rule"),
                    mo.ui.table(_matches, selection=None),
                ]
            ),
            "Audit trail": mo.vstack(
                [
                    mo.download(
                        data=audit.write_csv().encode(),
                        filename="reconciliation-audit.csv",
                        mimetype="text/csv",
                        label="Download audit trail (CSV)",
                    ),
                    mo.ui.table(with_dollars(audit), page_size=15, selection=None),
                ]
            ),
            "Data": mo.vstack(
                [
                    mo.hstack(
                        [
                            mo.download(
                                data=processor.write_csv().encode(),
                                filename="processor.csv",
                                mimetype="text/csv",
                                label="Download processor CSV",
                            ),
                            mo.download(
                                data=ledger.write_csv().encode(),
                                filename="ledger.csv",
                                mimetype="text/csv",
                                label="Download ledger CSV",
                            ),
                        ],
                        justify="start",
                        wrap=True,
                    ),
                    mo.ui.table(processor, page_size=10, selection=None, label="Processor"),
                    mo.ui.table(ledger, page_size=10, selection=None, label="Ledger"),
                ]
            ),
            "How it works": _how,
        }
    )


if __name__ == "__main__":
    app.run()
