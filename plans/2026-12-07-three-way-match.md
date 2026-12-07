# Three-way match (v2, issue #3)

Goal: add the bank statement as a third source, so every payout is followed from the processor
to the bank: processor payout → bank deposit (alongside the existing payout → ledger cash), and
every break on that leg gets a cause, as v1's do. Not now: currency conversion with daily FX rates
(the second v2 item), carrying breaks between runs.

Decisions
- The bank leg is its own small module (`bank.py`) next to the existing matcher, not a rewrite of
  it: the processor ↔ ledger engine and its tests stay as they are.
- The bank statement is optional. Without one the app works exactly as before; with one it adds
  the bank leg and a cash proof (payouts = deposits = ledger cash).
- Bank statements carry other activity (payroll, rent, transfers). Only lines whose description
  names the processor are in scope; the others are counted and listed, never flagged.
- Deposits often lose the payout reference in the bank's description. Two passes: by reference
  (within the window and tolerance), then by amount and date for deposits with no reference.
- Three new planted causes, three of each: a payout that never arrived (`deposit_missing`), a
  deposit short by a bank fee (`deposit_mismatch`), and a deposit with no payout behind it
  (`unexpected_deposit`). 21 planted mistakes become 30.

## Steps
1. [x] Synthetic bank statement with the planted bank breaks and other activity — done when: tests show
   the clean deposits equal their payouts and each new cause is planted three times.
2. [x] `bank.py`: deposits in scope, matching in two passes, a cause for every leftover — done when:
   unit tests cover each pass and each cause, and the sample's bank leg finds all 9 with no extras.
3. [x] Wire it in: `reconcile(..., bank=)`, audit trail rows for the bank side, truth check across both
   legs, a cash-proof query in the SQL scorecard, CLI `--bank` — done when: all 30 planted mistakes
   are found with no false alarms at the default settings, and every record has one audit row per leg.
4. [x] Uploads: optional bank CSV with the same checks and a template that reconciles cleanly — done
   when: input tests pass for good, bad and missing bank files.
5. [x] The app: bank upload, bank data tab, intro and "How it works" text, cash proof in the scorecard;
   loading screen preview and README screenshots refreshed — done when: the notebook runs headless,
   the browser-version CI passes, and the page shows 30 of 30 found.
6. Docs (decision D12, roadmap, README results), ship and redeploy.

## Later
- Daily FX rates (v2's second item); a bank-fee rule that clears small, expected deductions.
