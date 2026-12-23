#!/usr/bin/env python3
"""Post-trade review: reads one day from Supabase, says what went right and wrong, saves it for review.html."""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from datetime import date, datetime, time as dtime, timedelta

import pandas as pd
import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bot"))
from options_live import IST, Store, UpstoxClient, charges, Config, load_instruments  # noqa: E402

STOPS = (2.75, 4.0, 5.0, 7.0)      # stop-loss sizes (%) compared for every trade
AFTER_MIN = 30                     # minutes checked after the exit
SQUAREOFF = dtime(15, 15)


def ist(ts: str) -> pd.Timestamp:
    return pd.Timestamp(ts).tz_convert("Asia/Kolkata").tz_localize(None)


def simulate(bars: pd.DataFrame, entry: float, qty: int, tp: float, sl: float) -> tuple[str, float]:
    """First of target / stop on 1-minute candles. If one candle touches both, the stop counts."""
    cfg = Config()
    hi, lo = entry * (1 + tp / 100), entry * (1 - sl / 100)
    px, how = None, "EOD"
    for _, b in bars.iterrows():
        if b["low"] <= lo:
            px, how = min(lo, b["open"]), "SL"
            break
        if b["high"] >= hi:
            px, how = hi, "TP"
            break
    if px is None:
        px = float(bars["close"].iloc[-1])
    return how, (px - entry) * qty - charges(cfg, entry * qty, px * qty)


def review_trade(t: dict, bars: pd.DataFrame | None, index: pd.DataFrame, tp: float) -> dict:
    entry, net, qty = float(t["entry_premium"]), float(t["net_pnl"]), int(t["qty"])
    start, end = ist(t["entry_ts"]), ist(t["exit_ts"])
    name = f"{start:%H:%M:%S} {t['symbol']} {float(t['strike']):g} {t['side']}"
    good, bad, whatif = [], [], {}
    (good if net > 0 else bad).append(f"net {net:+,.0f} ({t['exit_reason']})")

    if not index.empty:
        move = float(index["close"].iloc[-1]) - float(index["open"].iloc[0])
        right = (move > 0) == (t["side"] == "CE")
        (good if right else bad).append(
            f"{t['side']} was {'with' if right else 'against'} the day's index move ({move:+.0f} points)")

    if bars is None or bars.empty:
        bad.append("option candles not available (expired contract), price checks skipped")
        return {"name": name, "net": net, "good": good, "bad": bad, "whatif": whatif}

    minute = start.floor("min")
    before = bars[(bars.index < minute) & (bars.index >= minute - timedelta(minutes=5))]
    if len(before) >= 2:
        chg = (entry / float(before["open"].iloc[0]) - 1) * 100
        (good if chg >= 0 else bad).append(f"premium was {'rising' if chg >= 0 else 'falling'} "
                                           f"into the entry ({chg:+.1f}% in 5 min)")
    # the entry minute also holds prices from before the buy, so it is left out
    held = bars[(bars.index > minute) & (bars.index <= end)]
    if not held.empty:
        dip = (float(held["low"].min()) / entry - 1) * 100
        rise = (float(held["high"].max()) / entry - 1) * 100
        (good if rise >= -dip else bad).append(f"while held: best {rise:+.1f}%, worst {dip:+.1f}%")
    after = bars[(bars.index > end) & (bars.index <= end + timedelta(minutes=AFTER_MIN))]
    if not after.empty:
        hit = float(after["high"].max()) >= entry * (1 + tp / 100)
        if t["exit_reason"] == "SL":
            (bad if hit else good).append(
                f"after the stop the price {'still reached the target: stop too tight or entry early' if hit else 'did not reach the target: the stop saved money'}")

    rest = bars[(bars.index > minute) & (bars.index.time <= SQUAREOFF)]
    if not rest.empty:
        whatif = {sl: simulate(rest, entry, qty, tp, sl) for sl in STOPS}
    return {"name": name, "net": net, "good": good, "bad": bad, "whatif": whatif}


def group_tests(rows: list[dict]) -> list[dict]:
    """The bot's live target/stop comparisons, one line per pair."""
    out = {}
    for r in rows:
        m = r["meta"]
        g = out.setdefault((m["tp"], m["sl"]), {"tp": m["tp"], "sl": m["sl"], "n": 0, "won": 0, "net": 0.0})
        g["n"] += 1
        g["won"] += m["net"] > 0
        g["net"] = round(g["net"] + m["net"], 2)
    return [out[k] for k in sorted(out)]


def build_report(day: date, results: list[dict], summary: dict, tests: list[dict] = ()) -> str:
    wins = [r["net"] for r in results if r["net"] > 0]
    losses = [r["net"] for r in results if r["net"] <= 0]
    out = [f"# Trade review {day:%d %b %Y}", "",
           f"Trades: {len(results)} | won {len(wins)} | lost {len(losses)} | net {sum(wins) + sum(losses):+,.0f}"]
    if wins and losses:
        aw, al = sum(wins) / len(wins), -sum(losses) / len(losses)
        out.append(f"Average win {aw:,.0f}, average loss {al:,.0f}. "
                   f"Win rate needed to break even: {al / (aw + al) * 100:.0f}%.")
    checked = [r for r in results if r["whatif"]]
    if checked:
        out += ["", "## What if the stop-loss had been different",
                "Each trade on its own, from 1-minute candles, exit at target, stop or 15:15.", "",
                "| Stop | Targets hit | Stops hit | Net |", "|---|---|---|---|"]
        for sl in STOPS:
            rows = [r["whatif"][sl] for r in checked]
            out.append(f"| {sl}% | {sum(h == 'TP' for h, _ in rows)} | {sum(h == 'SL' for h, _ in rows)} "
                       f"| {sum(n for _, n in rows):+,.0f} |")
    if tests:
        out += ["", "## Live target / stop comparison (same entries, real bid prices)", "",
                "| Target / stop | Trades | Won | Net |", "|---|---|---|---|"]
        out += [f"| {g['tp']:g}% / {g['sl']:g}% | {g['n']} | {g['won']} | {g['net']:+,.0f} |" for g in tests]
    for r in results:
        out += ["", f"## {r['name']}"]
        out += [f"- Right: {x}" for x in r["good"]] + [f"- Wrong: {x}" for x in r["bad"]]
    skips = summary.get("skips") or {}
    if skips:
        out += ["", "## Why other setups were skipped", ""]
        out += [f"- {k}: {v}" for k, v in sorted(skips.items(), key=lambda kv: -kv[1])]
    out += ["", f"One day ({len(results)} trades) is too little to change a rule. Compare many days first."]
    return "\n".join(out)


def chart_text(trades: list[dict], bars_by_trade: list, candles: list[dict]) -> str:
    """The charts as numbers: index 5-minute candles and each option's 1-minute closes around the trade."""
    out = ["INDEX 5-minute candles (time open high low close):"]
    for c in candles:
        out.append(f"{c['symbol']} {ist(c['ts']):%H:%M} {c['open']} {c['high']} {c['low']} {c['close']}")
    out.append("OPTION PREMIUM 1-minute closes, from 15 minutes before entry to 5 after exit:")
    for t, bars in zip(trades, bars_by_trade):
        if bars is None or bars.empty:
            continue
        start, end = ist(t["entry_ts"]), ist(t["exit_ts"])
        part = bars[(bars.index >= start - timedelta(minutes=15)) & (bars.index <= end + timedelta(minutes=5))]
        out.append(f"{start:%H:%M:%S} {float(t['strike']):g} {t['side']} bought {t['entry_premium']} sold "
                   f"{t['exit_premium']} at {end:%H:%M:%S}: " + ", ".join(f"{i:%H:%M}={v:g}" for i, v in part["close"].items()))
    return "\n".join(out)


def ask_gemini(report: str) -> str:
    """Short AI opinion on the rule-based report. If it cannot run, returns the reason instead."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return "Not available: the GEMINI_API_KEY secret is not set."
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "strategy.md"), encoding="utf-8") as f:
        strategy = f.read()
    prompt = ("You review paper trades from an intraday index options bot. Use only the data below, "
              "invent no numbers. Read the index candles and the premium closes as charts and judge the trades "
              "against the intended strategy. In simple English give at most 8 short bullet points: where the "
              "bot broke the strategy (name trade times), what worked, and what to check over more days.\n\n"
              + strategy + "\n\n" + report)
    models = [os.environ.get("GEMINI_MODEL") or "gemini-flash-latest", "gemini-3.5-flash-lite"]
    error = ""
    for wait, model in zip((0, 10, 20, 0), (models[0], models[0], models[0], models[1])):
        time.sleep(wait)
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                              headers={"x-goog-api-key": key},
                              json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
            r.raise_for_status()
            parts = r.json()["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts).strip()
        except Exception as e:
            error = str(e)[:200]
            print(f"[gemini] {model} failed: {error}")
    return f"Not available: {error}"


RULES = {"against15": "Index moved against the trade in the last 15 min",
         "candle": "Last index candle was against the trade",
         "ceiling": "Premium was just under an earlier high"}
AGAINST_PCT = 0.08                 # index move over 15 minutes that counts as "against" (about 65 SENSEX points)
CEILING_PCT = 2.0                  # premium turned down from a high at most this far above the entry
WAIT_MIN = 10                      # "wait" test: how long to wait for an index candle in the trade's direction
TEST_TP, TEST_SL = 5.0, 3.0        # wide enough for 1-minute candles


def rule_check(t: dict, idx: pd.DataFrame | None, bars: pd.DataFrame | None) -> dict:
    """Which of the trader's rules would have blocked this trade, and what waiting one index candle would have done.
    Only candles finished before the entry are used for the rules. Nothing here changes the bot."""
    out = {"flags": [], "now": None, "wait": None, "wait_at": None}
    if idx is None or bars is None or idx.empty or bars.empty:
        return out
    minute, entry, qty = ist(t["entry_ts"]).floor("min"), float(t["entry_premium"]), int(t["qty"])
    d = 1 if t["side"] == "CE" else -1
    ib, ob = idx[idx.index < minute], bars[bars.index < minute].tail(45)
    if len(ib) >= 15:
        if (float(ib["close"].iloc[-1]) / float(ib["open"].iloc[-15]) - 1) * 100 * d <= -AGAINST_PCT:
            out["flags"].append("against15")
        if (float(ib["close"].iloc[-1]) - float(ib["open"].iloc[-1])) * d <= 0:
            out["flags"].append("candle")
    high = [float(x) for x in ob["high"]]
    if any(high[i] == max(high[i - 3:i + 4]) and entry <= high[i] <= entry * (1 + CEILING_PCT / 100)
           for i in range(3, len(high) - 3)):
        out["flags"].append("ceiling")
    live = bars[bars.index.time <= SQUAREOFF]
    if not live[live.index > minute].empty:
        out["now"] = round(simulate(live[live.index > minute], entry, qty, TEST_TP, TEST_SL)[1], 2)
    look = idx[(idx.index >= minute) & (idx.index < minute + timedelta(minutes=WAIT_MIN))]
    go = look[(look["close"] - look["open"]) * d > 0]
    if len(go):
        rest = live[live.index > go.index[0]]               # buy at the open of the next minute
        if not rest.empty:
            out["wait_at"] = f"{go.index[0]:%H:%M}"
            out["wait"] = round(simulate(rest, float(rest["open"].iloc[0]), qty, TEST_TP, TEST_SL)[1], 2)
    return out


def rules_text(trades: list[dict], checks: list[dict]) -> str:
    out = ["", "## The trader's rules, if they had been on", "", "| Rule | Blocked | Of these won | Their net |", "|---|---|---|---|"]
    for k, name in RULES.items():
        nets = [float(t["net_pnl"]) for t, c in zip(trades, checks) if k in c["flags"]]
        out.append(f"| {name} | {len(nets)} | {sum(n > 0 for n in nets)} | {sum(nets):+,.0f} |")
    both = list({c["wait_at"]: c for c in reversed(checks) if c["now"] is not None and c["wait"] is not None}.values())
    if both:
        out += ["", f"Waiting for one index candle in the trade's direction ({len(both)} separate moments, {TEST_TP:g}/{TEST_SL:g} exits): "
                f"entry at once {sum(c['now'] for c in both):+,.0f}, after the wait {sum(c['wait'] for c in both):+,.0f}."]
    return "\n".join(out)


def compact(bars) -> list:
    """1-minute candles as [minute of the day, open, high, low, close]."""
    if bars is None or bars.empty:
        return []
    return [[i.hour * 60 + i.minute] + [round(float(b[k]), 2) for k in ("open", "high", "low", "close")]
            for i, b in bars.iterrows()]


def opt_name(t: dict) -> str:
    return f"{t['symbol']} {float(t['strike']):g} {t['side']}"


def past_opinions(rows: list[dict]) -> str:
    """The trader's own blind opinions with the results, for the AI."""
    out = [f"{r['trade_date']} {r['trades']['side']}: {'would take' if r['take'] else 'only with a condition' if r.get('conditional') else 'would skip'} "
           f"({', '.join(r['tags']) or 'no reason'}{'; ' + r['note'] if r['note'] else ''}) -> net {float(r['trades']['net_pnl']):+.0f}"
           for r in rows if r.get("trades")]
    return ("\n\nTHE TRADER'S OWN OPINIONS on earlier trades, given before seeing the result. Say which of his reasons "
            "are proving right:\n" + "\n".join(out)) if out else ""


def save_review(store: Store, day_s: str, trades: list[dict], results: list[dict], ai: str, tests: list[dict], charts: dict,
                checks: list[dict]):
    """Two rows per day in 'events': the review, and its charts (separate, because they are big)."""
    meta = {"type": "review", "day": day_s, "ai": ai, "net": sum(r["net"] for r in results), "tests": tests,
            "trades": [{"id": t["id"], "opt": opt_name(t), "symbol": t["symbol"], "side": t["side"],
                        "entry_ts": t["entry_ts"], "exit_ts": t["exit_ts"], "entry": float(t["entry_premium"]),
                        "exit": float(t["exit_premium"]), "name": r["name"], "net": r["net"], "good": r["good"], "bad": r["bad"],
                        "whatif": {str(k): [h, round(n, 2)] for k, (h, n) in r["whatif"].items()}, **c}
                       for t, r, c in zip(trades, results, checks)]}
    ok = True
    for body, message in (({"type": "review_charts", "day": day_s, **charts}, f"Review charts for {day_s} saved"),
                          (meta, f"Trade review for {day_s} saved")):      # last: the page waits for this one
        store._req("DELETE", "events", {"kind": "eq.report", "meta->>type": f"eq.{body['type']}", "meta->>day": f"eq.{day_s}"})
        done = store._req("POST", "events", body={"run_id": trades[-1].get("run_id"), "ts": trades[-1]["exit_ts"],
                                                  "kind": "report", "message": message, "meta": body})
        ok = ok and done is not None
    print("[review] saved to Supabase" if ok else "[review] could not save (see message above)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="", help="YYYY-MM-DD, default: latest day with trades")
    a = ap.parse_args()
    missing = [k for k in ("SUPABASE_URL", "SUPABASE_SERVICE_KEY", "UPSTOX_ACCESS_TOKEN") if not os.environ.get(k)]
    if missing:
        sys.exit("Missing environment variables: " + ", ".join(missing))
    store = Store(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])

    def get(table, params):
        rows = store._req("GET", table, params)
        if rows is None:
            sys.exit(f"Could not read '{table}' from Supabase (see the message above).")
        return rows

    day_s = a.date
    if not day_s:
        last = get("trades", {"select": "trade_date", "order": "trade_date.desc", "limit": "1"})
        if not last:
            print("No trades in the database yet.")
            return
        day_s = last[0]["trade_date"]
    day = date.fromisoformat(day_s)
    trades = [t for t in get("trades", {"trade_date": f"eq.{day_s}", "select": "*", "order": "entry_ts.asc"})
              if t.get("exit_ts")]
    if not trades:
        print(f"No finished trades on {day_s}.")
        return
    summary = (get("daily_summary", {"trade_date": f"eq.{day_s}", "select": "*"}) or [{}])[0]
    candles = get("candles", {"trade_date": f"eq.{day_s}", "select": "symbol,ts,open,high,low,close", "order": "ts.asc"})
    tp = float(store.get_settings().get("tp_pct") or Config().tp_pct)

    client = UpstoxClient(os.environ["UPSTOX_ACCESS_TOKEN"])
    ins = load_instruments(sorted({t["symbol"] for t in trades}), tempfile.mkdtemp())
    today = day == datetime.now(IST).date()

    def minutes(key):
        try:
            return client.intraday(key, 1) if today else client.history(key, 1, day, day)
        except Exception as e:
            print(f"[upstox] {key}: {e}")
            return None

    cache, results, used = {}, [], []
    for t in trades:
        key = next((c["key"] for c in ins["opts"][t["symbol"]][t["side"]]
                    if c["strike"] == float(t["strike"]) and c["expiry"].isoformat() == t["expiry"]), None)
        if key and key not in cache:
            cache[key] = minutes(key)
        index = pd.DataFrame([c for c in candles if c["symbol"] == t["symbol"]])
        used.append(cache.get(key))
        results.append(review_trade(t, cache.get(key), index, tp))

    tests = group_tests(get("events", {"meta->>type": "eq.exit_test", "select": "meta", "order": "ts.asc",
                                       "and": f"(ts.gte.{day_s}T00:00:00+05:30,ts.lte.{day_s}T23:59:59+05:30)"}))
    text = build_report(day, results, summary, tests)
    spots = {s: minutes(ins["spot"][s]) for s in sorted({t["symbol"] for t in trades})}
    checks = [rule_check(t, spots[t["symbol"]], b) for t, b in zip(trades, used)]
    text += "\n" + rules_text(trades, checks)
    charts = {"index": {s: compact(b) for s, b in spots.items()},
              "opts": {opt_name(t): compact(b) for t, b in zip(trades, used)}}
    opinions = store._req("GET", "trade_feedback", {"select": "trade_date,take,conditional,tags,note,trades(side,net_pnl)",
                                                    "blind": "eq.true", "order": "trade_date.desc", "limit": "100"}) or []
    ai = ask_gemini(text + "\n\n" + chart_text(trades, used, candles) + past_opinions(opinions))
    if ai:
        text += "\n\n## AI opinion (Gemini)\n\n" + ai
    save_review(store, day_s, trades, results, ai, tests, charts, checks)
    print(text)
    with open(f"review_{day_s}.md", "w", encoding="utf-8") as f:
        f.write(text + "\n")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    main()
