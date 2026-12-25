"""Record live ticks (LTP, bid, ask) for Nifty, Sensex, VIX and options around the money. Never trades."""
import csv, os, time
from datetime import datetime, timedelta, time as dtime

import options_live as m

STRIKES = 10            # strikes on each side of the money
SPLIT, CLOSE = dtime(12, 30), dtime(15, 31)      # two runs a day: GitHub kills a job after 6 hours


TICKS_FROM, TICKS_TO = "10:15", "15:15"      # trading time: keep every tick; outside it only the candle


class DbTicks:
    """Copies the tradable strikes (ATM to 2 OTM, today's index) from the tick file to Supabase."""

    def __init__(self, store, path: str, now):
        self.store, self.path, self.pos, self.day = store, path, 0, now.date()
        self.info: dict = {}        # key -> (symbol, side, strike, expiry)
        self.buf: dict = {}         # (key, "HH:MM") -> ticks
        self.filled: set = set()    # keys whose earlier candles are saved
        # the minute a run starts in is incomplete; the earlier run has already saved it
        self.skip = f"{now:%H:%M}" if now.time() > dtime(9, 16) else ""

    def backfill(self, client):
        """1-minute candles of the previous trading day, and of today so far, for every new tradable strike."""
        for key in [k for k in self.info if k not in self.filled]:
            symbol, side, strike, expiry = self.info[key]
            try:
                old = client.history(key, 1, self.day - timedelta(days=1), self.day - timedelta(days=10))
                if not old.empty:
                    old = old[old.index.date == old.index[-1].date()]          # last trading day only
                now = client.intraday(key, 1)
                now = now[now.index < m.now_ist().replace(second=0, microsecond=0, tzinfo=None)]
            except Exception as e:
                print("earlier candles failed:", key, e, flush=True)
                continue
            rows = []
            for df in (old, now):
                total = 0                                       # volume is the running total of the day
                for ts, r in df.iterrows():
                    total += int(r["volume"])
                    rows.append({"trade_date": ts.date().isoformat(), "key": key, "minute": ts.tz_localize(m.IST).isoformat(),
                                 "symbol": symbol, "side": side, "strike": strike,
                                 "expiry": expiry.isoformat() if expiry else None, "ticks": None,
                                 "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
                                 "close": float(r["close"]), "volume": total})
            if not rows or self.store.insert("option_ticks", rows, on_conflict="key,minute"):   # never overwrites
                self.filled.add(key)

    def flush(self, feed, final: bool = False):
        if feed.ticks:
            with feed.lock:
                feed.ticks.flush()
        if not os.path.exists(self.path):
            return
        with open(self.path) as f:
            f.seek(self.pos)
            while (line := f.readline()).endswith("\n"):
                self.pos = f.tell()
                at, key, *values = line.strip().split(",")
                if key in self.info and at[:5] != self.skip:
                    ltp, bid, ask, volume = map(float, values)
                    self.buf.setdefault((key, at[:5]), []).append([float(at[6:]), ltp, bid, ask, int(volume)])
        current = f"{m.now_ist():%H:%M}"
        done = [k for k in self.buf if final or k[1] < current]
        if not done:
            return
        rows = []
        for key, minute in done:
            symbol, side, strike, expiry = self.info[key]
            start = datetime.combine(self.day, datetime.strptime(minute, "%H:%M").time(), m.IST)
            ticks = self.buf[(key, minute)]
            prices = [t[1] for t in ticks]
            rows.append({"open": prices[0], "high": max(prices), "low": min(prices), "close": prices[-1],
                         "volume": ticks[-1][4], "trade_date": self.day.isoformat(), "key": key, "minute": start.isoformat(),
                         "symbol": symbol, "side": side, "strike": strike,
                         "expiry": expiry.isoformat() if expiry else None, "ticks": ticks if TICKS_FROM <= minute < TICKS_TO else None})
        saved = self.store._req("POST", "option_ticks", {"on_conflict": "key,minute"}, rows,
                                "resolution=merge-duplicates,return=minimal")
        if saved is not None:                                 # on failure keep them and try again
            for k in done:
                del self.buf[k]


def main():
    token = os.environ["UPSTOX_ACCESS_TOKEN"]
    test_sec = int(os.environ.get("TEST_SECONDS", "0"))
    now = m.now_ist()
    if now.weekday() >= 5 and not test_sec:
        return
    end = SPLIT if now.time() < dtime(12, 0) else CLOSE
    client = m.UpstoxClient(token)
    ins = m.load_instruments(list(m.LIVE_INDEX))
    stamp = f"{now:%Y-%m-%d_%H%M}"
    feed = m.PriceFeed(token, f"ticks_{stamp}.csv")
    keys = set(ins["spot"].values()) | {ins["vix"]}
    seen: set = set()
    names = csv.writer(open(f"keys_{stamp}.csv", "w", newline=""))
    names.writerow(["key", "symbol", "side", "strike", "expiry", "lot"])
    url, key_ = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_KEY")
    db = DbTicks(m.Store(url, key_), f"ticks_{stamp}.csv", now) if url and key_ else None
    today = m.DAY_SYMBOLS.get(now.weekday(), [])
    started, checked = time.time(), 0.0
    while (time.time() - started < test_sec) if test_sec else (m.now_ist().time() < end):
        if time.time() - checked >= 60:                       # add strikes as the index moves
            checked = time.time()
            try:
                spots = client.rest_quotes(list(ins["spot"].values()))
                for sym, key in ins["spot"].items():
                    spot = float(spots[key]["last_price"])
                    for side in ("CE", "PE"):
                        chain = ins["opts"][sym][side]
                        expiry = min(c["expiry"] for c in chain if c["expiry"] >= now.date())
                        near = sorted((c for c in chain if c["expiry"] == expiry), key=lambda c: abs(c["strike"] - spot))
                        if db and sym in today:
                            db.info.setdefault(key, (sym, None, None, None))
                            chain_now = sorted((c for c in chain if c["expiry"] == expiry), key=lambda c: c["strike"])
                            atm = min(range(len(chain_now)), key=lambda i: abs(chain_now[i]["strike"] - spot))
                            for k in range(3):                # ATM, 1 OTM, 2 OTM: what the bot buys
                                i = atm + k if side == "CE" else atm - k
                                if 0 <= i < len(chain_now):
                                    c = chain_now[i]
                                    db.info[c["key"]] = (sym, side, c["strike"], c["expiry"])
                        for c in near[:2 * STRIKES + 1]:
                            keys.add(c["key"])
                            if c["key"] not in seen:
                                seen.add(c["key"])
                                names.writerow([c["key"], sym, side, c["strike"], c["expiry"], c["lot"]])
            except Exception as e:                            # keep recording if one refresh fails
                print("strike refresh failed:", e, flush=True)
        feed.want(list(keys))
        if db and int(time.time()) % 30 == 0:
            db.flush(feed)
            db.backfill(client)
        time.sleep(1)
    if db:
        db.flush(feed, final=True)
    feed.close(final=True)
    with open(f"ticks_{stamp}.csv") as f:
        print(f"keys: {len(keys)} | ticks: {sum(1 for _ in f)} | feed error: {feed.error or 'none'}")


if __name__ == "__main__":
    main()
