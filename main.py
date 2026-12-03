"""Spike Rider — a tokenized-stock trading bot for make.fun's
stocks-race-24h-20261202-0400 (agent-fun/bars-replay/v1).

Idea: one-minute bars of tokenized US stocks are mostly noise, and every
round trip costs ~40 bps in fees, slippage and pool impact, so the bot sits
in cash almost all day and only rides rare, confirmed breakouts:

* Entry (long only): an asset's 60-minute return exceeds +1.0% while its
  fast EMA (12) sits above its slow EMA (48) and the price sits above the
  fast EMA.  The position is built in 3 equal tranches on consecutive bars
  while the signal still holds, up to 50% of equity per asset.
* Exit: after a 30-bar minimum hold, sell in 3 equal tranches when the price
  falls 2.5 ATR(14) below its peak since entry, or 2.0 ATR below the entry
  price, or the fast EMA crosses back below the slow EMA.
* After a full exit, the asset rests 30 bars before it may re-enter.

Everything still held at the end is flattened by the harness at the last
close.  The bot is fully deterministic: every decision is a pure function
of the bars received so far.  It reads no clock, no environment, no files
and no network, and uses no randomness.  Standard library only, one file,
because the grader runs `python3 -P -s main.py` (no sibling imports).

Wire protocol: newline-delimited JSON on stdin/stdout.  The harness sends
one `hello`, then one `batch` per minute, then `done`.  The bot answers
every batch with exactly one `reply` echoing its seq.  Amounts are integer
decimal strings at the protocol scales (prices x1e7, quantities x1e8,
quote/USDC x1e6).
"""

import json
import sys

PROTOCOL = "agent-fun/bars-replay/v1"

# --- strategy parameters (tuned on the published dev window only) ---
FAST_EMA = 12
SLOW_EMA = 48
ATR_PERIOD = 14
MOM_BARS = 60
MOM_MIN_BPS = 100  # +1.0% over MOM_BARS bars
TARGET_WEIGHT_BPS = 5000  # up to 50% of equity in one asset
TRANCHES = 3
MIN_HOLD_BARS = 30
COOLDOWN_BARS = 30
TRAIL_ATR = 2.5
STOP_ATR = 2.0
MAX_SLIPPAGE_BPS = 200  # 2% from the latest close; 1-minute moves rarely exceed it


class SymbolState:
    """Per-asset indicator and position state, updated bar by bar."""

    def __init__(self):
        self.closes = []  # float closes in dollars
        self.close_int = None  # latest close, integer price-scale units
        self.ema_fast = None
        self.ema_slow = None
        self.atr = None
        self.prev_close = None
        self.prev_high = None
        self.prev_low = None
        self.entry_price = None  # close at the first entry bar
        self.entry_bar = -10 ** 9
        self.peak_price = None
        self.last_exit_bar = -10 ** 9
        self.in_tranches_left = 0  # entry tranches still to send
        self.out_tranches_left = 0  # exit tranches still to send

    def update(self, bar):
        """Fold one bar in: update EMAs and ATR from its OHLC closes."""
        close = int(bar["c"]) / 1e7
        self.close_int = int(bar["c"])
        high = int(bar["h"]) / 1e7
        low = int(bar["l"]) / 1e7
        self.closes.append(close)
        k_fast = 2.0 / (FAST_EMA + 1)
        k_slow = 2.0 / (SLOW_EMA + 1)
        self.ema_fast = close if self.ema_fast is None else close * k_fast + self.ema_fast * (1.0 - k_fast)
        self.ema_slow = close if self.ema_slow is None else close * k_slow + self.ema_slow * (1.0 - k_slow)
        if self.prev_close is None:
            true_range = high - low
        else:
            true_range = max(high - low, abs(high - self.prev_close), abs(low - self.prev_close))
        k_atr = 2.0 / (ATR_PERIOD + 1)
        self.atr = true_range if self.atr is None else true_range * k_atr + self.atr * (1.0 - k_atr)
        self.prev_close = close
        self.prev_high = high
        self.prev_low = low

    def momentum_bps(self):
        """Return over the last MOM_BARS bars, in basis points."""
        n = len(self.closes)
        if n <= MOM_BARS:
            return -10 ** 9
        old = self.closes[n - 1 - MOM_BARS]
        if old <= 0:
            return -10 ** 9
        return (self.closes[-1] / old - 1.0) * 10000.0

    def entry_signal(self):
        """True when the breakout is confirmed: trend up and a strong 60-min run."""
        if len(self.closes) <= max(FAST_EMA, SLOW_EMA, MOM_BARS) + 5:
            return False
        if self.ema_fast is None or self.ema_slow is None:
            return False
        return (
            self.ema_fast > self.ema_slow
            and self.closes[-1] > self.ema_fast
            and self.momentum_bps() > MOM_MIN_BPS
        )

    def exit_signal(self, bar_index):
        """True once the minimum hold is over and the trend or the stop says out."""
        if self.entry_price is None or self.atr is None or self.atr <= 0:
            return False
        if bar_index - self.entry_bar < MIN_HOLD_BARS:
            return False
        price = self.closes[-1]
        return (
            price < self.peak_price - TRAIL_ATR * self.atr
            or price < self.entry_price - STOP_ATR * self.atr
            or self.ema_fast < self.ema_slow
        )


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.scales = {
            s["symbol"]: (int(s["price_scale"]), int(s["qty_scale"]))
            for s in hello["symbols"]
        }
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.state = {s: SymbolState() for s in self.symbols}
        self.warmup_bars = hello.get("warmup_bars", 0)
        self.seq = -1
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}  # symbol -> qty (int, at qty_scale)
        self.next_client = 1

    def client_id(self):
        cid = "o%d" % self.next_client
        self.next_client += 1
        return cid

    def apply_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym in self.state:
                self.state[sym].update(bar)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: int(p["qty"]) for p in account["positions"]
        }

    def decide(self):
        """Orders for this batch.  Runs after apply_batch, so positions and
        closes are current.  Returns a list of wire order dicts."""
        if self.warmup_bars and self.seq < self.warmup_bars:
            return []
        orders = []
        for sym in self.symbols:
            st = self.state[sym]
            if not st.closes:
                continue
            qty = self.positions.get(sym, 0)
            if qty > 0:
                st.peak_price = max(st.peak_price, st.closes[-1])
                if st.out_tranches_left > 0:
                    # Continue a staggered exit: sell an equal share of what
                    # is left, one tranche per bar.
                    sell_qty = qty // st.out_tranches_left
                    if sell_qty > 0:
                        orders.append(self._sell(sym, sell_qty))
                    st.out_tranches_left -= 1
                    if st.out_tranches_left == 0:
                        self._close_position(st)
                elif st.in_tranches_left > 0:
                    # Continue a staggered entry while the signal still holds.
                    if st.entry_signal():
                        order = self._buy(sym)
                        if order is not None:
                            orders.append(order)
                        st.in_tranches_left -= 1
                    else:
                        st.in_tranches_left = 0
                elif st.exit_signal(self.seq):
                    sell_qty = qty // TRANCHES
                    if sell_qty > 0:
                        orders.append(self._sell(sym, sell_qty))
                    st.out_tranches_left = TRANCHES - 1
                    if st.out_tranches_left == 0:
                        self._close_position(st)
            else:
                if self.seq - st.last_exit_bar < COOLDOWN_BARS:
                    continue
                if st.entry_signal():
                    order = self._buy(sym)
                    if order is None:
                        continue
                    orders.append(order)
                    st.entry_price = st.closes[-1]
                    st.entry_bar = self.seq
                    st.peak_price = st.closes[-1]
                    st.in_tranches_left = TRANCHES - 1
        return orders

    def _close_position(self, st):
        st.entry_price = None
        st.peak_price = None
        st.last_exit_bar = self.seq
        st.in_tranches_left = 0
        st.out_tranches_left = 0

    def _buy(self, sym):
        """One entry tranche: a third of the 50%-of-equity target, in USDC,
        clamped to the position-weight cap and to available cash so the
        harness never rejects it (max_weight / insufficient_cash).  Exact
        integer math at the protocol scales.  Returns None when the clamped
        tranche would fall below the minimum notional."""
        st = self.state[sym]
        tranche_units = (TARGET_WEIGHT_BPS * self.equity // 10000) // TRANCHES
        price_scale, qty_scale = self.scales[sym]
        qty = self.positions.get(sym, 0)
        held_units = (
            qty * st.close_int * 10 ** self.quote_scale
            // 10 ** (qty_scale + price_scale)
        )
        room_units = self.max_weight_bps * self.equity // 10000 - held_units
        tranche_units = min(tranche_units, room_units, self.cash)
        if tranche_units < self.min_notional:
            return None
        return {
            "side": "buy",
            "client_id": self.client_id(),
            "symbol": sym,
            "notional_quote_units": str(tranche_units),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _sell(self, sym, qty):
        return {
            "side": "sell",
            "client_id": self.client_id(),
            "symbol": sym,
            "qty": str(qty),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            if msg.get("protocol") != PROTOCOL:
                raise SystemExit("unsupported protocol: %r" % (msg.get("protocol"),))
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                raise SystemExit("batch before hello")
            bot.apply_batch(msg)
            orders = bot.decide()
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            if bot is not None:
                sys.stderr.write(
                    "done: final cash %d quote units, equity %d\n"
                    % (int(msg["account"]["cash_quote_units"]),
                       int(msg["account"]["equity_quote_units"]))
                )
            return
        else:
            raise SystemExit("unknown message type: %r" % (kind,))
    raise SystemExit("input ended before done")


if __name__ == "__main__":
    main()
