"""Deterministic paper-trading bot for the bars-replay/v1 hello/batch/orders wire.

Strategy (hourly bar data, long only, no leverage):
  * Every bar updates each symbol's close history from the batch.
  * Every 12 bars (after a 6-bar warm-up of history) the bot scores every
    symbol: medium-term momentum (12h and 24h log returns) and an EMA trend
    term, each normalised by realised volatility, minus a small short-term
    (6h) term so it prefers buying a dip inside an uptrend over chasing a
    spike that has already run.
  * The median score across the universe is the market regime.  Total
    exposure scales with it: mostly cash in a falling market, close to fully
    invested (subject to the per-symbol weight cap) in a rising one.  That
    asymmetry is what lets a long-only bot beat buy-and-hold in a drawdown
    without sitting out a rally.
  * The top four symbols scoring above a threshold share the exposure,
    sized by score tilt over the square root of volatility.  If nothing
    clears the threshold, two small probe positions in the least-bad names
    keep the bot trading (and ready to scale up) instead of going dormant.
  * Orders are only sent when a position is more than 3.5% of equity away
    from its target, which keeps fees from eating the edge.  Sells never
    fund buys in the same reply, so when a rotation needs the proceeds the
    bot re-checks on the next bar and tops up then.
"""

import json
import math
import sys

WARMUP_BARS = 6
REBALANCE_EVERY = 12
TOP_N = 4
SCORE_THRESHOLD = 0.35
BASE_EXPOSURE = 0.42
REGIME_GAIN = 0.38
MIN_EXPOSURE = 0.08
MAX_EXPOSURE = 0.96
PROBE_EXPOSURE = 0.14
BAND = 0.035
MAX_SLIPPAGE_BPS = 300


def log_return(history, bars):
    """Log return over the last `bars` closes (fewer if history is short)."""
    if len(history) < 2:
        return 0.0
    back = min(bars, len(history) - 1)
    return math.log(history[-1] / history[-1 - back])


def realised_vol(history):
    """Std-dev of hourly log returns over the last day, floored."""
    window = history[-25:]
    if len(window) < 4:
        return 0.008
    rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.002)


def ema(history, span):
    alpha = 2.0 / (span + 1)
    value = float(history[0])
    for price in history[1:]:
        value = alpha * price + (1.0 - alpha) * value
    return value


def score_symbol(history):
    """Volatility-normalised trend score; higher is more attractive."""
    vol = realised_vol(history)
    trend = math.log(ema(history, 6) / ema(history, 24)) if len(history) >= 12 else log_return(history, 6)
    score = (
        -0.5 * log_return(history, 6) / (vol * math.sqrt(6))
        + 1.0 * log_return(history, 12) / (vol * math.sqrt(12))
        + 0.5 * log_return(history, 24) / (vol * math.sqrt(24))
        + 0.5 * trend / (vol * 3.0)
    )
    return score, vol


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.max_weight = hello["caps"]["max_weight_bps"] / 10000.0
        self.warmup = hello.get("warmup_bars", 0)
        self.history = {s: [] for s in self.symbols}
        self.bars_seen = 0
        self.counter = 0
        self.force_next = False
        self.force_streak = 0

    def position_value(self, symbol, qty, price):
        meta = self.meta[symbol]
        return qty * price * 10 ** self.quote_scale / 10 ** (meta["qty_scale"] + meta["price_scale"])

    def decide(self, batch):
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        held = {p["symbol"]: int(p["qty"]) for p in account["positions"]}
        if equity <= 0:
            return []

        scores = {}
        vols = {}
        for symbol in self.symbols:
            if len(self.history[symbol]) >= 2:
                scores[symbol], vols[symbol] = score_symbol(self.history[symbol])
        if not scores:
            return []

        ranked = sorted(scores, key=lambda s: (-scores[s], s))
        ordered = sorted(scores.values())
        median = ordered[len(ordered) // 2] if len(ordered) % 2 else 0.5 * (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2])
        exposure = min(MAX_EXPOSURE, max(MIN_EXPOSURE, BASE_EXPOSURE + REGIME_GAIN * median))

        chosen = [s for s in ranked[:TOP_N] if scores[s] > SCORE_THRESHOLD]
        if not chosen:
            chosen = ranked[:2]
            exposure = min(exposure, PROBE_EXPOSURE)

        raw = {s: max(0.2, 1.0 + 0.5 * scores[s]) / math.sqrt(vols[s] * 100.0) for s in chosen}
        raw_total = sum(raw.values())
        target = {s: 0.0 for s in self.symbols}
        for symbol in chosen:
            target[symbol] = min(self.max_weight * 0.96, exposure * raw[symbol] / raw_total)

        sells = []
        buys = []
        for symbol in self.symbols:
            price = self.history[symbol][-1] if self.history[symbol] else None
            if price is None:
                continue
            qty = held.get(symbol, 0)
            current = self.position_value(symbol, qty, price) if qty else 0.0
            delta = target[symbol] * equity - current
            if abs(delta) <= BAND * equity:
                continue
            if delta < 0 and qty > 0:
                sell_qty = qty if target[symbol] == 0 else int(qty * min(1.0, -delta / current))
                if sell_qty > 0:
                    sells.append((symbol, sell_qty))
            elif delta > 0:
                buys.append((symbol, delta))

        orders = []
        for symbol, qty in sells:
            self.counter += 1
            orders.append({
                "side": "sell",
                "client_id": f"o{self.counter}",
                "symbol": symbol,
                "qty": str(qty),
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
        # Sell proceeds do not fund buys in the same reply: cap buys at cash
        # on hand and, if that clipped the rotation, top up on the next bar.
        budget = cash * 0.995
        wanted = sum(amount for _, amount in buys)
        scale = 1.0 if wanted <= budget or wanted == 0 else budget / wanted
        self.force_next = scale < 0.9 and self.force_streak < 3
        for symbol, amount in buys:
            notional = int(amount * scale)
            if notional <= 0:
                continue
            self.counter += 1
            orders.append({
                "side": "buy",
                "client_id": f"o{self.counter}",
                "symbol": symbol,
                "notional_quote_units": str(notional),
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
        return orders[: self.hello["caps"]["max_orders_per_bar"]]

    def on_batch(self, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.history:
                self.history[symbol].append(int(bar["c"]))
        self.bars_seen += 1
        if batch["seq"] < self.warmup:
            return []
        rejected = any(fill.get("status") == "rejected" for fill in batch.get("fills", []))
        scheduled = self.bars_seen > WARMUP_BARS and (self.bars_seen - WARMUP_BARS - 1) % REBALANCE_EVERY == 0
        if scheduled:
            self.force_streak = 0
        if not (scheduled or self.force_next or (rejected and self.force_streak < 3)):
            return []
        if self.force_next or rejected:
            self.force_streak += 1
        self.force_next = False
        return self.decide(batch)


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(message)
            out.write(json.dumps({"type": "reply", "seq": message["seq"], "orders": orders}) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
