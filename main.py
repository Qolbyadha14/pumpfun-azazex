"""Pump.fun Paper Sprint bot v1 (u-azazex): selective launch sniper with
a traction filter and a trailing exit.

Why this shape, from the previous sprint on the same template (Pilot 4,
u-bryanphan, identical dev dataset): the kit momentum pilot lost -9.61
SOL and reversion -3.90 SOL, while a launch sniper lost only -0.40 SOL.
Nearly every coin rugs, so the edge is not in riding winners — it is in
buying few, cheap, filtered launches and leaving fast. The v1 loss in
that sprint was almost entirely fee drag (~0.5 SOL over ~350 coins at a
0.1 SOL stake): gross edge near zero. This bot therefore attacks the fee
drag directly instead of chasing bigger winners:

1. TIGHTER ENTRY. A launch is bought only after at least one slot of
   tape (age 1-3), only if the tape already shows real demand: at least
   3 distinct non-creator buyers, at most 4, no non-creator sell yet,
   the creator's own buy at most 1 SOL, the creator has not sold, real
   SOL reserve 0.3-30, and the price sits at least 10% above its launch
   price (virtual quote reserves at decision >= 110% of create).
   Launches already being dumped in their first slots are skipped
   outright.
2. SMALL, FLAT STAKE. 0.12 SOL per coin, one buy per coin, at most 5
   open positions. No averaging down, no second buy.
3. FAST EXITS. Take profit +12%, stop loss -5%, never hold past 5
   slots, leave at once when the creator sells, and a trailing exit:
   once a position is +8% over its cost basis, exit if it falls 4%
   below its peak value. The trailing exit keeps the rare runner's
   gain instead of giving it back to the rug.

Guardrail: a prize needs a round trip of at least 0.01 SOL on each of
at least 20 coins and net PnL above 0 SOL. The sniper trades far more
than 20 coins, so the guardrail is cleared by the main strategy itself
— no probe round trips are needed. Max drawdown must stay under 50%.

Deterministic by construction: no clock, no randomness, no network, no
files. All money math is exact integer lamports; iteration is only over
insertion-ordered dicts fed by the batch stream, so two executions
produce byte-identical action logs.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line)

LAMPORTS = 1_000_000_000
FEE_BPS = 125        # curve fee: protocol 95 bps + creator 30 bps
BPS = 10_000

# --- entry: launch window, rug filter, traction filter ---
MIN_AGE = 1          # youngest age (slots since create) at which a buy is allowed
MAX_AGE = 3          # oldest age at which a first buy may still be decided
STAKE = 120_000_000  # lamports to aim for per coin in total (0.12 SOL)
MIN_BUY = 5_000_000  # smallest single buy worth paying the tx fee for
MIN_REAL_SOL = 300_000_000    # real SOL reserve window at decision time
MAX_REAL_SOL = 30_000_000_000
MAX_DEV_BUY = 1_000_000_000   # creator's own buys in the create slot, at most
MIN_BUYERS = 3       # distinct non-creator buyers before entry, at least
MAX_BUYERS = 4       # distinct non-creator buyers before entry, at most
TRACTION_BPS = 1000  # price must be at least this far above launch price (10%)
BUY_SLIP_BPS = 10_000
# --- exits ---
TP_BPS = 1200        # exit when value is this much over cost (12%)
SL_BPS = 500         # exit when value is this much under cost (5%)
MAX_HOLD = 5         # exit after holding this many slots
TRAIL_ARM_BPS = 800  # arm the trailing exit once value is this far over basis (8%)
TRAIL_DROP_BPS = 400  # exit when value falls this far below its peak (4%)


class Coin:
    __slots__ = ("mint", "create_slot", "creator", "dev_buy", "trades",
                 "buyers", "dev_sold", "last_trade_slot", "buys_sent",
                 "spent_sent", "done", "complete", "create_vq", "sells")

    def __init__(self, mint, create_slot, creator, create_vq):
        self.mint = mint
        self.create_slot = create_slot
        self.creator = creator
        self.dev_buy = 0
        self.trades = 0
        self.buyers = set()
        self.dev_sold = False
        self.last_trade_slot = create_slot
        self.buys_sent = 0
        self.spent_sent = 0
        self.done = False
        self.complete = False
        self.create_vq = create_vq
        self.sells = 0


class Held:
    __slots__ = ("opened_slot", "tx_paid", "dev_sold_at_open", "peak_value")

    def __init__(self, opened_slot, tx_paid, dev_sold_at_open):
        self.opened_slot = opened_slot
        self.tx_paid = tx_paid
        self.dev_sold_at_open = dev_sold_at_open
        self.peak_value = 0


coins = {}   # mint -> Coin, first-seen order
held = {}    # mint -> Held


def sell_value(tokens, vq, vt):
    """What selling `tokens` against (vq, vt) would pay after curve fees."""
    if tokens <= 0 or vt <= 0:
        return 0
    q = (tokens * vq) // (vt + tokens)
    return q - (q * FEE_BPS + BPS - 1) // BPS



def on_batch(state, batch):
    slot = batch["slot"]
    # --- read events into coin tapes ---
    for e in batch["events"]:
        if e["event"] == "CreateEvent":
            coins[e["mint"]] = Coin(e["mint"], e["slot"], e["creator"],
                                    int(e["virtual_quote_reserves"]))
        elif e["event"] == "TradeEvent":
            c = coins.get(e["mint"])
            if c is None:
                continue
            sol = int(e["sol_amount"])
            c.trades += 1
            c.last_trade_slot = e["slot"]
            is_dev = e["user"] == c.creator
            if e["is_buy"]:
                if is_dev and e["slot"] == c.create_slot:
                    c.dev_buy += sol
                elif not is_dev:
                    c.buyers.add(e["user"])
            elif is_dev:
                c.dev_sold = True
            else:
                c.sells += 1
        else:  # CompleteEvent
            c = coins.get(e["mint"])
            if c is not None:
                c.complete = True
                c.done = True

    marks = {}
    for m in batch["marks"]:
        marks[m["mint"]] = (int(m["virtual_quote_reserves"]),
                            int(m["virtual_token_reserves"]))

    # --- fold fills: track tx fees paid per held position ---
    for f in batch["fills"]:
        if f["client_id"].startswith("_"):
            held.pop(f["mint"], None)
            continue
        h = held.get(f["mint"])
        if h is not None and f["status"] != "rejected":
            h.tx_paid += int(f["tx_fee_lamports"])
        if (f["side"] == "buy" and f["status"] == "filled"
                and f["mint"] not in held):
            c = coins.get(f["mint"])
            held[f["mint"]] = Held(f["slot"], int(f["tx_fee_lamports"]),
                                   c.dev_sold if c is not None else False)
    for mint in list(held):
        if mint not in state.positions:
            pending = any(po.order["mint"] == mint
                          for po in state.pending.values())
            if not pending:
                held.pop(mint)

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports()

    # --- exits first ---
    for mint, pos in state.positions.items():
        if len(orders) >= cap:
            break
        selling = any(po.order["mint"] == mint and po.order["side"] == "sell"
                      for po in state.pending.values())
        if selling:
            continue
        h = held.get(mint)
        if h is None:
            h = Held(slot, tx, False)
            held[mint] = h
        mk = marks.get(mint)
        if mk is None:
            cv = state.curves.get(mint)
            if cv is None:
                continue
            mk = (cv.virtual_quote_reserves, cv.virtual_token_reserves)
        value = sell_value(int(pos.token_amount), mk[0], mk[1]) - tx
        basis = int(pos.cost_lamports) + h.tx_paid
        if value > h.peak_value:
            h.peak_value = value
        exit_now = False
        if basis > 0:
            if value * BPS >= basis * (BPS + TP_BPS):
                exit_now = True
            if value * BPS <= basis * (BPS - SL_BPS):
                exit_now = True
            # trailing exit: armed at +8%, fires on a 4% fall from peak
            if (h.peak_value * BPS >= basis * (BPS + TRAIL_ARM_BPS)
                    and value * BPS <= h.peak_value * (BPS - TRAIL_DROP_BPS)):
                exit_now = True
        if slot - h.opened_slot >= MAX_HOLD:
            exit_now = True
        c = coins.get(mint)
        if c is not None and c.dev_sold and not h.dev_sold_at_open:
            exit_now = True
        if not exit_now:
            continue
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": pos.token_amount,
                       "max_slippage_bps": 10_000})
        if c is not None:
            c.done = True

    # --- entries: launches passing the rug + traction filters ---
    free = state.free_cash_lamports() - tx * len(orders)
    open_count = state.committed_position_count()
    for c in coins.values():
        if len(orders) >= cap:
            break
        if c.done or c.complete:
            continue
        age = slot - c.create_slot
        if c.buys_sent == 0 and age > MAX_AGE:
            c.done = True
            continue
        if age < MIN_AGE:
            continue
        if c.buys_sent > 0:
            continue
        if open_count >= state.hello["caps"]["max_open_positions"]:
            continue
        if c.dev_sold:
            c.done = True
            continue
        curve = state.curves.get(c.mint)
        if curve is None or curve.complete:
            continue
        rq = curve.real_quote_reserves
        if rq < MIN_REAL_SOL or rq > MAX_REAL_SOL:
            continue
        if c.dev_buy > MAX_DEV_BUY:
            continue
        n_buyers = len(c.buyers)
        if n_buyers < MIN_BUYERS or n_buyers > MAX_BUYERS:
            continue
        # no non-creator sell yet: the tape is one-sided buying so far
        if c.sells > 0:
            continue
        # traction: price must sit at least TRACTION_BPS above launch price
        if curve.virtual_quote_reserves * BPS < c.create_vq * (BPS + TRACTION_BPS):
            continue
        room = STAKE - c.spent_sent
        if room < MIN_BUY:
            continue
        max_buy = state.max_buy_lamports(c.mint)
        amount = room if room < max_buy else max_buy
        if amount < MIN_BUY:
            continue
        if free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": c.mint,
                       "quote_lamports": amount,
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        c.buys_sent += 1
        c.spent_sent += amount
        open_count += 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
