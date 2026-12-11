# Strategy v1: selective launch sniper with traction filter + trailing exit

One simple idea, learned from the previous sprint on the same template
(Pilot 4, u-bryanphan, identical dev dataset): nearly every coin rugs,
so the edge is not in riding winners but in buying few, cheap, filtered
launches and leaving fast. There the sniper lost only -0.40 SOL while
momentum lost -9.61 SOL and reversion -3.90 SOL — and the sniper's loss
was almost entirely fee drag (~0.5 SOL over ~350 coins at 0.1 SOL a
stake). This bot attacks the fee drag directly: trade far fewer coins,
only the ones whose opening tape already shows demand.

## Entry (age 1–3 slots after create)

A launch is bought (0.12 SOL, one buy per coin, max 5 open positions)
only if ALL of these hold:

- real SOL reserve 0.3–30
- creator's own buy in the create slot at most 1 SOL
- 3–4 distinct non-creator buyers so far
- no non-creator sell yet (the tape is one-sided buying)
- creator has not sold
- traction: price at least 10% above launch price (virtual quote
  reserves >= 110% of the create value)

## Exits

- take profit +12% over cost basis (cost + tx fees paid)
- stop loss -5%
- never hold past 5 slots
- trailing exit: once a position is +8% over basis, exit if it falls
  4% below its peak value
- out at once when the creator sells
- a CompleteEvent ends the coin

## Sweep on the dev window (kit grade-local, process driver)

| config | net PnL | coins | win rate | drawdown |
|---|---|---|---|---|
| V1: age 1–4, >=2 buyers, traction >=0% | -0.316 SOL | 142 | 12.7% | 3.2% |
| V2: V1 + TP8/SL4/hold4 | -0.313 SOL | 142 | 12.7% | 3.2% |
| V3: age 1–3, >=3 buyers, no sells, traction +5% | -0.178 SOL | 64 | 15.6% | 1.9% |
| **V4 (chosen): V3 + traction +10%** | **-0.165 SOL** | **47** | **17.0%** | **1.7%** |
| V5: V4 + TP20/hold8 | -0.209 SOL | 47 | 14.9% | 2.1% |

Exit tweaks barely move the score (V1 vs V2 are nearly identical):
most losers rug straight through any tight stop. Selection is the
lever: each tightening step (V1 -> V3 -> V4) cuts the coin count and
improves net PnL. Letting runners run longer (V5) gives the gains
back. V4 was run twice: byte-identical results
(result_sha256 bf5788e3bfcc7427986daf4756d9667e8937fe1e08ae9d4de4f9df470079e467).

## Practice-window result (local grade, exact harness)

V4 (chosen):

- Net PnL **-0.16 SOL**, max drawdown **1.7%**
- **94 fills, 47 distinct coins**, 47 round trips, win rate 17.0%
- Fees 0.086 SOL (0.076 curve + 0.010 tx); at 2x fees net PnL -0.25 SOL
- Guardrails met: 47 coins hold a round trip >= 0.01 SOL, drawdown ok
- Top 3 coins contribute 65% of gains; without them net is -0.22 SOL

## Honest caveat

V1 is still below hold-cash (net PnL < 0), so it is not prize-eligible
yet on the dev window — but it is a large step from Pilot 4's -0.40 SOL
on the same data (-0.40 -> -0.16), with drawdown down from 4.5% to
1.7% and fees down from ~0.5 SOL to ~0.09 SOL. The remaining loss is
selection, not fees: 83% of trades still lose, and the gains
concentrate in 3 coins. The final window is fresh unseen data, so the
dev score is a guide, not a verdict. Iteration 2 directions: sweep
traction +15% / MIN_BUYERS 4, try a buy-volume-share filter (buyers'
SOL vs total tape), and run grade-local --stress to check the score is
not leaning on a few coins.

## What it does not do

No fitted model, no lookahead (only events already seen), no network,
no randomness, no clock, no files. All money math is exact integer
lamports. Prices are float ratios of the exact integer reserves the
harness sends.
