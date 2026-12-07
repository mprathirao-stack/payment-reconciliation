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
app = marimo.App(width="medium", app_title="Payment Reconciliation", css_file="theme.css")

with app.setup:
    import marimo as mo
    import polars as pl

    from payment_reconciliation.audit import audit_trail
    from payment_reconciliation.breaks import CAUSE_LABELS, work_list
    from payment_reconciliation.inputs import (
        BANK_TEMPLATE,
        LEDGER_TEMPLATE,
        PROCESSOR_TEMPLATE,
        InputError,
        prepare,
        read_csv_bytes,
    )
    from payment_reconciliation.matching import Settings
    from payment_reconciliation.money import MIXED, format_money, in_units, run_currency
    from payment_reconciliation.reconcile import reconcile
    from payment_reconciliation.scorecard import scorecard
    from payment_reconciliation.synthetic import check_against_truth, generate


@app.function
def with_money(frame: pl.DataFrame, currency: str | None) -> pl.DataFrame:
    """Show every *_cents column in the run's currency, "<name> ($)", and causes as labels."""
    out = in_units(frame, currency)
    if "cause" in out.columns:
        out = out.with_columns(pl.col("cause").replace(CAUSE_LABELS))
    return out


@app.cell
def _():
    _intro = mo.md(r"""
    <div class="recon-title">
      <img src="public/receipt-128.png" alt="" />
      <h1>Payment Reconciliation</h1>
    </div>

    Matches a payment processor's export (charges, refunds, fees, payouts) against the general
    ledger and the bank statement, explains every difference with a likely cause, and keeps an
    audit trail of every decision. Everything runs in your browser: uploaded files never leave
    this page.

    The sample is **synthetic**: one month of made-up card payments with 30 planted mistakes
    (3 of each kind) so you can see whether the engine finds them.

    **How to read it:** the four numbers are what a controller checks at month-end close. The
    **Breaks** tab is the analyst's to-do list: every record that didn't match, with a likely
    cause. Move the sliders to see the trade-off between matching more and missing mistakes.
    """)
    _art = mo.Html(
        '<img class="recon-art" src="public/receipt-checking.webp" width="549" height="466"'
        ' alt="" />'
    )
    mo.hstack([_intro, _art], widths=[3, 1.2], align="center", gap=2)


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
    bank_file = mo.ui.file(filetypes=[".csv"], label="Bank statement (CSV, optional)")
    return bank_file, ledger_file, processor_file, seed, source, tolerance, window


@app.cell
def _(bank_file, ledger_file, processor_file, seed, source, tolerance, window):
    _upload_help = mo.md(
        "<small>CSVs with a header row. Processor: `txn_id, type (charge/refund/payout), "
        "created_on, amount, currency, reference`, plus `fee` and `payout_id` to match fees. "
        "Ledger: `entry_id, posted_on, kind (sale/refund/fee/cash), amount, currency, "
        "reference`. Bank (optional, adds the three-way match): `line_id, posted_on, amount, "
        "currency, description`; deposits whose description names the processor (`CARDCO` "
        "here) are matched, other lines are set aside. Dates as YYYY-MM-DD; money out "
        "(refunds, fees, payouts) negative in the processor and ledger files, deposits "
        "positive at the bank. Start from a template:</small>"
    )
    _templates = mo.hstack(
        [
            mo.download(
                data=PROCESSOR_TEMPLATE.encode(),
                filename="processor-template.csv",
                mimetype="text/csv",
                label="Processor template",
            ),
            mo.download(
                data=LEDGER_TEMPLATE.encode(),
                filename="ledger-template.csv",
                mimetype="text/csv",
                label="Ledger template",
            ),
            mo.download(
                data=BANK_TEMPLATE.encode(),
                filename="bank-template.csv",
                mimetype="text/csv",
                label="Bank template",
            ),
        ],
        justify="start",
        wrap=True,
    )
    _inputs = (
        [seed]
        if source.value.startswith("Sample")
        else [
            mo.hstack([processor_file, ledger_file, bank_file], justify="start", wrap=True),
            _upload_help,
            _templates,
        ]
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
def _(bank_file, ledger_file, processor_file, seed, source):
    if source.value.startswith("Sample"):
        sample = generate(seed=int(seed.value))
        processor, ledger, bank = sample.processor, sample.ledger, sample.bank
        truth, warnings = sample.truth, []
    else:
        mo.stop(
            not (processor_file.value and ledger_file.value),
            mo.callout(
                mo.md(
                    "Upload the processor and ledger files to start; the bank statement is "
                    "optional. The templates above show the columns each one needs, and "
                    "reconcile cleanly as they are."
                ),
                kind="info",
            ),
        )
        try:
            _files = prepare(
                read_csv_bytes(processor_file.contents(), processor_file.name()),
                read_csv_bytes(ledger_file.contents(), ledger_file.name()),
                read_csv_bytes(bank_file.contents(), bank_file.name()) if bank_file.value else None,
            )
        except InputError as error:
            mo.stop(True, mo.callout(mo.md(str(error)), kind="danger"))
        processor, ledger, bank, warnings = (
            _files.processor,
            _files.ledger,
            _files.bank,
            _files.warnings,
        )
        truth = None
    return bank, ledger, processor, truth, warnings


@app.cell
def _(bank, ledger, processor, tolerance, window):
    rec = reconcile(processor, ledger, Settings(int(window.value), int(tolerance.value)), bank)
    audit = audit_trail(rec)
    card = scorecard(audit)
    currency = run_currency(processor["currency"])
    return audit, card, currency, rec


@app.cell
def _(card, currency, warnings):
    _h = card.headline.row(0, named=True)
    _oldest = _h["oldest_issue_days"]
    _age = "none" if _oldest is None else f"{_oldest} day{'' if _oldest == 1 else 's'}"
    mo.vstack(
        [
            *[mo.callout(mo.md(w), kind="warn") for w in warnings],
            mo.hstack(
                [
                    mo.stat(f"{_h['match_rate_pct']}%", label="Records matched"),
                    mo.stat(str(_h["open_issues"]), label="Open issues"),
                    mo.stat(
                        format_money(_h["open_issue_cents"], currency),
                        label="Value of open issues"
                        + ("" if currency else f" ({MIXED}, face value)"),
                    ),
                    mo.stat(
                        _age,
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
    _check = check_against_truth(rec.breaks, truth)
    _parts = [
        f"All **{_check.planted}** planted mistakes found, each with the right cause."
        if _check.found == _check.planted
        else f"**{_check.found} of {_check.planted}** planted mistakes found with the right cause."
    ]
    if _check.auto_matched:
        _labels = ", ".join(CAUSE_LABELS[c] for c in _check.auto_matched)
        _parts.append(
            f"Missed ({_labels}): the wider limits matched them as if nothing were wrong, "
            "which is the risk of loose tolerances."
        )
    if _check.mislabelled:
        _labels = ", ".join(CAUSE_LABELS[c] for c in _check.mislabelled)
        _parts.append(f"Flagged with another cause: {_labels}.")
    if _check.extra_issues:
        _parts.append(
            f"Plus **{_check.extra_issues}** issues that weren't planted: the limits are "
            "tighter than this data's normal booking delays, so routine entries show as "
            "breaks."
        )
    _ok = _check.found == _check.planted and not _check.extra_issues
    mo.callout(mo.md(" ".join(_parts)), kind="success" if _ok else "warn")


@app.cell
def _(audit, bank, card, currency, ledger, processor, rec):
    # Each break keeps its own currency: an FX break's ledger side is in the booked currency.
    _breaks = with_money(
        rec.breaks.select(
            "cause",
            (pl.col("amount_cents") / 100).round(2).alias("amount"),
            "currency",
            "explanation",
            "side",
            "record_id",
            "reference",
            "date",
            "counterpart_id",
            "kind",
        ),
        currency,
    )
    _rules = [rec.matches.select("rule")]
    if rec.bank is not None:
        _rules.append(rec.bank.matches.select("rule"))
    _matches = pl.concat(_rules).group_by("rule").len("records").sort("rule")
    if bank is None:
        _proof_note = "No bank statement given: upload one to add the bank deposits."
    else:
        _proof_note = (
            "The same money three ways: what the processor paid out, what the ledger booked as "
            "cash, and what reached the bank. A difference is what that leg's breaks add up to."
        )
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

    **4. Follow the cash to the bank (three-way match).** Each payout should arrive as a bank
    deposit. Deposits that name their payout match by that id; deposits whose id the bank cut
    off match on amount within the date window. A payout with no deposit, a deposit short by
    a bank fee, or a deposit no payout explains each becomes a break. Lines that don't name the
    processor (rent, payroll) are set aside, not flagged.

    **5. Keep the evidence.** The audit trail has one row per record with the rule or cause, the
    counterpart, the reason and the settings used. The scorecard, including the cash proof, is
    SQL over that trail.
    """)
    _tabs = mo.ui.tabs(
        {
            "Breaks": mo.vstack(
                [
                    mo.hstack(
                        [
                            mo.download(
                                data=work_list(rec.breaks).write_csv().encode(),
                                filename="reconciliation-breaks.csv",
                                mimetype="text/csv",
                                label="Download work list (CSV, one row per issue)",
                            )
                        ],
                        justify="start",
                    ),
                    mo.ui.table(_breaks, page_size=15, selection=None),
                ]
            ),
            "Scorecard": mo.vstack(
                [
                    mo.md("**Cash proof**"),
                    mo.md(f"<small>{_proof_note}</small>"),
                    mo.ui.table(with_money(card.cash_proof, currency), selection=None),
                    mo.md("**Open issues by cause**"),
                    mo.ui.table(with_money(card.by_cause, currency), selection=None),
                    mo.md("**Open issues by age**"),
                    mo.ui.table(with_money(card.aging, currency), selection=None),
                    mo.md("**Each side, matched and left over**"),
                    mo.ui.table(with_money(card.summary, currency), selection=None),
                    mo.md("**Matches by rule**"),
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
                    mo.ui.table(with_money(audit, currency), page_size=15, selection=None),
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
                            *(
                                []
                                if bank is None
                                else [
                                    mo.download(
                                        data=bank.write_csv().encode(),
                                        filename="bank.csv",
                                        mimetype="text/csv",
                                        label="Download bank CSV",
                                    )
                                ]
                            ),
                        ],
                        justify="start",
                        wrap=True,
                    ),
                    mo.ui.table(processor, page_size=10, selection=None, label="Processor"),
                    mo.ui.table(ledger, page_size=10, selection=None, label="Ledger"),
                    *(
                        []
                        if bank is None
                        else [mo.ui.table(bank, page_size=10, selection=None, label="Bank")]
                    ),
                ]
            ),
        }
    )
    # Four short tabs fit a phone; the explanation sits below them rather than in a fifth tab.
    mo.vstack([_tabs, mo.accordion({"How it works": _how})])


@app.cell
def _():
    # The same footer as the other demos: what happens to your data, and where the code is.
    mo.md(
        '<div class="recon-footer">Uploaded files never leave this page. Synthetic sample data.'
        ' <a href="https://github.com/mprathirao-stack/payment-reconciliation">'
        "Source code on GitHub</a>"
        " · MIT licence</div>"
    )


if __name__ == "__main__":
    app.run()
