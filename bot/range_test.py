#!/usr/bin/env python3
"""Experiment: a sideways-market strategy tested on recorded ticks. Not used by the live bot.

    python range_test.py                  every recorded day
    python range_test.py 2026-12-31       one day, with the trades of the best mix
    python range_test.py --breakout       buy when the index breaks out of its recent range instead
    python range_test.py --candidate      only the one fixed breakout rule that is being checked on new days

Sideways: over the last hour the index moved less than half of its own high-low range.
Buy CE near the bottom of that range (PE near the top), at the money, once the premium has lifted from
its low of the last 3 minutes. Sell at the target, the stop or after a few minutes.
The quantity is chosen so that a stop loses about the same money as the live bot's 2.75% stop.
"""
import argparse
import bisect
import glob
import itertools
import os
from collections import deque
from datetime import datetime

import replay
import options_live as m

CAPITAL, RISK = 100000, 0.0275
GRID = {"tp": (4, 6, 10), "sl": (4, 6, 10), "lift": (2, 4), "hold": (3, 10), "edge": (0.2, 0.3)}
# the sideways rule under watch, fixed on 31 Dec 2026: do not change it while it is being checked
CANDIDATE = {"tp": 6, "sl": 6, "lift": 2, "hold": 10, "edge": 5}
START, LAST_ENTRY, SQUAREOFF = 10 * 3600 + 15 * 60, 14 * 3600 + 30 * 60, 15 * 3600 + 15 * 60


def hhmm(s: float) -> str:
    return f"{int(s) // 3600:02d}:{int(s) // 60 % 60:02d}:{int(s) % 60:02d}"


def signals(data: dict, symbol: str, edge: float) -> list:
    """(second, side, index price) whenever the index is near an end of a sideways last hour."""
    times, ltp = data[replay.SPOT[symbol]][0], data[replay.SPOT[symbol]][1]
    highs, lows, window, out, i = deque(), deque(), deque(), [], 0
    for second in range(START - 3600, LAST_ENTRY):
        while i < len(times) and times[i] <= second:
            px = ltp[i]
            i += 1
        if not i:
            continue
        window.append((second, px))
        for q, worse in ((highs, lambda old: old <= px), (lows, lambda old: old >= px)):
            while q and worse(q[-1][1]):
                q.pop()
            q.append((second, px))
            while q[0][0] <= second - 3600:
                q.popleft()
        while window[0][0] <= second - 3600:
            window.popleft()
        hi, lo = highs[0][1], lows[0][1]
        if second < START or (hi - lo) / px < 0.0015 or abs(px - window[0][1]) > 0.5 * (hi - lo):
            continue
        pos = (px - lo) / (hi - lo)
        if pos <= edge:
            out.append((second, "CE", px))
        elif pos >= 1 - edge:
            out.append((second, "PE", px))
    return out


def breakouts(data: dict, symbol: str, minutes: int) -> list:
    """(second, side, index price) whenever the index leaves the range of the last few minutes."""
    times, ltp = data[replay.SPOT[symbol]][0], data[replay.SPOT[symbol]][1]
    window, out, i, px = deque(), [], 0, None
    for second in range(START - minutes * 60, LAST_ENTRY):
        while i < len(times) and times[i] <= second:
            px = ltp[i]
            i += 1
        if px is None:
            continue
        while window and window[0][0] <= second - minutes * 60:
            window.popleft()
        if second >= START and window:
            values = [p for _, p in window]
            if px > max(values):
                out.append((second, "CE", px))
            elif px < min(values):
                out.append((second, "PE", px))
        window.append((second, px))
    return out


def run(data: dict, ins: dict, symbol: str, day, sig: list, tp: float, sl: float, lift: float, hold: int) -> list:
    cfg = m.apply_settings(m.Config(), m.LiveOpts(), replay.SETTINGS)[0]
    chains = {}
    for side in ("CE", "PE"):
        alive = [c for c in ins["opts"][symbol][side] if c["expiry"] >= day]
        if not alive:
            return []
        expiry = min(c["expiry"] for c in alive)
        chains[side] = [c for c in alive if c["expiry"] == expiry]
    trades, free_at = [], 0
    for second, side, spot in sig:
        if second < free_at:
            continue
        c = min(chains[side], key=lambda c: abs(c["strike"] - spot))
        times, ltp, bid, ask, _ = data[c["key"]]
        i = bisect.bisect_right(times, second) - 1
        first = bisect.bisect_left(times, second - 180)
        if i < 0 or i - first < 20 or second - times[i] > 5:
            continue
        buy, sell = ask[i], bid[i]
        if buy <= 0 or sell <= 0 or (buy - sell) / buy > 0.01:
            continue
        low = min(ltp[first:i + 1])
        rise = (ltp[i] / low - 1) * 100
        if not lift <= rise <= 3 * lift:                    # lifted from the low, but not run away
            continue
        lot = c["lot"]
        qty = int(min(CAPITAL / buy, CAPITAL * RISK / (buy * sl / 100)) // lot) * lot
        if not qty:
            continue
        out, out_at, why = None, None, "time"
        for j in range(i + 1, len(times)):
            price = bid[j]
            if price <= 0:
                continue
            out, out_at = price, times[j]
            if price <= buy * (1 - sl / 100):
                why = "stop"
                break
            if price >= buy * (1 + tp / 100):
                why = "target"
                break
            if times[j] - second >= hold * 60 or times[j] >= SQUAREOFF:
                break
        if out is None:
            continue
        net = (out - buy) * qty - m.charges(cfg, buy * qty, out * qty)
        trades.append({"at": second, "side": side, "strike": c["strike"], "qty": qty, "buy": buy, "sell": out,
                       "out": out_at, "why": why, "net": net})
        free_at = out_at + 180
    return trades


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("days", nargs="*")
    ap.add_argument("--breakout", action="store_true", help="buy when the index breaks out, instead of at the range ends")
    ap.add_argument("--candidate", action="store_true", help="only the fixed breakout rule under watch")
    ap.add_argument("--dir", default=os.environ.get("TICKS_DIR") or os.path.expanduser("~/ticks"))
    a = ap.parse_args()
    a.breakout = a.breakout or a.candidate
    found = {os.path.basename(p)[6:16]: p for p in glob.glob(os.path.join(a.dir, "ticks_*.csv.gz"))}
    # for --breakout, "edge" is the number of minutes whose high or low has to be broken
    grid = {**GRID, "edge": (5, 15, 30)} if a.breakout else GRID
    make = breakouts if a.breakout else signals
    mixes = [CANDIDATE] if a.candidate else [dict(zip(grid, v)) for v in itertools.product(*grid.values())]
    results, days = [[] for _ in mixes], []
    for day in a.days or sorted(found):
        date = datetime.strptime(day, "%Y-%m-%d").date()
        symbols = m.DAY_SYMBOLS.get(date.weekday())
        if day not in found or not symbols:
            continue
        print(f"reading {day}...", flush=True)
        data, ins = replay.load(found[day], symbols)
        days.append(day)
        by_edge = {e: make(data, symbols[0], e) for e in grid["edge"]}
        for n, x in enumerate(mixes):
            results[n].append(run(data, ins, symbols[0], date, by_edge[x["edge"]],
                                  x["tp"], x["sl"], x["lift"], x["hold"]))
    if not days:
        raise SystemExit(f"No usable tick files in {a.dir}")
    order = sorted(range(len(mixes)), key=lambda n: sum(t["net"] for d in results[n] for t in d), reverse=True)
    print("\nProfit and loss after charges, in % of the capital of one day\n")
    print(f"{'target stop lift hold ' + ('mins' if a.breakout else 'edge'):<28}" + "".join(f"{d[5:]:>9}" for d in days) + f"{'total':>9}{'trades':>8}{'won':>6}")
    for n in order[:12]:
        x, trades = mixes[n], [t for d in results[n] for t in d]
        won = f"{sum(t['net'] > 0 for t in trades) / len(trades) * 100:.0f}%" if trades else "-"
        print(f"{x['tp']:>6}{x['sl']:>5}{x['lift']:>5}{x['hold']:>5}{x['edge']:>7}"
              + "".join(f"{sum(t['net'] for t in d) / CAPITAL * 100:>+9.2f}" for d in results[n])
              + f"{sum(t['net'] for t in trades) / CAPITAL * 100:>+9.2f}{len(trades):>8}{won:>6}")
    good = sum(sum(t["net"] for d in r for t in d) > 0 for r in results)
    every = sum(all(sum(t["net"] for t in d) > 0 for d in r) for r in results)
    print(f"\n{good} of {len(mixes)} mixes made money. {every} made money on every day.")
    print("\nTrades of the best mix on the last day:")
    for t in results[order[0]][-1]:
        print(f"  {hhmm(t['at'])} {t['side']} {t['strike']:g} qty {t['qty']} buy {t['buy']:g} -> "
              f"{hhmm(t['out'])} sell {t['sell']:g} ({t['why']}) net {t['net']:+,.0f}")
    if len(days) < 10:
        print(f"\nOnly {len(days)} day(s): the best mix is chosen with hindsight and can easily be luck.")


if __name__ == "__main__":
    main()
