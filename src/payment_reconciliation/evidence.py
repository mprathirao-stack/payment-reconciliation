"""The close pack: one Markdown file a reviewer or auditor can read and sign.

It holds what an auditor asks for at month-end close, from the run itself, with nothing typed in
by hand:

- which files were reconciled, with row counts and a SHA-256 fingerprint of each, so anyone can
  check later that the evidence matches the data;
- the settings in force (date window, amount tolerance);
- the headline, the cash proof, and the open issues by cause and by age;
- every open issue, with how long it has been open and who owns it;
- what was cleared since the last run, when there was one;
- blank lines for the preparer's and the reviewer's sign-off.

Markdown, because it reads well as plain text, renders on GitHub, and pastes into a ticket or a
wiki page; print it to PDF for a binder.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

import polars as pl

from payment_reconciliation.breaks import CAUSE_LABELS
from payment_reconciliation.matching import Settings
from payment_reconciliation.money import format_money
from payment_reconciliation.scorecard import Scorecard


@dataclass(frozen=True)
class InputFile:
    name: str
    rows: int
    sha256: str


def fingerprint(name: str, frame: pl.DataFrame) -> InputFile:
    """Name, row count and SHA-256 of a file as the engine read it (written back out as CSV)."""
    digest = hashlib.sha256(frame.write_csv().encode()).hexdigest()
    return InputFile(name, frame.height, digest)


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ")


def _table(headers: list[str], rows: list[list[object]]) -> str:
    if not rows:
        return "_None._"
    lines = [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
    ]
    lines += ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows]
    return "\n".join(lines)


def close_pack(
    card: Scorecard,
    work: pl.DataFrame,
    settings: Settings,
    inputs: list[InputFile],
    currency: str | None,
    run_at: datetime,
    cleared: pl.DataFrame | None = None,
) -> str:
    """The close pack as Markdown. ``work`` is the work list with history (see carryover.py)."""

    def money(cents: int | None) -> str:
        return format_money(int(cents or 0), currency)

    head = card.headline.row(0, named=True)
    oldest = head["oldest_issue_days"]
    parts = [
        "# Reconciliation close pack",
        "",
        f"**As of:** {card.as_of} · **Run at:** {run_at.isoformat()} · "
        "**Tool:** payment-reconciliation",
        "",
        "## Summary",
        "",
        f"- Records matched: **{head['match_rate_pct']}%**",
        f"- Open issues: **{head['open_issues']}**, worth **{money(head['open_issue_cents'])}**",
        f"- Oldest open issue: **{'none' if oldest is None else f'{oldest} days'}**",
    ]
    if cleared is not None:
        carried = int((work["runs_open"] > 1).sum()) if work.height else 0
        parts += [
            f"- Since the last run: **{carried}** carried over, "
            f"**{work.height - carried}** new, **{cleared.height}** cleared",
        ]
    parts += [
        "",
        "## Inputs",
        "",
        _table(
            ["File", "Rows", "SHA-256"],
            [[f.name, f.rows, f"`{f.sha256}`"] for f in inputs],
        ),
        "",
        "## Settings",
        "",
        f"- Date window: {settings.date_window_days} days",
        f"- Amount tolerance: {settings.amount_tolerance_cents} cent"
        + ("" if settings.amount_tolerance_cents == 1 else "s"),
        "",
        "## Cash proof",
        "",
        _table(
            ["Source", "Total", "Difference from payouts"],
            [
                [r["source"], money(r["total_cents"]), money(r["vs_payouts_cents"])]
                for r in card.cash_proof.iter_rows(named=True)
            ],
        ),
        "",
        "## Open issues by cause",
        "",
        _table(
            ["Cause", "Issues", "Value"],
            [
                [CAUSE_LABELS.get(r["cause"], r["cause"]), r["issues"], money(r["value_cents"])]
                for r in card.by_cause.iter_rows(named=True)
            ],
        ),
        "",
        "## Open issues by age",
        "",
        _table(
            ["Age", "Issues", "Value", "Oldest (days)"],
            [
                [r["age_bucket"], r["issues"], money(r["value_cents"]), r["oldest_days"]]
                for r in card.aging.iter_rows(named=True)
            ],
        ),
        "",
        "## Open issues",
        "",
        _table(
            [
                "#",
                "Cause",
                "Amount",
                "Reference",
                "Record",
                "First flagged",
                "Days open",
                "Runs open",
                "Owner",
                "Status",
            ],
            [
                [
                    r["issue"],
                    r["cause"],
                    money(round(r["amount"] * 100)),
                    r["reference"],
                    r["record_id"],
                    r["first_flagged"],
                    r["days_open"],
                    r["runs_open"],
                    r["owner"],
                    r["status"],
                ]
                for r in work.iter_rows(named=True)
            ],
        ),
    ]
    if cleared is not None:
        parts += [
            "",
            "## Cleared since the last run",
            "",
            _table(
                ["Cause", "Reference", "First flagged", "Runs open", "Owner", "Resolution"],
                [
                    [
                        r.get("cause"),
                        r.get("reference"),
                        r["first_flagged"],
                        r["runs_open"],
                        r["owner"],
                        r["resolution"],
                    ]
                    for r in cleared.iter_rows(named=True)
                ],
            ),
        ]
    parts += [
        "",
        "## Sign-off",
        "",
        "Prepared by: ______________________ Date: ____________",
        "",
        "Reviewed by: ______________________ Date: ____________",
        "",
    ]
    return "\n".join(parts)
