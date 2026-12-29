"""Record live ticks (LTP, bid, ask) for Nifty, Sensex, VIX and options around the money. Never trades.

ticks_*.csv: time,key,ltp,bid,ask,volume
depth_*.csv: time,key, then bid,bid_qty,ask,ask_qty for each of the 5 order book levels, best first.
candles_*.csv: symbol,time,open,high,low,close: 5 minute index candles from before recording starts (for replay.py).
A depth row is written together with each option tick row. It is a separate file (and artifact), so a
sync script that does not know about it cannot delete it."""
import csv, math, os, time
from datetime import datetime, timedelta, time as dtime

import options_live as m

STRIKES = 30            # minimum strikes on each side of the money; a bigger recent move widens it
MOVE_DAYS = 60          # trading days searched for the biggest daily move
OTM_EXTRA = 2           # the bot buys up to 2 strikes OTM, so keep that many beyond the move
CLOSE = dtime(15, 31)   # start at 09:50 or later: GitHub kills a job after 6 hours


TICKS_FROM, TICKS_TO = "09:50", "15:15"      # keep every tick; outside this window only the candle
DB_STRIKES = 5          # strikes on each side of ATM: 22 options + the index


DEPTH_LEVELS = 5


class WithDepth:
    """Stands in for the tick file: each tick row also writes that instrument's order book to the depth file."""

    def __init__(self, ticks, depth):
        self.ticks, self.depth, self.books = ticks, depth, {}

    def write(self, line: str):
        self.ticks.write(line)
        try:                                        # the book must never stop the price recording
            at, key, _ = line.split(",", 2)
            book = self.books.get(key)
            if book:                                # indexes have no order book
                values = []
                for i in range(DEPTH_LEVELS):
                    q = book[i] if i < len(book) else {}
                    values += [float(q.get("bidP") or 0), int(q.get("bidQ") or 0),
                               float(q.get("askP") or 0), int(q.get("askQ") or 0)]
                self.depth.write(f"{at},{key},{','.join(map(str, values))}\n")
        except Exception as e:
            print("depth row failed:", e, flush=True)

    def flush(self):
        self.ticks.flush()
        self.depth.flush()

    def close(self):
        self.ticks.close()
        self.depth.close()


class DepthFeed(m.PriceFeed):
    """The bot's price feed, also recording the 5 level order book."""

    def __init__(self, token: str, ticks_path: str, depth_path: str):
        super().__init__(token, ticks_path)
        self.ticks = WithDepth(self.ticks, open(depth_path, "a", encoding="utf-8"))

    def on_message(self, msg: dict):
        for key, f in (msg.get("feeds") or {}).items():
            level = ((f.get("fullFeed") or {}).get("marketFF") or {}).get("marketLevel") or {}
            if level.get("bidAskQuote") and self.ticks:
                self.ticks.books[key] = level["bidAskQuote"]
        super().on_message(msg)


class DbTicks:
    """Copies the strikes around ATM (today's index) from the tick file to Supabase."""

    def __init__(self, store, path: str, now):
        self.store, self.path, self.pos, self.day = store, path, 0, now.date()
        self.info: dict = {}        # key -> (symbol, side, strike, expiry)
        self.buf: dict = {}         # (key, "HH:MM") -> ticks
        self.filled: set = set()    # keys whose earlier candles are saved
        self.copied: set = set()    # keys whose ticks are read up to self.pos
        # the minute a run starts in is incomplete, so it is not saved from ticks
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

    def add(self, line: str, wanted):
        at, key, *values = line.strip().split(",")
        if key in wanted and at[:5] != self.skip:
            ltp, bid, ask, volume = map(float, values)
            self.buf.setdefault((key, at[:5]), []).append([float(at[6:]), ltp, bid, ask, int(volume)])

    def flush(self, feed, final: bool = False):
        if feed.ticks:
            with feed.lock:
                feed.ticks.flush()
        if not os.path.exists(self.path):
            return
        with open(self.path) as f:
            new = set(self.info) - self.copied
            if new and self.pos:            # a strike that just came into range: take its ticks since the start
                while f.tell() < self.pos:
                    self.add(f.readline(), new)
            self.copied |= new
            f.seek(self.pos)
            while (line := f.readline()).endswith("\n"):
                self.pos = f.tell()
                self.add(line, self.info)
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


def strikes_needed(client, key: str, strikes: list, today) -> int:
    """Strikes on each side that cover the index's biggest recent daily high-low range.
    Taken at the start, so a strike traded later in the day already has all its ticks."""
    try:
        df = client.daily(key, today - timedelta(days=1), today - timedelta(days=100)).tail(MOVE_DAYS)
        move = float((df["high"] - df["low"]).max())
        levels = sorted(set(strikes))
        step = min(b - a for a, b in zip(levels, levels[1:]))
        n = max(STRIKES, math.ceil(move / step) + OTM_EXTRA)
        print(f"{key}: biggest daily move {move:.0f}, step {step:g} -> {n} strikes each side", flush=True)
        return n
    except Exception as e:
        print(f"daily moves failed for {key}, using {STRIKES}:", e, flush=True)
        return STRIKES


def save_early_candles(client, spots: dict, path: str):
    """The index candles from the open to 09:50, which replay.py needs and the ticks do not cover."""
    rows = []
    for sym, key in spots.items():
        try:
            df = client.intraday(key, 5)
            for ts, x in df[df.index.time < dtime(9, 50)].iterrows():
                rows.append([sym, f"{ts:%H:%M}", x["open"], x["high"], x["low"], x["close"]])
        except Exception as e:
            print(f"early candles failed for {sym}:", e, flush=True)
    with open(path, "w", newline="") as f:
        csv.writer(f).writerows(rows)
    print(f"early index candles saved: {len(rows)}", flush=True)


def summary(path: str) -> str:
    """Totals for the run log: tick count, speed, the longest silence of the whole feed and file size."""
    ticks, gap, gap_at, last = 0, 0.0, "-", None
    per_key: dict = {}
    with open(path) as f:
        for line in f:
            at, key = line.split(",", 2)[:2]
            sec = int(at[:2]) * 3600 + int(at[3:5]) * 60 + float(at[6:])
            if last is not None and sec - last > gap:
                gap, gap_at = sec - last, at[:8]
            first = sec if last is None else first
            last = sec
            ticks += 1
            per_key[key] = per_key.get(key, 0) + 1
    span = (last - first) if ticks else 0
    busiest = max(per_key.values()) / span if span else 0
    return (f"ticks: {ticks} | instruments with ticks: {len(per_key)} | busiest: {busiest:.2f}/s | "
            f"longest gap: {gap:.1f}s at {gap_at} | file: {os.path.getsize(path) / 1e6:.0f} MB")


def main():
    token = os.environ["UPSTOX_ACCESS_TOKEN"]
    test_sec = int(os.environ.get("TEST_SECONDS", "0"))
    now = m.now_ist()
    if now.weekday() >= 5 and not test_sec:
        return
    client = m.UpstoxClient(token)
    ins = m.load_instruments(list(m.LIVE_INDEX))
    stamp = f"{now:%Y-%m-%d_%H%M}"
    feed = DepthFeed(token, f"ticks_{stamp}.csv", f"depth_{stamp}.csv")
    keys = set(ins["spot"].values()) | {ins["vix"]}
    seen: set = set()
    names = csv.writer(open(f"keys_{stamp}.csv", "w", newline=""))
    names.writerow(["key", "symbol", "side", "strike", "expiry", "lot"])
    url, key_ = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_KEY")
    db = DbTicks(m.Store(url, key_), f"ticks_{stamp}.csv", now) if url and key_ else None
    today = m.DAY_SYMBOLS.get(now.weekday(), [])
    started, checked = time.time(), 0.0
    width: dict = {}        # symbol -> strikes on each side
    while (time.time() - started < test_sec) if test_sec else (m.now_ist().time() < CLOSE):
        if time.time() - checked >= 60:                       # add strikes as the index moves
            checked = time.time()
            try:
                spots = client.rest_quotes(list(ins["spot"].values()))
                for sym, key in ins["spot"].items():
                    spot = float(spots[key]["last_price"])
                    if sym not in width:
                        width[sym] = strikes_needed(client, key, [c["strike"] for c in ins["opts"][sym]["CE"]], now.date())
                    for side in ("CE", "PE"):
                        chain = ins["opts"][sym][side]
                        expiry = min(c["expiry"] for c in chain if c["expiry"] >= now.date())
                        near = sorted((c for c in chain if c["expiry"] == expiry), key=lambda c: abs(c["strike"] - spot))
                        if db and sym in today:
                            db.info.setdefault(key, (sym, None, None, None))
                            chain_now = sorted((c for c in chain if c["expiry"] == expiry), key=lambda c: c["strike"])
                            atm = min(range(len(chain_now)), key=lambda i: abs(chain_now[i]["strike"] - spot))
                            for i in range(atm - DB_STRIKES, atm + DB_STRIKES + 1):
                                if 0 <= i < len(chain_now):
                                    c = chain_now[i]
                                    db.info[c["key"]] = (sym, side, c["strike"], c["expiry"])
                        for c in near[:2 * width[sym] + 1]:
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
    save_early_candles(client, ins["spot"], f"candles_{stamp}.csv")
    print(f"keys: {len(keys)} | {summary(f'ticks_{stamp}.csv')} | depth file: {os.path.getsize(f'depth_{stamp}.csv') / 1e6:.0f} MB | feed error: {feed.error or 'none'}")


if __name__ == "__main__":
    main()
