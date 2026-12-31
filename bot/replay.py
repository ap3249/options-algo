#!/usr/bin/env python3
"""Replay the bot on recorded ticks (~/ticks/ticks_<day>.csv.gz) and print P&L and accuracy.

    python replay.py                  every recorded day that has index candles below
    python replay.py 2026-12-28       one day
    python replay.py --b              strategy B
    python replay.py --sideways       box_low plus the sideways breakout rule (not for --sweep)
    python replay.py --only-sideways  strategy C: the sideways breakout rule alone
    python replay.py --sweep          many target / stop / zone choices, best first
    python replay.py --set tp_pct=3 --set sl_pct=3
                                      try other numbers: any field of Config or LiveOpts
    python replay.py 2026-12-28 --skip 12:12=25350
                                      at 12:12 do not let the bot choose strike 25350 (to compare with a live run)

Entry and exit rules are the bot's own code; only the clock and the prices come from the file.
Fills are at the recorded best ask / bid. With --depth a second table shows what the same trades cost
when the whole quantity is filled from the 5 level order book (depth_<day>.csv.gz). No orders, no network, nothing is saved to the dashboard.
"""
import argparse
import bisect
import contextlib
import csv
import glob
import gzip
import io
import itertools
import os
import sys
import tempfile
import types
from array import array
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta

try:
    import upstox_client  # noqa: F401
except ImportError:                       # the websocket library is not needed to replay
    sys.modules["upstox_client"] = types.ModuleType("upstox_client")

import pandas as pd

import options_live as m

# dashboard settings on 28-29 Dec 2026
SETTINGS = {"sl_pct": 2.75, "tp_pct": 2, "capital": 100000, "vix_max": 22, "vix_min": 12, "entry_end": "14:30",
            "entry_mode": "box_low", "trend_mode": "rules", "entry_start": "10:15", "cooldown_bars": 3,
            "max_spread_pct": 1, "min_opt_volume": 1000, "daily_target_pct": 10, "bar_range_max_pct": 5,
            "bar_range_min_pct": 0, "max_shadow_trades": 27, "daily_max_loss_pct": 8, "max_trades_per_day": 8}
LOTS = {"NIFTY": 65, "SENSEX": 20}
SPOT = {"NIFTY": "NSE_INDEX|Nifty 50", "SENSEX": "BSE_INDEX|SENSEX"}
VIX = "NSE_INDEX|India VIX"
# index 5-minute candles from before the recorder starts (09:50), saved by the live bot
EARLY = {
    "2026-12-28": """09:15,25280.8,25299.85,25183.7,25205.65
09:20,25185.35,25200.75,25177.15,25192.3
09:25,25199.8,25219.7,25183.15,25189.8
09:30,25179.2,25198.35,25169.55,25195.3
09:35,25200.5,25230.25,25181.05,25184.15
09:40,25183.45,25222.05,25173.2,25221.35
09:45,25214.6,25243.2,25201.45,25210.2""",
    "2026-12-29": """09:15,25401.3,25401.3,25320.9,25332.45
09:20,25332.55,25335.9,25312.55,25316.3
09:25,25309,25338.1,25293.2,25329.85
09:30,25332.25,25382.95,25332.25,25365.1
09:35,25376.2,25387.05,25357.6,25372.35
09:40,25387.8,25397.5,25375.5,25392.4
09:45,25392.8,25420.65,25381.65,25417.15""",
}


def best_ask(q: dict) -> float:
    return m.best_price(q, "sell")


def secs(t: str) -> float:
    return int(t[:2]) * 3600 + int(t[3:5]) * 60 + float(t[6:])


def walk(levels: list, qty: int):
    """Average price for qty over [(price, quantity)], best first -> (price, quantity not visible in the book)."""
    levels = [(p, q) for p, q in levels if p > 0 and q > 0]
    if not levels:
        return None, qty
    left, value = qty, 0.0
    for price, available in levels:
        take = min(left, available)
        value, left = value + take * price, left - take
        if not left:
            break
    return (value + left * levels[-1][0]) / qty, left       # the rest at the worst visible price


def books_at(path: str, wanted: list) -> list:
    """For every (instrument key, second of day): the last order book row recorded up to then."""
    found, at = [None] * len(wanted), [-1.0] * len(wanted)
    by_key: dict = {}
    for i, (key, second) in enumerate(wanted):
        by_key.setdefault(key, []).append((i, second))
    with gzip.open(path, "rt", newline="") as f:
        next(f)
        for line in f:
            line = line.rstrip()
            todo = by_key.get(line[line.rfind(",") + 1:])
            if not todo:
                continue
            r = line.split(",")
            if len(r) != 27:
                continue
            t = secs(r[1])
            for i, second in todo:
                if at[i] <= t <= second + 0.001:
                    found[i], at[i] = r[6:26], t
    return found


def book_report(path: str, fills: list):
    """The replayed trades again, filled from the order book. Entry and exit moments stay the same."""
    if not os.path.exists(path):
        print(f"  no order book file: {path}")
        return
    if not fills:
        return
    books = books_at(path, [(f["key"], s) for f in fills for s in (f["in"], f["out"])])
    print("\n  Order book fills (average price for the full quantity)")
    total_best = total_book = 0.0
    for n, f in enumerate(fills):
        t, cfg = f["trade"], f["cfg"]
        buy, sell = books[2 * n], books[2 * n + 1]
        if buy is None or sell is None:
            print(f"  {t['entry_time']} {t['symbol']} {t['side']} {t['strike']:g}: no order book row")
            continue
        entry, short_in = walk([(float(buy[i + 2]), float(buy[i + 3])) for i in range(0, 20, 4)], t["qty"])
        exit_, short_out = walk([(float(sell[i]), float(sell[i + 1])) for i in range(0, 20, 4)], t["qty"])
        if entry is None or exit_ is None:
            print(f"  {t['entry_time']} {t['symbol']} {t['side']} {t['strike']:g}: order book side is empty")
            continue
        net = (exit_ - entry) * t["qty"] - m.charges(cfg, entry * t["qty"], exit_ * t["qty"])
        note = f" | not in 5 levels: buy {short_in:g}, sell {short_out:g}" if short_in or short_out else ""
        print(f"  {t['entry_time']} {t['symbol']} {t['side']} {t['strike']:g} qty {t['qty']} | "
              f"buy {t['entry_premium']:g} -> {entry:.2f} | sell {t['exit_premium']:g} -> {exit_:.2f} | "
              f"net {t['net_pnl']:+,.0f} -> {net:+,.0f}{note}")
        if t["phase"] == "official":
            total_best, total_book = total_best + t["net_pnl"], total_book + net
    print(f"  official total: best price {total_best:+,.0f} | order book {total_book:+,.0f} "
          f"| difference {total_book - total_best:+,.0f}")


def early_candles(day: str, folder: str) -> dict:
    """Index candles before recording starts: {index key: "HH:MM,o,h,l,c" lines}."""
    path = os.path.join(folder, f"candles_{day}.csv")
    if not os.path.exists(path):                        # days recorded before the recorder saved them
        return {SPOT["NIFTY"]: EARLY[day]} if day in EARLY else {}
    out: dict = {}
    with open(path) as f:
        for line in f:
            symbol, rest = line.strip().split(",", 1)
            out[SPOT[symbol]] = out.get(SPOT[symbol], "") + rest + "\n"
    return out


def load(path: str, symbols: list):
    """-> {key: (times, ltps, bids, asks, volumes)}, instruments of the traded symbols."""
    data, ins = {}, {"spot": {s: SPOT[s] for s in symbols}, "vix": VIX,
                     "opts": {s: {"CE": [], "PE": []} for s in symbols}}
    keep = set(ins["spot"].values()) | {VIX}
    with gzip.open(path, "rt", newline="") as f:
        next(f)
        for r in csv.reader(f):
            if len(r) != 11:
                continue
            _, at, symbol, side, strike, expiry, ltp, bid, ask, volume, key = r
            d = data.get(key)
            if d is None:
                if symbol in ins["opts"] and side:
                    ins["opts"][symbol][side].append({"key": key, "strike": float(strike), "lot": LOTS[symbol],
                                                      "expiry": datetime.strptime(expiry, "%Y-%m-%d").date()})
                elif key not in keep:
                    continue
                d = data[key] = tuple(array("d") for _ in range(5))
            for column, value in zip(d, (secs(at), ltp, bid, ask, volume)):
                column.append(float(value))
    return data, ins


class Clock:
    """Stands in for the time module inside options_live: sleeping moves the recorded day forward."""

    def __init__(self, midnight: datetime):
        self.midnight, self.t = midnight, midnight.timestamp()
        self.client = None

    def time(self):
        return self.t

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.t, m.IST)

    def sleep(self, seconds: float):
        self.t += seconds
        if self.client:
            self.client.advance(self.t - self.midnight.timestamp())


class Replay:
    """Stands in for the Upstox client and its price feed."""

    def __init__(self, data: dict, clock: Clock, early: str):
        self.data, self.clock, self.early = data, clock, early
        self.feed = self
        self.stops, self.hit, self.pos, self.seen = {}, {}, {}, 0.0

    def advance(self, second: float):
        """Stop and target are checked on every recorded tick, as the live feed does."""
        for key in [k for k in self.pos if k not in self.stops]:
            del self.pos[key]
        for key, (sl, tp) in self.stops.items():
            d = self.data[key]
            end = bisect.bisect_right(d[0], second)
            start = self.pos.get(key)
            if start is None:                                # armed since the last step
                start = bisect.bisect_right(d[0], self.seen)
            for i in range(start, end):
                bid = d[2][i]
                if key not in self.hit and bid > 0 and (bid <= sl or bid >= tp):
                    self.hit[key] = (bid, self.clock.midnight + timedelta(seconds=d[0][i]))
            self.pos[key] = end
        self.seen = second

    def _index(self, key: str) -> int:
        d = self.data.get(key)
        return bisect.bisect_right(d[0], self.clock.t - self.clock.midnight.timestamp()) - 1 if d else -1

    def quotes(self, keys: list) -> dict:
        out = {}
        for key in keys:
            i = self._index(key)
            if i >= 0:
                _, ltp, bid, ask, volume = (c[i] for c in self.data[key])
                out[key] = {"last_price": ltp, "volume": volume,
                            "depth": {"buy": [{"price": bid}], "sell": [{"price": ask}]}}
        return out

    def intraday(self, key: str, interval: int = 5) -> pd.DataFrame:
        bars, width = {}, interval * 60
        if key in SPOT.values() and interval == 5:
            for line in self.early.get(key, "").split():
                at, *ohlc = line.split(",")
                bars[int(secs(at + ":00"))] = [float(x) for x in ohlc] + [0]
        d = self.data.get(key)
        previous = 0.0
        for i in range(self._index(key) + 1):
            start, price = int(d[0][i] // width * width), d[1][i]
            volume, previous = max(d[4][i] - previous, 0), d[4][i]
            b = bars.get(start)
            if b is None:
                bars[start] = [price, price, price, price, volume]
            else:
                b[1], b[2], b[3], b[4] = max(b[1], price), min(b[2], price), price, b[4] + volume
        naive = self.clock.midnight.replace(tzinfo=None)
        index = pd.DatetimeIndex([naive + timedelta(seconds=s) for s in sorted(bars)])
        return pd.DataFrame([bars[s] for s in sorted(bars)], index=index,
                            columns=["open", "high", "low", "close", "volume"])


LOADED: dict = {}
ONLY_SIDEWAYS = False
SWEEP = {"tp_pct": (2, 3, 4, 5), "sl_pct": (2, 2.75, 3, 4), "low_box_zone": (0.2, 0.35)}


def b_overrides() -> dict:
    """Strategy B's numbers. Importing options_live_b also patches the bot (B's zone would win over --set and
    stay on for later A runs in the same process), so the patches are undone here."""
    saved = m.apply_settings, m.Store
    import options_live_b
    m.apply_settings, m.Store = saved
    return options_live_b.OVERRIDES


def run_day(day: str, path: str, strategy_b: bool, out_dir: str, skip: tuple = (), changes: dict = {},
            fills: list | None = None):
    midnight = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=m.IST)
    symbols = m.DAY_SYMBOLS.get(midnight.weekday())
    if not symbols:
        print(f"{day}: no trading on this weekday")
        return None
    cfg, opts, _ = m.apply_settings(m.Config(), m.LiveOpts(), SETTINGS)
    if strategy_b:
        cfg = replace(cfg, **b_overrides())
    # variants stay on as in the live run: their shadow trades add prices to the same premium candles
    cfg = replace(cfg, test_exits="")
    cfg, opts, applied = m.apply_settings(cfg, opts, changes)          # --set wins over everything
    if set(changes) - set(applied):
        sys.exit(f"Unknown or invalid --set: {', '.join(sorted(set(changes) - set(applied)))}")

    class Engine(m.LiveEngine):
        def close_pos(self, now, exit_fill, reason):
            p = self.pos
            super().close_pos(now, exit_fill, reason)
            if fills is not None:
                since = lambda when: (when - midnight).total_seconds()
                fills.append({"key": p["key"], "in": since(p["entry_time"]), "out": since(now),
                              "trade": self.trades[-1], "cfg": self.cfg})

        def pick_contract(self, sym, side, cand):
            now = f"{clock.now():%H:%M}"
            return super().pick_contract(sym, side, [c for c in cand if (now, c["strike"]) not in skip])

        def log(self, msg, now=None, kind="info", meta=None):
            if "now watching" in msg:                        # show the price of the strikes it chose between
                sym, side = msg.split(":")[0], msg.split()[-1]
                spot = client.quotes([SPOT[sym]])[SPOT[sym]]["last_price"]
                near = self.contracts_near(sym, side, spot)
                qs = client.quotes([c["key"] for c in near])
                msg += f" | spot {spot:.2f} | " + ", ".join(
                    f"{c['strike']:g} ask {best_ask(qs[c['key']]):g}" for c in near if c["key"] in qs)
            if kind in ("trade", "limit", "error") or " trend at " in msg or "now watching" in msg:
                print(f"  [{now or clock.now():%H:%M:%S}] {msg}", flush=True)

    print(f"\n===== {day} {', '.join(symbols)} | strategy {'C (sideways only)' if ONLY_SIDEWAYS else 'B' if strategy_b else 'A'} =====", flush=True)
    if path not in LOADED:                               # --sweep reads each file only once per process
        LOADED[path] = load(path, symbols)
    data, ins = LOADED[path]
    clock = Clock(midnight)
    client = Replay(data, clock, early_candles(day, os.path.dirname(path)))
    clock.client = client
    real_time, real_now = m.time, m.now_ist
    m.time, m.now_ist = clock, clock.now
    try:
        engine = Engine(cfg, opts, client, ins, symbols, out_dir=out_dir)
        clock.t = (midnight + timedelta(hours=9, minutes=50, seconds=10)).timestamp()
        engine.init_day(clock.now())
        next_scan = midnight + timedelta(hours=9, minutes=55, seconds=opts.bar_grace_sec)
        engine.on_bar_close(clock.now())
        while True:
            now = clock.now()
            engine.on_poll(now)
            engine.poll_variants(now)                  # same order as the live loop
            if now >= next_scan:
                next_scan += m.BAR
                engine.on_bar_close(now)
            engine.on_tick(now)
            engine.events.clear()
            engine.sigbuf.clear()
            if engine.pos is None and (engine.halted or clock.now().time() >= cfg.squareoff):
                break
            clock.sleep(opts.feed_poll_sec)
    finally:
        m.time, m.now_ist = real_time, real_now
    return engine.trades


def stats(trades: list) -> str:
    if not trades:
        return "no trades"
    wins = sum(t["net_pnl"] > 0 for t in trades)
    return (f"{len(trades)} trades | {wins} won | accuracy {wins / len(trades) * 100:.0f}% | "
            f"net {sum(t['net_pnl'] for t in trades):+,.0f} | charges {sum(t['charges'] for t in trades):,.0f}")


def sweep_one(job):
    """One day with one choice of numbers, without printing the trades."""
    day, path, changes = job
    with tempfile.TemporaryDirectory() as out_dir, contextlib.redirect_stdout(io.StringIO()):
        trades = run_day(day, path, False, out_dir, (), changes) or []
    return [t["net_pnl"] for t in trades if t["phase"] == "official"]


def sweep(days: list, found: dict, fixed: dict):
    names = [n for n in SWEEP if n not in fixed]
    combos = [dict(zip(names, v)) for v in itertools.product(*(SWEEP[n] for n in names))]
    jobs = [(d, found[d], {**fixed, **{k: str(v) for k, v in c.items()}}) for d in days for c in combos]
    print(f"Testing {len(combos)} choices on {len(days)} day(s). This takes a few minutes...", flush=True)
    with ProcessPoolExecutor() as pool:
        results = list(pool.map(sweep_one, jobs))
    capital = SETTINGS["capital"]
    table = []
    for i, c in enumerate(combos):
        per_day = [results[d * len(combos) + i] for d in range(len(days))]
        trades = [p for day in per_day for p in day]
        table.append((sum(trades) / capital * 100, c, [sum(d) / capital * 100 for d in per_day], trades))
    table.sort(key=lambda r: r[0], reverse=True)
    print("\nProfit and loss after charges, in % of the capital of one day\n")
    print("".join(f"{n.replace('_pct', '').replace('low_box_', ''):>6}" for n in names)
          + "".join(f"{d[5:]:>9}" for d in days) + f"{'total':>9}{'trades':>8}{'won':>6}")
    for total, c, per_day, trades in table:
        won = f"{sum(p > 0 for p in trades) / len(trades) * 100:.0f}%" if trades else "-"
        print("".join(f"{c[n]:>6g}" for n in names) + "".join(f"{p:>+9.2f}" for p in per_day)
              + f"{total:>+9.2f}{len(trades):>8}{won:>6}")
    print(f"\nOnly {len(days)} day(s): the top row can easily be luck.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("days", nargs="*", help="YYYY-MM-DD")
    ap.add_argument("--b", action="store_true", help="strategy B")
    ap.add_argument("--sideways", action="store_true", help="add the sideways breakout rule to box_low")
    ap.add_argument("--only-sideways", action="store_true", help="strategy C: the sideways breakout rule alone")
    ap.add_argument("--depth", action="store_true", help="also fill the trades from the 5 level order book")
    ap.add_argument("--sweep", action="store_true", help="compare target / stop / zone choices")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    ap.add_argument("--skip", action="append", default=[], metavar="HH:MM=STRIKE")
    ap.add_argument("--dir", default=os.environ.get("TICKS_DIR") or os.path.expanduser("~/ticks"))
    a = ap.parse_args()
    if a.sideways:
        import sideways
        sideways.install()
    if a.only_sideways:
        global ONLY_SIDEWAYS
        ONLY_SIDEWAYS = True
        saved = m.apply_settings, m.Store
        import options_live_c
        m.apply_settings, m.Store = saved
        options_live_c.only_sideways()     # as options_live_c.py runs live
    found = {os.path.basename(p)[6:16]: p for p in glob.glob(os.path.join(a.dir, "ticks_*.csv.gz"))}
    days = a.days or sorted(d for d in found if early_candles(d, a.dir))
    if a.sweep:
        days = [d for d in days if d in found and early_candles(d, a.dir)
                and datetime.strptime(d, "%Y-%m-%d").weekday() in m.DAY_SYMBOLS]
        return sweep(days, found, dict(x.split("=", 1) for x in a.set))
    total, rows = [], []
    with tempfile.TemporaryDirectory() as out_dir:
        for day in days:
            if day not in found or not early_candles(day, a.dir):
                print(f"{day}: {'no tick file in ' + a.dir if day not in found else 'no early index candles'}")
                continue
            skip = {(at, float(strike)) for at, strike in (x.split("=") for x in a.skip)}
            fills = [] if a.depth else None
            trades = run_day(day, found[day], a.b, out_dir, skip, dict(x.split("=", 1) for x in a.set), fills)
            if trades is None:
                continue
            if a.depth:
                book_report(os.path.join(a.dir, f"depth_{day}.csv.gz"), fills)
            official = [t for t in trades if t["phase"] == "official"]
            rows.append(f"{day}  official: {stats(official)}")
            if len(trades) > len(official):
                rows.append(f"{day}  after limit: {stats([t for t in trades if t['phase'] != 'official'])}")
            total += official
    print("\n===== RESULT =====")
    print("\n".join(rows + [f"TOTAL (official): {stats(total)}"]))


if __name__ == "__main__":
    main()
