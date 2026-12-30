#!/usr/bin/env python3
"""Test many strategies on all recorded days at once and print one table, best first.

    python lab.py                                   every strategy in strategies.txt
    python lab.py "tp_pct=3,sl_pct=3" "b,tp_pct=4"  try these only ("b" = start from strategy B)
    python lab.py --days 2026-12-30                 only some days
    python lab.py --grid                            every target / stop / zone mix, shows the best 15

Uses replay.py, so the rules are the bot's own code and fills are at the best ask / bid.
"""
import argparse
import contextlib
import glob
import io
import itertools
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
    with tempfile.TemporaryDirectory() as out_dir, contextlib.redirect_stdout(io.StringIO()):
        trades = replay.run_day(day, path, strategy_b, out_dir, (), changes) or []
    return [t["net_pnl"] for t in trades if t["phase"] == "official"]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("strategies", nargs="*")
    ap.add_argument("--days", nargs="+")
    ap.add_argument("--grid", action="store_true", help="every target / stop / zone mix")
    ap.add_argument("--dir", default=os.environ.get("TICKS_DIR") or os.path.expanduser("~/ticks"))
    a = ap.parse_args()

    lines = grid() if a.grid else a.strategies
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
    with ProcessPoolExecutor() as pool:
        results = []
        for result in pool.map(one, jobs):
            results.append(result)
            if len(results) % 25 == 0:
                print(f"  {len(results)}/{len(jobs)} done", flush=True)

    capital = replay.SETTINGS["capital"]
    table = []
    for i, (name, _, _) in enumerate(strategies):
        per_day = results[i * len(days):(i + 1) * len(days)]
        trades = [p for day in per_day for p in day]
        table.append((sum(trades), name, [sum(d) for d in per_day], trades))
    table.sort(key=lambda r: r[0], reverse=True)

    width = max(len(r[1]) for r in table)
    print("\nProfit and loss after charges, in % of the capital of one day\n")
    print(f"{'strategy':<{width}}" + "".join(f"{d[5:]:>9}" for d in days)
          + f"{'total':>9}{'worst':>8}{'trades':>8}{'won':>6}")
    for total, name, per_day, trades in table[:15] if a.grid else table:
        won = f"{sum(p > 0 for p in trades) / len(trades) * 100:.0f}%" if trades else "-"
        print(f"{name:<{width}}" + "".join(f"{p / capital * 100:>+9.2f}" for p in per_day)
              + f"{total / capital * 100:>+9.2f}{min(per_day) / capital * 100:>+8.2f}{len(trades):>8}{won:>6}")
    if len(days) < 10:
        print(f"\nOnly {len(days)} day(s): the top row can easily be luck.")


if __name__ == "__main__":
    main()
