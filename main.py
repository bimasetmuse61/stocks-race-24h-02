"""Burst-scalp + drift-rider bot for the stocks-race-24h competition.

Strategy (designed from the dev window's own microstructure, no copied code):

The four xStocks barely drift over a day, but their Solana pool prices move in
short bursts: a trade hits a pool, the price jumps, and further trades in the
same direction often follow for a few minutes (1-minute returns are positively
autocorrelated, strongest on NVDAX, the most volatile asset at ~9.4 bps/min).
A full round trip costs ~42 bps, so only jumps several times the 1-minute
volatility are worth chasing. Two independent legs per symbol:

1. BURST SCALP (NVDAX only): when the 2-minute log return exceeds 4.5x the
   1-minute volatility (~42 bps), buy 12.5% of equity. If another jump lands
   while the leg is open, pyramid in with another 12.5% (up to 3 adds, total
   NVDAX exposure capped at 50% of equity). Exit the whole leg after 10 bars,
   on a 25 bps 1-minute reversal, or on an 80 bps trailing stop from the peak
   close since entry.
2. DRIFT RIDER (NVDAX, QQQX, SPYX): when the 60-minute log return exceeds
   +100 bps, buy 25% of equity and ride the hourly trend. Exit when the
   60-minute return turns negative or on a 100 bps trailing stop.

TSLAX is excluded from the drift leg: on the dev window its hourly trends
reversed too often to cover the round-trip cost. QQQX/SPYX never triggered
the drift bar on the dev window, but a 100 bps hourly move is a multi-sigma
event for them, so the leg is live there too.

Legs are tracked only from the harness's own fills (client_id -> leg), so a
rejected order can never desynchronise the book. Everything is a pure
function of the bars: no clock, no randomness, no environment, no network.
The bot speaks agent-fun/bars-replay/v1 through the vendored kit shim.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- tuned constants (from offline backtests on the published dev window) ---
SCALP_SYMBOL = "NVDAX"
SCALP_VOL_BPS = 9.4          # NVDAX 1-minute volatility, bps
SCALP_JUMP_SIGMA = 4.5       # entry: 2-min return above this many sigmas
SCALP_FIRST_BPS = 1250       # first scalp buy, bps of equity
SCALP_ADD_BPS = 1250         # pyramid add, bps of equity
SCALP_MAX_ADDS = 3
SCALP_MAX_HOLD = 10          # bars from first entry
SCALP_STOP_BPS = 80          # trailing stop from peak close, bps
SCALP_REVERSAL_BPS = 25      # exit on a 1-min reversal of this size, bps

DRIFT_SYMBOLS = ("NVDAX", "QQQX", "SPYX")
DRIFT_ENTRY_BPS = 100        # 60-min log return above this, bps
DRIFT_SIZE_BPS = 2500        # drift buy, bps of equity
DRIFT_STOP_BPS = 100         # trailing stop from peak close, bps

MAX_SLIPPAGE_BPS = 300       # guard against gap fills, bps from latest close
BPS = 10000


class Leg:
    """One open leg: qty in raw units, peak close (raw price), entry seq, adds."""

    __slots__ = ("qty", "peak", "entry_seq", "adds", "closing")

    def __init__(self, qty, peak, entry_seq):
        self.qty = qty
        self.peak = peak
        self.entry_seq = entry_seq
        self.adds = 0
        self.closing = False


class Bot:
    def __init__(self):
        # closes[symbol] = list of int closes, one per bar actually received
        self.closes = {}
        # last bar time seen per symbol (bars can be absent for a minute)
        self.last_t = {}
        # legs[symbol] = {"scalp": Leg|None, "drift": Leg|None}
        self.legs = {}
        # client_id -> (symbol, leg_name, side) for orders awaiting their fill
        self.pending = {}

    # -- bookkeeping -------------------------------------------------------
    def _leg(self, symbol, name):
        entry = self.legs.setdefault(symbol, {"scalp": None, "drift": None})
        return entry[name]

    def _set_leg(self, symbol, name, leg):
        self.legs.setdefault(symbol, {"scalp": None, "drift": None})[name] = leg

    def _apply_fills(self, batch):
        """Fold the previous batch's fills into the legs. Only fills move legs."""
        for fill in batch.get("fills", []):
            cid = fill.get("client_id")
            info = self.pending.pop(cid, None)
            if info is None:
                continue
            symbol, name, side = info
            if fill.get("status") != "filled":
                # a rejected sell leaves the leg open again
                if side == "sell":
                    leg = self._leg(symbol, name)
                    if leg is not None:
                        leg.closing = False
                continue
            symbol, name, side = info
            qty = int(fill["qty"])
            price = int(fill["price"])
            if qty <= 0:
                continue
            if side == "buy":
                leg = self._leg(symbol, name)
                if leg is None:
                    self._set_leg(symbol, name, Leg(qty, price, batch["seq"]))
                else:
                    leg.qty += qty
                    leg.peak = max(leg.peak, price)
                    leg.adds += 1
            else:  # sell fills empty the whole leg
                leg = self._leg(symbol, name)
                if leg is not None and leg.qty <= qty:
                    self._set_leg(symbol, name, None)
                elif leg is not None:
                    leg.qty -= qty

    def _note_bars(self, batch):
        for bar in batch.get("bars", []):
            symbol = bar["symbol"]
            if self.last_t.get(symbol) == bar["t"]:
                continue
            self.last_t[symbol] = bar["t"]
            self.closes.setdefault(symbol, []).append(int(bar["c"]))

    def _refresh_peaks(self, state):
        for symbol, pair in self.legs.items():
            close = state.close(symbol)
            if close is None:
                continue
            for leg in pair.values():
                if leg is not None:
                    leg.peak = max(leg.peak, close)

    # -- signals -----------------------------------------------------------
    @staticmethod
    def _logret(closes, back):
        """Log return over the last `back` bars, in bps (float). None if too short."""
        if len(closes) <= back:
            return None
        return math.log(closes[-1] / closes[-1 - back]) * BPS

    def _decide(self, state, orders, planned):
        """Append this batch's orders. `planned` tracks buys already sized."""
        # --- exits first: free legs never fund buys of the same reply anyway,
        #     but selling first keeps the book unambiguous ---
        for symbol, pair in list(self.legs.items()):
            closes = self.closes.get(symbol, [])
            if len(closes) < 3:
                continue
            close = closes[-1]
            # scalp leg exit
            leg = pair["scalp"]
            if leg is not None and not leg.closing:
                rev1 = self._logret(closes, 1)
                held = state.seq - leg.entry_seq
                stop_hit = close < leg.peak * (1 - SCALP_STOP_BPS / BPS)
                if held >= SCALP_MAX_HOLD or stop_hit or (
                    rev1 is not None and rev1 < -SCALP_REVERSAL_BPS
                ):
                    orders.append(self._sell_order(state, symbol, "scalp", leg))
            # drift leg exit
            leg = pair["drift"]
            if leg is not None and not leg.closing:
                mom60 = self._logret(closes, 60)
                stop_hit = close < leg.peak * (1 - DRIFT_STOP_BPS / BPS)
                if stop_hit or (mom60 is not None and mom60 < 0):
                    orders.append(self._sell_order(state, symbol, "drift", leg))

        # --- scalp entries / pyramid adds (NVDAX only) ---
        symbol = SCALP_SYMBOL
        closes = self.closes.get(symbol, [])
        if len(closes) > 2 and not state.warming_up:
            jump = self._logret(closes, 2)
            leg = self._leg(symbol, "scalp")
            if jump is not None and jump > SCALP_JUMP_SIGMA * SCALP_VOL_BPS:
                if leg is None:
                    self._buy_order(state, orders, planned, symbol, "scalp",
                                    SCALP_FIRST_BPS)
                elif not leg.closing and leg.adds < SCALP_MAX_ADDS:
                    self._buy_order(state, orders, planned, symbol, "scalp",
                                    SCALP_ADD_BPS)

        # --- drift entries ---
        for symbol in DRIFT_SYMBOLS:
            closes = self.closes.get(symbol, [])
            if len(closes) <= 60 or state.warming_up:
                continue
            if self._leg(symbol, "drift") is not None:
                continue
            mom60 = self._logret(closes, 60)
            if mom60 is not None and mom60 > DRIFT_ENTRY_BPS:
                self._buy_order(state, orders, planned, symbol, "drift",
                                DRIFT_SIZE_BPS)

    # -- order builders ----------------------------------------------------
    def _buy_order(self, state, orders, planned, symbol, name, size_bps):
        equity = state.equity
        if equity <= 0:
            return
        spend = size_bps * equity // BPS
        # weight_room counts filled positions only: subtract buys already
        # sent this reply (or still in flight) so two adds cannot overshoot
        # the 50% cap together.
        room = state.weight_room(symbol) - planned[1].get(symbol, 0)
        spend = min(spend, room, state.cash - planned[0])
        if spend < 1_000_000:  # below the 1 USDC minimum notional
            return
        cid = state.client_id()
        self.pending[cid] = (symbol, name, "buy")
        planned[0] += spend
        planned[1][symbol] = planned[1].get(symbol, 0) + spend
        orders.append({
            "side": "buy",
            "client_id": cid,
            "symbol": symbol,
            "notional_quote_units": spend,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })

    def _sell_order(self, state, symbol, name, leg):
        leg.closing = True
        cid = state.client_id()
        self.pending[cid] = (symbol, name, "sell")
        return {
            "side": "sell",
            "client_id": cid,
            "symbol": symbol,
            "qty": leg.qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    # -- protocol callbacks --------------------------------------------------
    def on_batch(self, state, batch):
        self._apply_fills(batch)
        self._note_bars(batch)
        self._refresh_peaks(state)
        if state.warming_up:
            return []
        orders = []
        planned = [0, {}]  # [cash committed, {symbol: notional committed}]
        self._decide(state, orders, planned)
        return orders


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
