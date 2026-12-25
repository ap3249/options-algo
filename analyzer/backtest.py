"""Replay the live engine on past 1-minute candles (needs Upstox Plus). Places no orders, writes nothing to Supabase."""
import json, os, sys, time as real_time, traceback
from datetime import date, datetime, timedelta, time as dtime
from urllib.parse import quote
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))
import options_live as m

DAYS = int(os.environ.get("DAYS", "30"))
PESSIMISTIC = False             # order of high and low inside a 1-minute candle
STEPS = 20                      # simulated ticks per minute (one every 3 s)


class Clock:
    now = None
    def time(self): return self.now.timestamp()
    def sleep(self, s): pass


clock = Clock()
client = m.UpstoxClient(os.environ["UPSTOX_ACCESS_TOKEN"])
cache: dict = {}


def get(path, params=None):
    real_time.sleep(0.12)
    return client._get(path, params, tries=6).get("data") or {}


def minutes(key, day):
    """One day of 1-minute candles. Expired option keys look like 'NSE_FO|123|22-12-2026'."""
    if (key, day) not in cache:
        k = quote(key, safe="")
        path = (f"/v2/expired-instruments/historical-candle/{k}/1minute/{day}/{day}" if key.count("|") == 2
                else f"/v3/historical-candle/{k}/minutes/1/{day}/{day}")
        cache[(key, day)] = client._candles_to_df(get(path).get("candles", []))
    return cache[(key, day)]


class Replay:
    feed = None

    def __init__(self, day, half_spread):
        self.day, self.h = day, half_spread

    def price(self, key):
        df = minutes(key, self.day)
        now = clock.now.replace(tzinfo=None)
        start = now.replace(second=0, microsecond=0)
        i = df.index.searchsorted(start)
        if i < len(df) and df.index[i] == start:
            o, h, l, c = (float(df.iloc[i][x]) for x in ("open", "high", "low", "close"))
            path = (o, l, h, c) if (c >= o) != PESSIMISTIC else (o, h, l, c)
            pos = now.second / 60 * STEPS / (STEPS - 1) * 3
            j = min(int(pos), 2)
            px = path[j] + (path[j + 1] - path[j]) * min(pos - j, 1.0)
        elif i:
            px = float(df["close"].iloc[i - 1])
        else:
            return None
        return m.tick(px), float(df["volume"].iloc[:i].sum())

    def quotes(self, keys):
        out = {}
        for k in keys:
            p = self.price(k)
            if p:
                px, vol = p
                out[k] = {"last_price": px, "volume": vol,
                          "depth": {"buy": [{"price": m.tick(px * (1 - self.h))}],
                                    "sell": [{"price": m.tick(px * (1 + self.h))}]}}
        return out

    def intraday(self, key, interval=5):
        df = minutes(key, self.day)
        if interval > 1 and not df.empty:
            df = df.resample(f"{interval}min").agg(
                {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
        return df[df.index + timedelta(minutes=interval) <= clock.now.replace(tzinfo=None)]


class Engine(m.LiveEngine):
    def log(self, msg, *a, **k):
        if k.get("kind") == "ai":                        # the AI reading or why it failed
            ai_log["errors"].append(msg[:300])
            print("AI-LOG", msg[:120], flush=True)

    def wait_for_uptick(self, sym, key):
        ref = self.c.quotes([key])[key]["last_price"]
        for _ in range(int(self.o.uptick_timeout_sec // (60 / STEPS))):
            clock.now += timedelta(seconds=60 / STEPS)
            if self.c.quotes([key])[key]["last_price"] >= ref + self.o.uptick_step - 1e-9:
                return True
        return False


def instruments(sym, day, expiries):
    idx = m.LIVE_INDEX[sym]["fallback"]
    expiry = min(e for e in expiries if e >= day)
    if ("chain", sym, expiry) not in cache:
        rows = get("/v2/expired-instruments/option/contract", {"instrument_key": idx, "expiry_date": str(expiry)})
        chain = {"CE": [], "PE": []}
        for r in rows:
            chain[r["instrument_type"]].append({"key": r["instrument_key"], "strike": float(r["strike_price"]),
                                                "lot": int(r["lot_size"]), "expiry": expiry})
        cache[("chain", sym, expiry)] = chain
    return {"spot": {sym: idx}, "vix": m.VIX_FALLBACK, "opts": {sym: cache[("chain", sym, expiry)]}}


def run_day(day, sym, expiries, cfg, opts, out_dir):
    at = lambda t: datetime.combine(day, t, m.IST)
    clock.now = at(dtime(9, 15))
    eng = Engine(cfg, opts, Replay(day, cfg.slippage_pct / 100), instruments(sym, day, expiries), [sym], out_dir=out_dir)
    eng.trades_path = os.path.join(out_dir, f"trades_{day}.csv")
    eng.init_day(clock.now)
    t = at(dtime(9, 16))
    while t <= at(dtime(15, 16)):
        clock.now = t
        eng.on_poll(t); getattr(eng, "poll_tests", lambda *a: None)(t); getattr(eng, "poll_variants", lambda *a: None)(t)
        if t.minute % 5 == 0 and t.second == 9:
            eng.on_bar_close(t)
        eng.on_tick(t)
        eng.flush()
        t = max(clock.now, t) + timedelta(seconds=60 / STEPS)
    getattr(eng, "poll_tests", lambda *a: None)(clock.now, "RUN_END"); getattr(eng, "poll_variants", lambda *a: None)(clock.now, "RUN_END")
    return eng


ai_cache: dict = {}            # prompt -> answer, so both candle orders use the same AI reading
ai_log = {"ok": 0, "failed": 0, "provider": "", "errors": []}


def use_ai():
    """Answer the 23 Dec AI call (Groq format) with Groq if its key is set, else with Gemini."""
    post, groq = m.requests.post, os.environ.get("GROQ_API_KEY")
    gemini = os.environ.get("GEMINI_API_KEY")
    ai_log["provider"] = "groq openai/gpt-oss-120b" if groq else "gemini-flash-latest"
    os.environ.setdefault("GROQ_API_KEY", "unused")

    class Answer:
        def __init__(self, text): self.text_ = text
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": self.text_}}]}

    def call(url, timeout=40, json=None, headers=None):
        try:
            for n in range(6):                            # Gemini is often slow or times out
                try:
                    return ask(url, 180, json, headers)
                except Exception as e:
                    ai_log["errors"].append(f"{type(e).__name__}: {str(e)[:100]}")
                    if n == 5:
                        raise
                    real_time.sleep(20)
        finally:
            pass

    def ask(url, timeout, json, headers):
        system, user = (x["content"] for x in json["messages"])
        if user not in ai_cache:
            error = ""
            for wait in (7, 30, 60):
                real_time.sleep(wait if error else 7)     # stay under the free-tier rate limit
                if groq:
                    body = dict(json, model="openai/gpt-oss-120b", max_tokens=2000, reasoning_effort="low")
                    r = post(url, timeout=timeout, json=body, headers=headers)
                else:
                    r = post("https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent",
                             timeout=timeout, headers={"x-goog-api-key": gemini},
                             json={"systemInstruction": {"parts": [{"text": system}]},
                                   "contents": [{"role": "user", "parts": [{"text": user}]}],
                                   "generationConfig": {"responseMimeType": "application/json"}})
                if r.ok:
                    j = r.json()
                    ai_cache[user] = (j["choices"][0]["message"]["content"] if groq else
                                      "".join(x.get("text", "") for x in j["candidates"][0]["content"]["parts"]))
                    ai_log["ok"] += 1
                    break
                error = f"HTTP {r.status_code}: {r.text[:160]}"
            else:
                ai_cache[user] = ""                        # the engine then uses the number rules
                ai_log["failed"] += 1
                ai_log["errors"].append(error)
        return Answer(ai_cache[user])

    m.requests.post = call


def line(name, nets):
    n = len(nets)
    return f"{name}: {n} trades, {sum(x > 0 for x in nets)} won, net {sum(nets):+,.0f}" if n else f"{name}: no trades"


def main():
    m.time, m.now_ist = clock, lambda: clock.now
    with open(os.path.join(os.path.dirname(__file__), "params23.json")) as f:    # settings of the 23 Dec run
        p = json.load(f)
    p["entry_start"], p["entry_end"] = dtime.fromisoformat(p["entry_start"]), dtime.fromisoformat(p["entry_end"])
    cfg, opts, applied = m.replace(m.Config(), trend_mode="ai", ai_provider="groq", **p), m.LiveOpts(), {}
    use_ai()
    live_trend_mode = "ai"
    os.makedirs("out", exist_ok=True)

    today = datetime.now(m.IST).date()
    vix_daily = client.daily(m.VIX_FALLBACK, today - timedelta(days=1), today - timedelta(days=70))
    days = [d.date() for d in vix_daily.index][-DAYS:]
    days = [d for d in days if d == date(2026, 12, 23)]
    expiries = {s: sorted(date.fromisoformat(x) for x in get("/v2/expired-instruments/expiries",
                {"instrument_key": m.LIVE_INDEX[s]["fallback"]})) for s in m.LIVE_INDEX}

    expiries["SENSEX"] = sorted(set(expiries["SENSEX"]) | {date(2026, 12, 24)})   # seen in the list earlier today
    global PESSIMISTIC
    report = []
    for PESSIMISTIC in (False, True):
        report += replay_all(days, expiries, cfg, opts, applied, live_trend_mode) + [""]
        open("out/report.txt", "w").write("\n".join(report + [f"AI: {ai_log}"]) + "\n")


def replay_all(days, expiries, cfg, opts, applied, live_trend_mode):
    trades, tests, variants, rows, failed = [], {}, {}, [], []
    for day in days:
        for sym in m.DAY_SYMBOLS.get(day.weekday(), []):
            try:
                e = run_day(day, sym, expiries[sym], cfg, opts, "out")
            except Exception as ex:
                traceback.print_exc()
                failed.append(f"{day} {sym}: {type(ex).__name__}: {str(ex)[:150]}")
                continue
            trades += [dict(t, day=day, sym=sym) for t in e.trades]
            for k, v in getattr(e, "test_done", {}).items():
                tests.setdefault(k, []).extend(v)
            for k, v in getattr(e, "vdone", {}).items():
                variants.setdefault(k, []).extend(v)
            rows.append(f"{day} {day:%a} {sym}: {len(e.trades)} trades, official {e.realized:+,.0f}, "
                        f"after-limit {e.shadow_realized:+,.0f}")
            print("done", day, sym, flush=True)

    t = pd.DataFrame(trades)
    rep = ["===== " + ("PESSIMISTIC" if PESSIMISTIC else "OPTIMISTIC") + " candle order =====",
           f"Days: {days[0]} to {days[-1]} ({len(rows)} traded)",
           f"mode={cfg.entry_mode} tp={cfg.tp_pct} sl={cfg.sl_pct} capital={cfg.capital:,.0f} "
           f"min_premium={cfg.min_premium} trend={cfg.trend_mode} (live: {live_trend_mode}) settings={sorted(applied)}"]
    if not t.empty:
        for label, g in [("ALL", t)] + [(f"{s}", g) for s, g in t.groupby("sym")] + [(f"{s}", g) for s, g in t.groupby("phase")]:
            rep.append(line(label, list(g.net_pnl)) + f", charges {g.charges.sum():,.0f}")
        rep.append("exits: " + str(t.exit_reason.value_counts().to_dict()))
        t.to_csv(f"out/all_trades_{int(PESSIMISTIC)}.csv", index=False)
    else:
        rep.append("No trades")
    rep += [line(f"test {a:g}/{b:g}", v) for (a, b), v in sorted(tests.items())]
    rep += [line(f"variant {n} {s}", v) for (n, s), v in sorted(variants.items())]
    return rep + ["Per day:"] + rows + ["Failed days:"] + failed

if __name__ == "__main__":
    main()
