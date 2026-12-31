#!/usr/bin/env python3
"""Can losing trades be avoided by looking at the market at the moment of entry?

    python loss_filter.py                 every recorded day, rules as strategy A runs live (with sideways)
    python loss_filter.py --b             strategy B

1. Replays each day and notes, for every trade, what the market looked like when it was bought.
2. Looks for one "do not buy when ..." rule on all days but one, then tries it on the day left out.
   Only that second part says anything about new days.
The trades with their numbers are saved in ~/ticks/trade_features.csv. The live bot is not changed.
"""
import argparse
import bisect
import contextlib
import csv
import glob
import io
import os
import tempfile
from datetime import datetime

import replay
import options_live as m
import sideways

NAMES = {"hour": "time of day (hours)", "premium": "option price", "premium_range": "option range in last 6 min %",
         "premium_move": "option move in last 1 min %", "index_move": "index move in last 15 min, in trade direction %",
         "index_range": "index range in last hour %", "spread": "bid-ask spread %",
         "book": "share of buy quantity in the order book"}


def window(d, second: float, seconds: int) -> list:
    """Traded prices of one instrument in the seconds before `second`."""
    return list(d[1][bisect.bisect_left(d[0], second - seconds):bisect.bisect_right(d[0], second)])


def features(data: dict, fill: dict) -> dict:
    t, at, key = fill["trade"], fill["in"], fill["key"]
    opt, index = data[key], data[replay.SPOT[t["symbol"]]]
    i = bisect.bisect_right(opt[0], at) - 1
    six, one = window(opt, at, 360), window(opt, at, 60)
    quarter, hour = window(index, at, 900), window(index, at, 3600)
    sign = 1 if t["side"] == "CE" else -1
    out = {"hour": at / 3600, "premium": t["entry_premium"]}
    if six:
        out["premium_range"] = (max(six) - min(six)) / min(six) * 100
    if one:
        out["premium_move"] = (one[-1] / one[0] - 1) * 100
    if quarter:
        out["index_move"] = (quarter[-1] / quarter[0] - 1) * 100 * sign
        out["index_range"] = (max(hour) - min(hour)) / hour[-1] * 100
    if i >= 0 and opt[3][i] > 0:
        out["spread"] = (opt[3][i] - opt[2][i]) / opt[3][i] * 100
    return out


def day_trades(day: str, path: str, strategy_b: bool, folder: str) -> list:
    fills: list = []
    replay.LOADED.clear()
    with tempfile.TemporaryDirectory() as out_dir, contextlib.redirect_stdout(io.StringIO()):
        replay.run_day(day, path, strategy_b, out_dir, (), {}, fills)
    if not fills:
        return []
    data = replay.LOADED[path][0]
    depth = os.path.join(folder, f"depth_{day}.csv.gz")
    books = replay.books_at(depth, [(f["key"], f["in"]) for f in fills]) if os.path.exists(depth) else [None] * len(fills)
    rows = []
    for f, book in zip(fills, books):
        t = f["trade"]
        if t["phase"] != "official":
            continue
        row = {"day": day, "time": t["entry_time"], "side": t["side"], "strike": t["strike"], "net": t["net_pnl"],
               "exit": t["exit_reason"], **features(data, f)}
        if book:
            buy = sum(float(book[i + 1]) for i in range(0, 20, 4))
            sell = sum(float(book[i + 3]) for i in range(0, 20, 4))
            if buy + sell:
                row["book"] = buy / (buy + sell)
        rows.append(row)
    return rows


def skipped(row: dict, rule) -> bool:
    name, above, limit = rule
    return name in row and (row[name] > limit if above else row[name] < limit)


def best_rule(rows: list):
    """The "do not buy when a number is above / below a limit" rule that would have added the most.
    It must skip at least 3 trades and at most half of them. None if nothing helps."""
    best, gain = None, 0.0
    for name in NAMES:
        values = sorted(r[name] for r in rows if name in r)
        for i in range(1, len(values)):
            limit = (values[i - 1] + values[i]) / 2
            for above in (True, False):
                out = [r for r in rows if skipped(r, (name, above, limit))]
                if not 3 <= len(out) <= len(rows) / 2:
                    continue
                saved = -sum(r["net"] for r in out)
                if saved > gain:
                    best, gain = (name, above, limit), saved
    return best


def describe(rule) -> str:
    name, above, limit = rule
    return f"skip when {NAMES[name]} is {'above' if above else 'below'} {limit:.2f}"


def effect(rows: list, rule) -> tuple:
    out = [r for r in rows if rule and skipped(r, rule)]
    return len(out), -sum(r["net"] for r in out if r["net"] < 0), sum(r["net"] for r in out if r["net"] > 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--b", action="store_true", help="strategy B")
    ap.add_argument("--dir", default=os.environ.get("TICKS_DIR") or os.path.expanduser("~/ticks"))
    a = ap.parse_args()
    sideways.install()
    rows, days = [], []
    for path in sorted(glob.glob(os.path.join(a.dir, "ticks_*.csv.gz"))):
        day = os.path.basename(path)[6:16]
        if not replay.early_candles(day, a.dir) or datetime.strptime(day, "%Y-%m-%d").weekday() not in m.DAY_SYMBOLS:
            continue
        print(f"reading {day}...", flush=True)
        got = day_trades(day, path, a.b, a.dir)
        rows += got
        days.append(day)
    if not rows:
        raise SystemExit("No trades to study")
    with open(os.path.join(a.dir, "trade_features.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["day", "time", "side", "strike", "net", "exit", *NAMES])
        w.writeheader()
        w.writerows(rows)

    wins = [r for r in rows if r["net"] > 0]
    losses = [r for r in rows if r["net"] <= 0]
    print(f"\n{len(rows)} trades on {len(days)} days: {len(wins)} won, {len(losses)} lost, "
          f"total {sum(r['net'] for r in rows):+,.0f}\n")
    print(f"{'at the time of buying':<48}{'winners':>10}{'losers':>10}")
    for name, label in NAMES.items():
        mean = lambda group: [r[name] for r in group if name in r]
        w_, l_ = mean(wins), mean(losses)
        if w_ and l_:
            print(f"{label:<48}{sum(w_) / len(w_):>10.2f}{sum(l_) / len(l_):>10.2f}")

    rule = best_rule(rows)
    print("\nBest rule when it may see all days (this part always looks good):")
    if rule:
        n, saved, lost = effect(rows, rule)
        print(f"  {describe(rule)}: skips {n} trades, avoids {saved:,.0f} of loss, gives up {lost:,.0f} of profit")
    else:
        print("  no rule helps")

    print("\nHonest test: rule chosen on the other days, used on the day left out")
    total_saved = total_lost = 0.0
    for day in days:
        rule = best_rule([r for r in rows if r["day"] != day])
        n, saved, lost = effect([r for r in rows if r["day"] == day], rule)
        total_saved, total_lost = total_saved + saved, total_lost + lost
        print(f"  {day}: {describe(rule) if rule else 'no rule'}\n"
              f"              skipped {n}, loss avoided {saved:,.0f}, profit given up {lost:,.0f}, change {saved - lost:+,.0f}")
    print(f"\nTOTAL on unseen days: loss avoided {total_saved:,.0f} | profit given up {total_lost:,.0f} | "
          f"change {total_saved - total_lost:+,.0f}")
    print("A rule is worth watching only if this change is clearly positive and the same rule keeps coming up.")
    if len(rows) < 100:
        print(f"Only {len(rows)} trades: too few to trust any rule yet.")


if __name__ == "__main__":
    main()
