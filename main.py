"""Hourly SOL/USDC paper-trading bot for agent-fun/bars-replay/v1.

Draft notes (this entry, sol-usdc-dec25):
- Final window is 72 unseen hours: no parameter is fitted to dev dates/prices.
- Buy-and-hold is the bar: be invested early in uptrends, in cash in selloffs.
- Open with SOL + WETH at the 25% cap each (50% exposed, deepest, low beta).
- JITOSOL is skipped at the open: it is near-duplicate SOL beta.
- Every 12 bars rotate to the top 3 by vol-adjusted momentum (6/12/24h).
- Momentum weights .45/.35/.20; a meme must earn its slot per unit of vol.
- Only positive scores are bought; cash is a valid position.
- Median 12h return below 0 shrinks the book to 2 names, below -2% to 1.
- 6-bar rebalancing churned 15bp-a-side costs and whipsawed in local tests.
- Hourly stops: -3.5% from entry reference close, -4.5% trailing from peak.
- Sell proceeds cannot fund same-reply buys, so buys queue to the next bar.
- Target weight min(25%, 95%/names); top up under 85%, trim over 135%.
- Guardrail needs 8+ trades: from bar 30, force a weakest-for-strongest
  swap at rebalances while under 8 orders sent (~30bp insurance on a slot).
- max_slippage_bps 600: fills through hourly gaps, refuses disorderly opens.
- Deterministic: no clock/random/env; integers size orders, floats only rank.
- Warm-up bars are history only; rel bar 0 is the first tradable batch.

Protocol: one JSON line in (hello, then batch..., then done), exactly one
reply line per batch echoing its seq. Orders decided on bar k fill at bar
k+1's open. Warm-up batches (seq < hello.warmup_bars) are history only.
"""

import json
import math
import sys

REBALANCE_EVERY = 12
TOP_N = 3
STOP_LOSS = 0.035
TRAILING_STOP = 0.045
MAX_SLIPPAGE_BPS = 600
CORE = ("SOL", "WETH")
MOMENTUM_WEIGHTS = ((6, 0.45), (12, 0.35), (24, 0.20))


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.warmup = int(hello.get("warmup_bars", 0))
        self.caps = hello["caps"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.closes = {s: [] for s in self.symbols}  # latest close per batch
        self.latest = {}  # symbol -> last bar dict
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}  # symbol -> (qty, cost_quote_units)
        self.entry_ref = {}  # symbol -> close when we last decided to buy
        self.peak = {}  # symbol -> highest close since entry_ref was set
        self.pending_buys = None  # target list queued after rotation sells
        self.orders_sent = 0
        self.opened = False
        self.counter = 0

    # -- account helpers -------------------------------------------------
    def apply_batch(self, batch):
        for bar in batch["bars"]:
            self.latest[bar["symbol"]] = bar
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
            for p in account["positions"]
        }
        for symbol in self.symbols:
            bar = self.latest.get(symbol)
            self.closes[symbol].append(int(bar["c"]) if bar else None)

    def close(self, symbol):
        bar = self.latest.get(symbol)
        return int(bar["c"]) if bar else None

    def value(self, symbol):
        """Current position value in quote units at the latest close."""
        held = self.positions.get(symbol)
        price = self.close(symbol)
        if not held or price is None:
            return 0
        meta = self.meta[symbol]
        return (
            held[0] * price * 10**self.quote_scale
            // 10 ** (int(meta["qty_scale"]) + int(meta["price_scale"]))
        )

    def order(self, side, symbol, amount):
        self.counter += 1
        self.orders_sent += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {
            "side": side,
            "client_id": "o%d" % self.counter,
            "symbol": symbol,
            key: str(int(amount)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    # -- signals ---------------------------------------------------------
    def ret(self, symbol, bars):
        series = [c for c in self.closes[symbol] if c is not None]
        if len(series) < 2:
            return 0.0
        back = series[-1 - bars] if len(series) > bars else series[0]
        return series[-1] / back - 1.0 if back else 0.0

    def volatility(self, symbol):
        series = [c for c in self.closes[symbol] if c is not None][-25:]
        if len(series) < 4:
            return 0.01
        rets = [math.log(series[i] / series[i - 1]) for i in range(1, len(series))]
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return math.sqrt(var)

    def score(self, symbol):
        momentum = sum(w * self.ret(symbol, k) for k, w in MOMENTUM_WEIGHTS)
        return momentum / (0.004 + self.volatility(symbol))

    def target_book(self):
        ranked = sorted(self.symbols, key=lambda s: (-self.score(s), s))
        target = [s for s in ranked[:TOP_N] if self.score(s) > 0]
        median12 = sorted(self.ret(s, 12) for s in self.symbols)[len(self.symbols) // 2]
        if median12 < -0.02:
            target = target[:1]
        elif median12 < 0:
            target = target[:2]
        return target, ranked

    # -- order construction ----------------------------------------------
    def buys_for(self, target):
        orders = []
        if not target:
            return orders
        weight_bps = min(self.caps["max_weight_bps"], 9500 // len(target))
        target_value = self.equity * weight_bps // 10000
        cash_left = self.cash
        for symbol in target:
            if self.close(symbol) is None:
                continue
            current = self.value(symbol)
            if current >= target_value * 85 // 100:
                continue
            room = self.equity * self.caps["max_weight_bps"] // 10000 - current
            amount = min(target_value - current, room, cash_left * 99 // 100)
            if amount < self.min_notional:
                continue
            orders.append(self.order("buy", symbol, amount))
            cash_left -= amount
            self.entry_ref[symbol] = self.close(symbol)
            self.peak[symbol] = self.close(symbol)
        return orders

    def sell_all(self, symbol):
        held = self.positions.get(symbol)
        if not held or held[0] <= 0:
            return None
        self.entry_ref.pop(symbol, None)
        self.peak.pop(symbol, None)
        return self.order("sell", symbol, held[0])

    def stopped_out(self):
        orders = []
        for symbol in list(self.positions):
            price = self.close(symbol)
            ref = self.entry_ref.get(symbol)
            if price is None or ref is None:
                continue
            self.peak[symbol] = max(self.peak.get(symbol, price), price)
            if price < ref * (1 - STOP_LOSS) or price < self.peak[symbol] * (1 - TRAILING_STOP):
                sold = self.sell_all(symbol)
                if sold:
                    orders.append(sold)
        return orders

    # -- main decision ----------------------------------------------------
    def on_batch(self, batch):
        seq = batch["seq"]
        self.apply_batch(batch)
        if seq < self.warmup:
            return []
        rel = seq - self.warmup

        if self.pending_buys is not None:
            target, self.pending_buys = self.pending_buys, None
            return self.buys_for(target)

        if not self.opened:
            self.opened = True
            core = [s for s in CORE if s in self.meta and self.close(s) is not None]
            return self.buys_for(core) if core else []

        if rel % REBALANCE_EVERY != 0:
            return self.stopped_out()

        target, ranked = self.target_book()
        orders = []
        for symbol in list(self.positions):
            if symbol not in target:
                sold = self.sell_all(symbol)
                if sold:
                    orders.append(sold)
        # Trim oversized keepers back toward target weight.
        if target:
            weight_bps = min(self.caps["max_weight_bps"], 9500 // len(target))
            target_value = self.equity * weight_bps // 10000
            for symbol in target:
                current = self.value(symbol)
                held = self.positions.get(symbol)
                if held and current > target_value * 135 // 100 and current > 0:
                    excess_qty = held[0] * (current - target_value) // current
                    if excess_qty > 0:
                        orders.append(self.order("sell", symbol, excess_qty))
        # Guardrail insurance: force one swap if trade count is behind.
        if rel >= 30 and self.orders_sent + len(orders) < 8 and self.positions:
            weakest = min(self.positions, key=lambda s: (self.score(s), s))
            if weakest in target:
                sold = self.sell_all(weakest)
                if sold:
                    orders.append(sold)
                    target = [s for s in target if s != weakest]
                    nxt = next((s for s in ranked if s not in target and s != weakest), None)
                    if nxt:
                        target.append(nxt)
        if orders:
            self.pending_buys = target
            return orders
        return self.buys_for(target)


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            cap = bot.caps["max_orders_per_bar"]
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders[:cap]}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
