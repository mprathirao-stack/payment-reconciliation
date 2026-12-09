# Roadmap

Progress is tracked on GitHub: [milestones](https://github.com/mprathirao-stack/payment-reconciliation/milestones?state=all) for each stage below, and [issues](https://github.com/mprathirao-stack/payment-reconciliation/issues) for the work in each.

## v1: done (December 2026)
- [x] Seeded synthetic month with planted breaks and an answer key
- [x] Matching in three passes: exact, tolerant, payout fee rollup
- [x] A likely cause and explanation for every break
- [x] Audit trail and SQL controls scorecard
- [x] marimo app, with the sample or your own CSVs, running in the browser
- [x] CI on current library versions and on the browser's versions
- [x] Live demo at [recon.mprathi.com](https://recon.mprathi.com) (static files on Cloudflare)

## v1.1: ready for visitors (December 2026)
- [x] Upload checks: every unreadable date or amount and every blank required value, by line
- [x] CSV templates to download from the upload panel (they reconcile cleanly as they are)
- [x] Downloadable work list: one row per issue, with owner, status and resolution columns
- [x] Planted-break check reports false alarms as well as misses
- [x] Money labelled in the data's currency; four tabs that fit a phone screen
- [x] Fixes: the app now draws a run with nothing to clear; a copy of an unmatched entry is a
      duplicate, not "missing"; timestamps and leading-zero ids in uploads
- [x] A loading screen that says what is happening during the first-visit download (D11)
- [x] Its own look (D10): receipt mascot, forest green on ledger paper, serif headings, footer,
      new link-preview card

## v2: three-way match (December 2026)
- [x] Bank statement as a third source: processor payout → ledger cash → bank deposit (D12)
- [x] Deposits matched by payout id, or by amount and date when the bank cut the id off
- [x] Three new planted causes (deposit missing, deposit amount differs, unexpected deposit);
      all 30 planted mistakes found on every commit
- [x] Cash proof in the SQL scorecard; other account activity set aside, not flagged
- [x] Optional bank CSV upload with its own checks and template
- [ ] Matching across currencies with daily FX rates; explain FX breaks down to the rate used

## v2.1: close support (December 2026)
- [x] Carry open breaks from one run to the next, with their owner and notes, and report how
      long each has stayed open and what cleared since (D13)
- [x] Close pack: one Markdown file for review and sign-off, with input fingerprints (D14)

## v3: from report to workflow
- Assign, comment on and clear breaks with a reason; sign-off by a reviewer
- Suggested matches from a model, shown next to the rules, never applied automatically

## Success measures
- Every planted break found with its cause, and no false alarms, on every commit (in place)
- Someone new to the project can explain a break from the app in under a minute
