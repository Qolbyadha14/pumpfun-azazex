"""Pump.fun Paper Sprint (u-azazex) -- selective launch sniper, config V4.

One idea: nearly every pump.fun coin rugs, so the edge is not riding
winners but buying few, cheap, filtered launches and leaving fast. We
buy 0.12 SOL of a launch at age 1-3 slots only when the opening tape
already shows real demand -- several distinct buyers, no sells yet, the
creator behaving, price already up 10% from launch -- then exit on
take-profit, stop-loss, a 5-slot hold cap, a trailing exit, or the
moment the creator sells.

Deterministic, standard library only: no network, no randomness, no
clock, no files. Money math is exact integer lamports; prices are
float ratios of the exact integer reserves the harness sends.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot

LAMPORTS_PER_SOL = 1_000_000_000
BUY_LAMPORTS = 120_000_000            # 0.12 SOL per launch
MIN_BUY_LAMPORTS = 10_000_000         # 0.01 SOL: smallest round trip that counts
MAX_OPEN = 5                          # harness cap on open positions
BUY_AGE_MIN = 1                       # buy only at age 1-3 slots after create
BUY_AGE_MAX = 3
RESERVE_MIN = 300_000_000             # 0.3 SOL real quote reserve
RESERVE_MAX = 30_000_000_000          # 30 SOL real quote reserve
DEV_BUY_MAX = 1_000_000_000           # 1 SOL: creator's own buy in the create slot
MIN_BUYERS = 3                        # distinct non-creator buyers so far
MAX_BUYERS = 4
TRACTION_NUM = 11                     # price >= 110% of launch
TRACTION_DEN = 10
TAKE_PROFIT_NUM = 112                 # +12% over cost basis
TAKE_PROFIT_DEN = 100
STOP_LOSS_NUM = 95                    # -5% under cost basis
STOP_LOSS_DEN = 100
MAX_HOLD_SLOTS = 5                    # never hold past 5 slots
TRAIL_ARM_NUM = 108                   # +8% arms the trailing exit
TRAIL_ARM_DEN = 100
TRAIL_FALL_NUM = 96                   # exit on a 4% fall from the peak
TRAIL_FALL_DEN = 100
SLIPPAGE_BPS = 1000


class Tape:
    """What the opening tape of one coin has shown so far.

    Fed from the batch events in arrival order. Only events already
    seen count: no lookahead, ever.
    """

    __slots__ = ("mint", "creator", "created_slot", "create_vqr",
                 "buyers", "dev_buy_lamports", "noncreator_sold",
                 "dev_sold", "bought")

    def __init__(self, mint, creator, created_slot, create_vqr):
        self.mint = mint
        self.creator = creator
        self.created_slot = created_slot
        self.create_vqr = create_vqr
        self.buyers = set()
        self.dev_buy_lamports = 0
        self.noncreator_sold = False
        self.dev_sold = False
        self.bought = False

    def on_trade(self, event):
        user = event["user"]
        if user == self.creator:
            if event["is_buy"]:
                if event["slot"] == self.created_slot:
                    self.dev_buy_lamports += int(event["sol_amount"])
            else:
                self.dev_sold = True
        elif event["is_buy"]:
            self.buyers.add(user)
        else:
            self.noncreator_sold = True


class Sniper:
    """The V4 sniper: one entry filter, five exit rules, nothing else."""

    def __init__(self):
        self.tapes = {}      # mint -> Tape, in first-seen order
        self.peaks = {}      # mint -> peak value (lamports, float) once trailing armed
        self.buy_slots = {}  # mint -> slot the position was first reported

    def _on_event(self, event):
        kind = event["event"]
        mint = event["mint"]
        if kind == "CreateEvent":
            if mint not in self.tapes:
                self.tapes[mint] = Tape(
                    mint, event["creator"], event["slot"],
                    int(event["virtual_quote_reserves"]))
        elif kind == "TradeEvent":
            tape = self.tapes.get(mint)
            if tape is not None:
                tape.on_trade(event)
        # CompleteEvent: the shim marks the curve complete; the harness
        # closes the coin itself, so there is nothing to track here.

    @staticmethod
    def _price(curve):
        """Current price in lamports per token, as a float ratio."""
        if curve.virtual_token_reserves <= 0:
            return 0.0
        return curve.virtual_quote_reserves / curve.virtual_token_reserves

    def _value(self, holding, curve):
        """Current value of a holding in lamports (float)."""
        return holding.token_amount * self._price(curve)

    @staticmethod
    def _sell(mint, holding):
        return {"side": "sell", "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SLIPPAGE_BPS}

    def _may_buy(self, state, mint):
        """True only when every V4 entry condition holds right now."""
        tape = self.tapes.get(mint)
        if tape is None or tape.bought:
            return False
        age = state.slot - tape.created_slot
        if age < BUY_AGE_MIN or age > BUY_AGE_MAX:
            return False
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return False
        if not RESERVE_MIN <= curve.real_quote_reserves <= RESERVE_MAX:
            return False
        if tape.dev_buy_lamports > DEV_BUY_MAX:
            return False
        if not MIN_BUYERS <= len(tape.buyers) <= MAX_BUYERS:
            return False
        if tape.noncreator_sold or tape.dev_sold:
            return False
        if TRACTION_DEN * curve.virtual_quote_reserves < TRACTION_NUM * tape.create_vqr:
            return False
        if mint in state.positions:
            return False
        return True

    def _exits_for(self, state, mint, holding):
        """Sell orders for one held position, or [] to keep holding."""
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return []
        for pending in state.pending.values():
            if pending.order["side"] == "sell" and pending.order["mint"] == mint:
                return []  # a sell is already on its way; never double-sell
        tape = self.tapes.get(mint)
        if tape is not None and tape.dev_sold:
            return [self._sell(mint, holding)]
        value = self._value(holding, curve)
        cost = holding.cost_lamports
        if value * TAKE_PROFIT_DEN >= cost * TAKE_PROFIT_NUM:
            return [self._sell(mint, holding)]
        if value * STOP_LOSS_DEN <= cost * STOP_LOSS_NUM:
            return [self._sell(mint, holding)]
        buy_slot = self.buy_slots.get(mint)
        if buy_slot is not None and state.slot - buy_slot >= MAX_HOLD_SLOTS:
            return [self._sell(mint, holding)]
        peak = self.peaks.get(mint)
        if peak is None:
            if value * TRAIL_ARM_DEN >= cost * TRAIL_ARM_NUM:
                self.peaks[mint] = value
        elif value > peak:
            self.peaks[mint] = value
        elif value * TRAIL_FALL_DEN <= peak * TRAIL_FALL_NUM:
            return [self._sell(mint, holding)]
        return []

    def on_batch(self, state, batch):
        for event in batch["events"]:
            self._on_event(event)
        for mint in state.positions:
            if mint not in self.buy_slots:
                # First batch the position is reported: the buy has
                # filled by now, so the hold clock starts here.
                self.buy_slots[mint] = state.slot
        orders = []
        for mint, holding in list(state.positions.items()):
            orders.extend(self._exits_for(state, mint, holding))
        buys = 0
        for mint in list(self.tapes):
            if state.committed_position_count() + buys >= MAX_OPEN:
                break
            if not self._may_buy(state, mint):
                continue
            curve = state.curves[mint]
            amount = min(BUY_LAMPORTS, state.max_buy_lamports(mint))
            if amount < MIN_BUY_LAMPORTS:
                continue
            self.tapes[mint].bought = True
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            buys += 1
        return orders


makefun_bot.run(Sniper().on_batch)
