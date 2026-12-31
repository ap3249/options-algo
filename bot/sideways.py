"""Second entry rule for the paper bot: buy a 5 minute index breakout. options_live.py is not modified.

install() (used by options_live_a.py and options_live_b.py) keeps the box_low rule as it is and adds:
  - the index breaks the high of the last 5 minutes -> at-the-money CE, the low -> PE
  - the premium has lifted 2 to 6% from its low of the last 3 minutes
  - target 6%, stop 6%, sold after 10 minutes at the latest, 3 minute pause afterwards
  - quantity: a stop loses about 2.75% of the capital
Its trades are saved with the normal ones; their exit reason starts with SIDEWAYS_.
Tested on 28-31 Dec 2026 only (range_test.py --candidate), so it is an experiment.
"""
from collections import deque

import options_live as bot

MINUTES, LIFT, TP, SL, HOLD_MIN, PAUSE_SEC, RISK = 5, 2.0, 6.0, 6.0, 10, 180, 0.0275


class Sideways:
    """Added in front of options_live.LiveEngine."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.sw_index: dict = {}     # symbol -> deque of (second, index price)
        self.sw_premium: dict = {}   # option key -> deque of (time, ltp)
        self.sw_free: dict = {}      # symbol -> timestamp before which there is no new entry

    def on_tick(self, now):
        super().on_tick(now)         # the normal rule goes first
        for sym in self.symbols:
            self._watch(sym, now)

    def _watch(self, sym, now):
        key, t = self.ins["spot"][sym], now.timestamp()
        px = float((self.c.quotes([key]).get(key) or {}).get("last_price") or 0)
        if px <= 0:
            return
        hist = self.sw_index.setdefault(sym, deque())
        while hist and hist[0][0] <= t - MINUTES * 60:
            hist.popleft()
        before = [p for s, p in hist if s < int(t)]
        if not hist or hist[-1][0] != int(t):
            hist.append((int(t), px))
        else:
            hist[-1] = (int(t), px)

        chains = {}                  # side -> the 3 strikes around the money, nearest first
        for side in ("CE", "PE"):
            alive = [c for c in self.ins["opts"][sym][side] if c["expiry"] >= self.day]
            if alive:
                expiry = min(c["expiry"] for c in alive)
                chains[side] = sorted((c for c in alive if c["expiry"] == expiry), key=lambda c: abs(c["strike"] - px))[:3]
        quotes = self.c.quotes([c["key"] for cs in chains.values() for c in cs])
        for k, q in quotes.items():
            h = self.sw_premium.setdefault(k, deque())
            h.append((t, float(q.get("last_price") or 0)))
            while h[0][0] < t - 180:
                h.popleft()

        cfg = self.cfg
        if (self.halted or self.limit_hit or self.pos is not None or not before
                or not (cfg.entry_start <= now.time() <= cfg.entry_end)
                or self.ntr >= cfg.max_trades_per_day or t < self.sw_free.get(sym, 0)):
            return
        side = "CE" if px > max(before) else "PE" if px < min(before) else None
        if side in chains:
            self._buy(sym, side, chains[side][0], quotes, px, now)

    def _buy(self, sym, side, c, quotes, spot, now):
        q, h = quotes.get(c["key"]), self.sw_premium.get(c["key"])
        if not q or not h or len(h) < 20:
            return
        ask, bid, ltp = bot.best_price(q, "sell"), bot.best_price(q, "buy"), float(q.get("last_price") or 0)
        lows = [p for _, p in h if p > 0]
        if ask <= 0 or bid <= 0 or (ask - bid) / ask * 100 > self.o.max_spread_pct or not lows:
            return
        if not LIFT <= (ltp / min(lows) - 1) * 100 <= 3 * LIFT:
            return
        entry = bot.tick(ask)
        tp, sl = entry * (1 + TP / 100), entry * (1 - SL / 100)
        nlots = int(min(self.equity / entry, self.equity * RISK / (entry - sl)) // c["lot"])
        budget = self.loss_amt + self.realized               # a stop must stay inside the daily loss limit
        while nlots >= 1 and ((entry - sl) * nlots * c["lot"]
                              + bot.charges(self.cfg, entry * nlots * c["lot"], sl * nlots * c["lot"]) > budget):
            nlots -= 1
        if nlots < 1:
            return
        qty = nlots * c["lot"]
        self.pos = {"sym": sym, "side": side, "key": c["key"], "strike": c["strike"], "expiry": c["expiry"],
                    "lots": nlots, "qty": qty, "entry_fill": entry, "tp": tp, "sl": sl, "entry_time": now,
                    "vix": self.last_vix, "leg_pct": 0, "phase": "official", "zone_strong": False, "sideways": True}
        if feed := getattr(self.c, "feed", None):
            feed.hit.pop(c["key"], None)
            feed.stops[c["key"]] = (sl, tp)
        self.ntr += 1
        self.log(f"ENTRY (sideways breakout) {sym} {side} {c['strike']:g} exp {c['expiry']} | {nlots} lot(s) x {c['lot']} "
                 f"@ ask {entry} | TP {tp:.2f} SL {sl:.2f} | spot {spot:.2f}", now, kind="trade",
                 meta={"price": entry, "spot": spot, "strike": c["strike"], "side": side, "sym": sym})
        self.signal(now, sym, "entry", entry, side, f"sideways breakout, {nlots} lot(s), premium {entry}")
        self.push_status(now, force=True)

    def on_poll(self, now):
        super().on_poll(now)
        p = self.pos
        if p and p.get("sideways") and (now - p["entry_time"]).total_seconds() >= HOLD_MIN * 60:
            q = self.c.quotes([p["key"]]).get(p["key"])
            bid = bot.best_price(q, "buy") if q else 0
            if bid > 0:
                self.close_pos(now, bid, "TIME")

    def close_pos(self, now, exit_fill, reason):
        p = self.pos
        if not p.get("sideways"):
            return super().close_pos(now, exit_fill, reason)
        if reason == "TP":
            exit_fill = min(exit_fill, p["tp"])      # a limit order at the target, not the price it jumped to
        cooldown = self.cooldown.get(p["sym"])
        super().close_pos(now, exit_fill, f"SIDEWAYS_{reason}")
        self.sw_free[p["sym"]] = now.timestamp() + PAUSE_SEC
        if cooldown:                                 # the normal rule keeps its own cooldown
            self.cooldown[p["sym"]] = cooldown
        else:
            self.cooldown.pop(p["sym"], None)


def install():
    if not issubclass(bot.LiveEngine, Sideways):
        bot.LiveEngine = type("LiveEngine", (Sideways, bot.LiveEngine), {})
