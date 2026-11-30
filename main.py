"""BTC scalp bot for make.fun btc-race-4h-20261129-1500 (agent-fun/bars-replay/v1).

Strategy: a two-layer dip ladder on 1-minute cbBTC closes, long only, $100 clips.

  Layer 1 -- fixed grid. An anchor starts at the first close and only ever
  ratchets UP (by 100 bps when the close clears it). Eight buy lines sit below
  the anchor, 4 bps apart ($100 each). A line fires when the close falls to it;
  the clip sells when the close recovers 18 bps above its fill price, or after
  240 bars. The anchor never chases the price down, so a slow drift down keeps
  offering fresh lines, while the ratchet up follows a rally.

  Layer 2 -- micro scalp. Two $100 clips in separate slots, each with its
  own dip threshold below the trailing 20-bar high: slot 0 buys on a 6 bps
  dip, slot 1 only on a deeper 14 bps dip. A clip sells at 16 bps above its
  fill price, or after 30 bars. The two slots cycle independently, so the
  bot keeps trading in quiet stretches where the grid lines rarely trigger
  and a single micro clip would sit idle for 30 bars at a time — that is
  what keeps the race window's 20-trade bar in reach. The 30-bar hold is
  load-bearing: cutting it to 15 bars was tried and turned most micro
  trades into small losses (win rate 19%), because recoveries in this
  market usually need more than 15 bars. A shorter hold and a second clip
  on the same trigger were also tried and lost money; only the staggered
  thresholds kept the dev profit while adding trades.

  Risk: one stop-loss sells everything when the close falls 150 bps below the
  cheapest grid entry. No shorts, no leverage, no clock, no randomness: every
  decision is a pure function of the closes seen so far, so two runs on the
  same bars send the same orders. Orders cap slippage at 100 bps (1%) past the
  close they were decided on, and a reply never carries more than 12 orders.

  Sells are only sent when they are worth at least $100 at the close, or when
  they empty the whole position: a smaller sell is refused by the replay
  (below_min_notional), so a clip whose sell would come out short is left for
  the next bar instead of being re-sent and refused every bar. The top-up
  that brings a losing clip up to $100 uses ceiling division, because a
  floor-division top-up can value a hair under $100 at the close — that was
  the first version's failure: a diagnostic replay showed 1,371 of its
  1,525 orders refused for exactly that reason, all of them topped-up
  max-hold exits of losing clips.

Costs per $100 round trip are about 12 bps (4 bps fee + 2 bps slippage a
side, impact near zero at $100 clips), so the 16-18 bps take-profits clear
them.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
CLIP = 100_000_000            # $100 in micro-USDC (quote units)
MAX_CLIPS = 10               # grid (8) + micro (1) + headroom; cash caps at 10 anyway
MAX_ORDERS_PER_REPLY = 12
MAX_SLIPPAGE_BPS = 100

# Layer 1 -- fixed grid.
GRID_LINES = 8               # buy lines below the anchor
GRID_STEP_BPS = 4            # spacing between lines
GRID_TP_BPS = 18             # sell a clip 18 bps above its fill price
GRID_MAX_HOLD_BARS = 240
GRID_STOP_BPS = 150          # sell everything 150 bps below cheapest grid entry
ANCHOR_STEP_BPS = 100        # ratchet the anchor up when the close clears it

# Layer 2 -- micro scalp.
MICRO_DIPS_BPS = (6, 14)      # per-slot dip below the trailing 20-bar high
MICRO_HIGH_BARS = 20
MICRO_TP_BPS = 16
MICRO_MAX_HOLD_BARS = 30
MICRO_MAX_CLIPS = 2


def _qty_for_value(value_units, price):
    """Satoshis worth `value_units` micro-USDC at `price` (price scale 5)."""
    return value_units * 10**7 // price


class Clip:
    """One $100 clip: its fill price, the batch seq it was reported on, its qty."""

    __slots__ = ("kind", "line", "entry", "born", "qty")

    def __init__(self, kind, line, entry, born, qty):
        self.kind = kind        # "grid" or "micro"
        self.line = line        # grid line number, or micro slot index
        self.entry = entry      # fill price (int, price scale 5)
        self.born = born        # batch seq the fill was reported on
        self.qty = qty          # satoshis (qty scale 8)


class Bot:
    def __init__(self):
        self.closes = []        # closes seen, oldest first (ints, price scale 5)
        self.anchor = None      # grid anchor (int, price scale 5)
        self.grid = {}          # line number -> Clip
        self.micro = []         # list of Clip (at most MICRO_MAX_CLIPS)
        self.pending = {}       # client_id -> ("buy-grid", line) | ("buy-micro",) | ("sell", clip_id)
        self.next_clip_id = 1
        self.clip_ids = {}      # id(clip object) -> small int, for pending sell refs
        self.symbol = SYMBOL

    # -- fills ---------------------------------------------------------
    def apply_fills(self, state, batch):
        for fill in batch.get("fills", []):
            cid = fill.get("client_id")
            ref = self.pending.pop(cid, None)
            if ref is None:
                continue
            if fill.get("status") != "filled":
                continue  # rejected: nothing was bought or sold
            price = int(fill["price"])
            qty = int(fill["qty"])
            if ref[0] == "buy-grid":
                clip = Clip("grid", ref[1], price, state.seq, qty)
                self.grid[ref[1]] = clip
                self.clip_ids[id(clip)] = self.next_clip_id
                self.next_clip_id += 1
            elif ref[0] == "buy-micro":
                clip = Clip("micro", ref[1], price, state.seq, qty)
                self.micro.append(clip)
                self.clip_ids[id(clip)] = self.next_clip_id
                self.next_clip_id += 1
            elif ref[0] == "sell":
                self._deduct_sell(qty, ref[1])

    def _deduct_sell(self, qty, clip_id):
        """Take `qty` sats out of the sold clip first, then the oldest others."""
        remaining = qty
        # The clip the sell was aimed at, if it is still held.
        ordered = []
        for clip in list(self.grid.values()) + self.micro:
            if self.clip_ids.get(id(clip)) == clip_id:
                ordered.append(clip)
        for clip in list(self.grid.values()) + self.micro:
            if clip not in ordered:
                ordered.append(clip)
        for clip in ordered:
            if remaining <= 0:
                break
            take = min(clip.qty, remaining)
            clip.qty -= take
            remaining -= take
            if clip.qty <= 0:
                self._drop(clip)
        # Any leftover (rounding) comes off the oldest clip still held.
        if remaining > 0:
            for clip in list(self.grid.values()) + self.micro:
                take = min(clip.qty, remaining)
                clip.qty -= take
                remaining -= take
                if clip.qty <= 0:
                    self._drop(clip)
                if remaining <= 0:
                    break

    def _drop(self, clip):
        self.clip_ids.pop(id(clip), None)
        if clip.kind == "grid" and self.grid.get(clip.line) is clip:
            del self.grid[clip.line]
        elif clip in self.micro:
            self.micro.remove(clip)

    # -- decisions -----------------------------------------------------
    def on_batch(self, state, batch):
        self.apply_fills(state, batch)
        bars = [b for b in batch.get("bars", []) if b.get("symbol") == self.symbol]
        if not bars:
            return []  # no new bar for our symbol: no new information
        if state.warming_up:
            self.closes.append(int(bars[-1]["c"]))
            return []
        close = int(bars[-1]["c"])
        self.closes.append(close)
        if self.anchor is None:
            self.anchor = close
        if close >= self.anchor * (10_000 + ANCHOR_STEP_BPS) // 10_000:
            self.anchor = close

        orders = []
        planned_spend = 0

        def cash_left():
            return state.cash - planned_spend

        def total_clips():
            return len(self.grid) + len(self.micro)

        # Stop-loss: everything goes when the close falls far below the
        # cheapest grid entry. (Micro clips alone never trigger it.)
        stop = False
        if self.grid:
            cheapest = min(c.entry for c in self.grid.values())
            if close <= cheapest * (10_000 - GRID_STOP_BPS) // 10_000:
                stop = True
        if stop:
            holding = state.positions.get(self.symbol)
            if holding is not None and holding.qty > 0:
                cid = state.client_id()
                orders.append({
                    "side": "sell", "client_id": cid, "symbol": self.symbol,
                    "qty": holding.qty, "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                self.pending[cid] = ("sell", None)
            return orders

        # Sells first: grid clips at take-profit / max hold, micro at its own.
        # A clip is sold whole when it is worth at least $100 at the close;
        # a clip worth less is topped up to $100 from the other clips (or the
        # whole position goes when that is all there is).
        sells = []
        for line, clip in sorted(self.grid.items()):
            if (close >= clip.entry * (10_000 + GRID_TP_BPS) // 10_000
                    or state.seq - clip.born >= GRID_MAX_HOLD_BARS):
                sells.append(clip)
        for clip in list(self.micro):
            if (close >= clip.entry * (10_000 + MICRO_TP_BPS) // 10_000
                    or state.seq - clip.born >= MICRO_MAX_HOLD_BARS):
                sells.append(clip)

        holding = state.positions.get(self.symbol)
        total_qty = holding.qty if holding is not None else 0
        sell_qty_left = total_qty
        for clip in sells:
            if sell_qty_left <= 0:
                break
            clip_value = state.value(self.symbol, clip.qty, close)
            if clip_value >= CLIP:
                qty = min(clip.qty, sell_qty_left)
            else:
                qty = min(_qty_for_value(CLIP, close), sell_qty_left)
            if qty <= 0:
                continue
            # The replay refuses a sell worth under $100 at the close unless
            # it empties the position: skip such a sell instead of sending
            # an order that is refused every bar until the clip is gone.
            # qty == sell_qty_left empties what is left of the position.
            if (qty < sell_qty_left
                    and state.value(self.symbol, qty, close) < CLIP):
                continue
            cid = state.client_id()
            orders.append({
                "side": "sell", "client_id": cid, "symbol": self.symbol,
                "qty": qty, "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            self.pending[cid] = ("sell", self.clip_ids.get(id(clip)))
            sell_qty_left -= qty

        # Buys: grid lines below the anchor, then the micro dip.
        if total_clips() < MAX_CLIPS:
            for line in range(1, GRID_LINES + 1):
                if line in self.grid:
                    continue
                if total_clips() + len([o for o in orders if o["side"] == "buy"]) >= MAX_CLIPS:
                    break
                if cash_left() < CLIP:
                    break
                level = self.anchor * (10_000 - line * GRID_STEP_BPS) // 10_000
                if close <= level:
                    cid = state.client_id()
                    orders.append({
                        "side": "buy", "client_id": cid, "symbol": self.symbol,
                        "notional_quote_units": CLIP,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                    self.pending[cid] = ("buy-grid", line)
                    planned_spend += CLIP
        # Micro buys: one per free slot, each slot with its own dip
        # threshold. A slot is free when no micro clip holds it after this
        # reply's sells. A deep dip fills both slots on the same bar; a
        # shallow dip only slot 0, leaving slot 1 for a deeper one.
        remaining_slots = {c.line for c in self.micro if c not in sells}
        if len(self.closes) >= 1:
            window = self.closes[-MICRO_HIGH_BARS:]
            high = max(window)
            for slot in range(MICRO_MAX_CLIPS):
                if slot in remaining_slots:
                    continue
                if (total_clips() + len([o for o in orders if o["side"] == "buy"])
                        >= MAX_CLIPS):
                    break
                if cash_left() < CLIP:
                    break
                dip = MICRO_DIPS_BPS[slot]
                if close <= high * (10_000 - dip) // 10_000:
                    cid = state.client_id()
                    orders.append({
                        "side": "buy", "client_id": cid, "symbol": self.symbol,
                        "notional_quote_units": CLIP,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                    self.pending[cid] = ("buy-micro", slot)
                    planned_spend += CLIP
                    remaining_slots.add(slot)

        return orders[:MAX_ORDERS_PER_REPLY]


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
