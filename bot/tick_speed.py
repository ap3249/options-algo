#!/usr/bin/env python3
"""Compare how smoothly ticks arrived on different days (10:15 to 15:15).

    python tick_speed.py 2026-12-30 2026-12-31

This is not the delay from the exchange: tick files only hold the time each tick reached the recorder.
"""
import gzip
import os
import sys

FOLDER = os.environ.get("TICKS_DIR") or os.path.expanduser("~/ticks")


def seconds(at: str) -> float:
    return int(at[:2]) * 3600 + int(at[3:5]) * 60 + float(at[6:])


def stats(day: str) -> None:
    times: dict = {}
    with gzip.open(os.path.join(FOLDER, f"ticks_{day}.csv.gz"), "rt") as f:
        header = f.readline().strip().split(",")
        at, key = header.index("time"), header.index("key")
        for line in f:
            row = line.split(",")
            if "10:15" <= row[at][:5] < "15:15":
                times.setdefault(row[key].strip(), []).append(seconds(row[at]))
    # the 20 busiest instruments, so quiet far strikes do not count as delays
    busiest = sorted(times.values(), key=len, reverse=True)[:20]
    gaps = sorted(b - a for t in busiest for a, b in zip(t, t[1:]))
    if not gaps:
        print(f"{day}: no ticks between 10:15 and 15:15")
        return
    print(f"{day:<12}{gaps[len(gaps) // 2] * 1000:>10.0f} ms{gaps[int(len(gaps) * 0.99)] * 1000:>10.0f} ms"
          f"{gaps[-1]:>9.1f} s")


print(f"{'day':<12}{'usual gap':>13}{'99% under':>13}{'longest':>11}")
for d in sys.argv[1:]:
    stats(d)
