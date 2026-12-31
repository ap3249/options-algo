#!/usr/bin/env python3
"""Test many strategies on all recorded days at once and print one table, best first.

    python lab.py                                   every strategy in strategies.txt
    python lab.py "tp_pct=3,sl_pct=3" "b,tp_pct=4"  try these only ("b" = start from strategy B)
    python lab.py --days 2026-12-30                 only some days
    python lab.py --grid                            every target / stop / zone mix, shows the best 15
    python lab.py --range                           every box range / length mix, shows the best 15
    python lab.py --mix                             all of the above mixed (720), best 15 and odds per value

A day already tested with the same numbers is not run again (saved in ~/ticks/lab_cache.json until the
bot's code or the tick file changes).

Uses replay.py, so the rules are the bot's own code and fills are at the best ask / bid.
"""
import argparse
import contextlib
import glob
import hashlib
import io
import itertools
import json
import os
import tempfile
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

import replay
import options_live as m


GRID = {"tp_pct": (1.5, 2, 2.5, 3, 4), "sl_pct": (2, 2.5, 2.75, 3, 4), "low_box_zone": (0.15, 0.2, 0.25, 0.35)}


def grid() -> list:
    """Every mix of GRID, on top of strategy B (no shadow trades, so only these numbers differ)."""
    return [f"target {tp:g} stop {sl:g} zone {zone:g}: b, tp_pct={tp}, sl_pct={sl}, low_box_zone={zone}"
            for tp, sl, zone in itertools.product(*GRID.values())]


RANGE_GRID = {"low_box_min_range_pct": (1.5, 2, 3, 4), "low_box_max_range_pct": (6, 8, 10, 12, 15),
              "low_box_bars": (4, 6, 8)}


def range_grid() -> list:
    """Every mix of box size and box length, on top of strategy B (3-15% over 6 candles is what runs live)."""
    return [f"range {lo:g}-{hi:g}% of {bars} candles: b, low_box_min_range_pct={lo}, "
            f"low_box_max_range_pct={hi}, low_box_bars={bars}"
            for lo, hi, bars in itertools.product(*RANGE_GRID.values())]


MIX_GRID = {"tp_pct": (1.5, 2, 2.5, 3, 4), "sl_pct": (2, 2.5, 3, 4), "low_box_zone": (0.15, 0.25, 0.35),
            "low_box_max_range_pct": (12, 15, 20, 30), "low_box_bars": (4, 6, 8)}


def mix_grid() -> list:
    """Target, stop, zone, box range and box length all mixed, on top of strategy B."""
    return [f"tp {tp:g} sl {sl:g} zone {zone:g} range {hi:g} candles {bars}: b, tp_pct={tp}, sl_pct={sl}, "
            f"low_box_zone={zone}, low_box_max_range_pct={hi}, low_box_bars={bars}"
            for tp, sl, zone, hi, bars in itertools.product(*MIX_GRID.values())]


def odds(strategies: list, table_rows: list) -> None:
    """For each value of each setting: how often the mixes that use it made money."""
    keys = [k for k in strategies[0][2] if len({c.get(k) for _, _, c in strategies}) > 1]
    print("\nHow often each value made money (over all mixes that use it)\n")
    print(f"{'setting':<30}{'mixes':>6}{'in profit':>11}{'no losing day':>15}{'avg total':>11}{'trades won':>12}")
    for k in keys:
        for value in sorted({c[k] for _, _, c in strategies}, key=float):
            rows = [r for (_, _, c), r in zip(strategies, table_rows) if c[k] == value]
            trades = [p for _, _, p in rows]
            all_trades = [p for t in trades for p in t]
            won = f"{sum(p > 0 for p in all_trades) / len(all_trades) * 100:.0f}%" if all_trades else "-"
            profit = sum(total > 0 for total, _, _ in rows) / len(rows) * 100
            safe = sum(total > 0 and min(days) >= 0 for total, days, _ in rows) / len(rows) * 100
            avg = sum(total for total, _, _ in rows) / len(rows)
            print(f"{k + ' = ' + value:<30}{len(rows):>6}{profit:>10.0f}%{safe:>14.0f}%{avg:>+11.2f}{won:>12}")


def parse(text: str):
    """"name: b, key=value, ..." (the name is optional) -> (name, strategy B?, settings)"""
    name, _, spec = text.partition(":") if ":" in text.split("=")[0] else ("", "", text)
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    changes = dict(p.split("=", 1) for p in parts if "=" in p)
    flags = [p.lower() for p in parts if "=" not in p]
    if set(flags) - {"a", "b"}:
        raise SystemExit(f"Cannot read strategy: {text}")
    applied = m.apply_settings(m.Config(), m.LiveOpts(), changes)[2]
    if set(changes) - set(applied):
        raise SystemExit(f"Unknown or invalid setting in: {text} -> {', '.join(sorted(set(changes) - set(applied)))}")
    return name.strip() or spec.strip(), "b" in flags, changes


def one(job):
    """One strategy on one day -> list of official net P&L per trade."""
    day, path, strategy_b, changes = job
    if path not in replay.LOADED:
        replay.LOADED.clear()                       # keep one day in memory, not all of them
    with tempfile.TemporaryDirectory() as out_dir, contextlib.redirect_stdout(io.StringIO()):
        trades = replay.run_day(day, path, strategy_b, out_dir, (), changes) or []
    return [t["net_pnl"] for t in trades if t["phase"] == "official"]


def code_version() -> str:
    """Changes whenever the trading rules or the replay change, so old results are not reused."""
    folder = os.path.dirname(os.path.abspath(__file__))
    h = hashlib.sha1()
    for name in ("options_live.py", "options_live_b.py", "replay.py"):
        with open(os.path.join(folder, name), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:10]


def run_all(jobs: list, cache_path: str) -> list:
    """Results in the order of jobs; only the ones not in the cache are computed, one day after another."""
    version = code_version()
    keys = [json.dumps([version, day, os.path.getsize(path), b, sorted(changes.items())])
            for day, path, b, changes in jobs]
    try:
        with open(cache_path) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    todo = sorted((i for i, k in enumerate(keys) if k not in cache), key=lambda i: jobs[i][0])
    print(f"{len(jobs) - len(todo)} already tested, {len(todo)} to run", flush=True)

    def save():
        with open(cache_path + ".tmp", "w") as f:
            json.dump(cache, f)
        os.replace(cache_path + ".tmp", cache_path)

    if todo:
        with ProcessPoolExecutor() as pool:
            for n, (i, result) in enumerate(zip(todo, pool.map(one, [jobs[i] for i in todo])), 1):
                cache[keys[i]] = result
                if n % 10 == 0 or n == len(todo):
                    save()                              # stopping half way keeps what is done
                if n % 25 == 0:
                    print(f"  {n}/{len(todo)} done", flush=True)
    return [cache[k] for k in keys]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("strategies", nargs="*")
    ap.add_argument("--days", nargs="+")
    ap.add_argument("--grid", action="store_true", help="every target / stop / zone mix")
    ap.add_argument("--range", action="store_true", help="every box range / length mix, shows the best 15")
    ap.add_argument("--mix", action="store_true", help="all settings mixed, with odds per value (slow)")
    ap.add_argument("--dir", default=os.environ.get("TICKS_DIR") or os.path.expanduser("~/ticks"))
    a = ap.parse_args()

    lines = grid() if a.grid else range_grid() if a.range else mix_grid() if a.mix else a.strategies
    if not lines:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "strategies.txt")) as f:
            lines = [x.strip() for x in f if x.strip() and not x.startswith("#")]
    strategies = [parse(x) for x in lines]

    found = {os.path.basename(p)[6:16]: p for p in glob.glob(os.path.join(a.dir, "ticks_*.csv.gz"))}
    days = [d for d in sorted(a.days or found) if d in found and replay.early_candles(d, a.dir)
            and datetime.strptime(d, "%Y-%m-%d").weekday() in m.DAY_SYMBOLS]
    if not days:
        raise SystemExit(f"No usable tick files in {a.dir}")

    print(f"{len(strategies)} strategies x {len(days)} day(s). This takes a few minutes...", flush=True)
    jobs = [(d, found[d], b, changes) for _, b, changes in strategies for d in days]
    results = run_all(jobs, os.path.join(a.dir, "lab_cache.json"))

    capital = replay.SETTINGS["capital"]
    table, rows = [], []
    for i, (name, _, _) in enumerate(strategies):
        per_day = results[i * len(days):(i + 1) * len(days)]
        trades = [p for day in per_day for p in day]
        table.append((sum(trades), name, [sum(d) for d in per_day], trades))
        rows.append((sum(trades) / capital * 100, [sum(d) for d in per_day], trades))
    table.sort(key=lambda r: r[0], reverse=True)

    width = max(len(r[1]) for r in table)
    print("\nProfit and loss after charges, in % of the capital of one day\n")
    print(f"{'strategy':<{width}}" + "".join(f"{d[5:]:>9}" for d in days)
          + f"{'total':>9}{'worst':>8}{'trades':>8}{'won':>6}")
    for total, name, per_day, trades in table[:15] if a.grid or a.range or a.mix else table:
        won = f"{sum(p > 0 for p in trades) / len(trades) * 100:.0f}%" if trades else "-"
        print(f"{name:<{width}}" + "".join(f"{p / capital * 100:>+9.2f}" for p in per_day)
              + f"{total / capital * 100:>+9.2f}{min(per_day) / capital * 100:>+8.2f}{len(trades):>8}{won:>6}")
    if a.grid or a.range or a.mix:
        odds(strategies, rows)
    if len(days) < 10:
        print(f"\nOnly {len(days)} day(s): the top row can easily be luck.")


if __name__ == "__main__":
    main()
