#!/usr/bin/env python3
"""
Live PAPER trading (forward test) of the options strategy on Upstox market data.

*** NO REAL ORDERS are ever placed. This script only READS market data. ***

Strategy rules (all in this one file):
  * runs only during market hours, squares off at 15:15, stops for the day at +10% / -8%
  * Mon/Tue trade NIFTY, Wed/Thu trade SENSEX, no trades on Friday
  * from 10:15 the trend is read every 30 minutes (AI and number rules must agree, rules alone if the AI is down): UP -> CE, DOWN -> PE,
    SIDEWAYS -> PE near the top of the range, CE near its bottom, nothing in the middle. A change needs 2 equal readings
  * entry is read on the OPTION PREMIUM (live websocket LTP, REST every 2 seconds as backup): the premium must first FALL, then go flat
    (consolidate), and the buy happens at the cheap end of that flat box. No 1-minute candle confirmation.
  * India VIX band + 5-minute bar range must be neither too low nor too high
  * instruments: Nifty (NSE) and, optionally, Sensex (BSE) weekly options
  * option premium >= 50, not too far OTM, real option volume + bid/ask spread filters
  * after a setup, buy only once the premium ticks above its price at setup time (websocket LTP)
  * +2% take profit / -2.75% stop loss on the option premium
  * all P&L is net of brokerage, STT, exchange fees, GST, stamp duty

Fills are simulated on the real order book: BUY at best ask, SELL at best bid.

Requires: pip install upstox-python-sdk (live price websocket)

Environment variables
---------------------
  UPSTOX_ACCESS_TOKEN    required. An Upstox "Analytics Token" (read-only, valid 1 year) is enough.
  SUPABASE_URL           optional. Project URL, e.g. https://abcd.supabase.co
  SUPABASE_SERVICE_KEY   optional. The service_role key. Keep it secret: never put it in the UI.
  GEMINI_API_KEY         optional. Lets the AI (Gemini) read the index candles and decide the trend.
  GROQ_API_KEY           optional. Same, with Groq (ai_provider "groq").
  ANTHROPIC_API_KEY      optional. Same, if ai_provider is set to "anthropic". Without a key the number rules decide.
  GITHUB_RUN_URL         optional. Stored with the run so the dashboard can link to the log.
Without the Supabase variables the script still works and only writes local log / CSV files.

Usage
-----
  python options_live.py --check     smoke test: keys, lot size, expiry, candles, Supabase
  python options_live.py             live paper run (normally started by GitHub Actions)

Daily limits
------------
+10% / -8% of the day's starting capital are the OFFICIAL limits. When one is hit the official
P&L is frozen. By default the script keeps taking paper trades afterwards and marks them
"after_limit", so you can see what would have happened. Use --no-continue to stop instead.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import sys
import threading
import time
import traceback
from dataclasses import asdict, dataclass, fields, replace
from datetime import date, datetime, time as dtime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import upstox_client


IST = ZoneInfo("Asia/Kolkata")
BASE = "https://api.upstox.com"
INSTR_URLS = {
    "NSE": "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
    "BSE": "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
}
VIX_FALLBACK = "NSE_INDEX|India VIX"
# underlying -> where its spot index and options live in the Upstox instrument files.
# The fallback keys are guesses used only if the name is not found - run --check to confirm.
LIVE_INDEX = {
    "NIFTY": {"exch": "NSE", "fo": "NSE_FO", "idx_seg": "NSE_INDEX", "idx_name": "nifty 50",
              "fallback": "NSE_INDEX|Nifty 50"},
    "SENSEX": {"exch": "BSE", "fo": "BSE_FO", "idx_seg": "BSE_INDEX", "idx_name": "sensex",
               "fallback": "BSE_INDEX|SENSEX"},
}
# weekday (Mon=0) -> what to trade that day
DAY_SYMBOLS = {0: ["NIFTY"], 1: ["NIFTY"], 2: ["SENSEX"], 3: ["SENSEX"]}
BAR = timedelta(minutes=5)


@dataclass
class LiveOpts:
    min_opt_volume: int = 1000      # option volume traded today (quantity)
    max_spread_pct: float = 1.0     # (ask-bid)/ask; with a 2% target a wide spread kills the edge
    poll_sec: float = 2.0           # how often LTP is read (entry and exit) without the websocket
    feed_poll_sec: float = 0.5      # the same while the websocket delivers prices
    bar_grace_sec: int = 8          # wait after the 5-min boundary so the candle is published
    max_runtime_min: int = 345      # GitHub jobs are killed at 6h; stop cleanly before that
    uptick_step: float = 0.10       # buy once LTP is this much above the price at setup time
    uptick_timeout_sec: int = 30    # no uptick within this time: the setup is skipped


# --------------------------------------------------------------------------- strategy rules
@dataclass
class Config:
    capital: float = 100_000.0
    daily_target_pct: float = 10.0
    daily_max_loss_pct: float = 8.0
    alloc_pct: float = 100.0            # share of equity usable for one position
    max_trades_per_day: int = 8
    continue_after_limit: bool = True   # keep paper trading after +10% / -8% (marked after_limit)
    max_shadow_trades: int = 20         # cap for those after-limit trades
    cooldown_bars: int = 3              # 5-minute bars to wait after an exit before the next entry (3 = 15 min)

    # day trend (decided once at entry_start) and tick entry, all in % of the index
    entry_mode: str = "zone"            # "zone" (index resistance/support), "premium" (option falls, then flat box), "consolidation" (index box), "pullback" or "box_low" (premium box, buy as it lifts off the low)
    # "zone" mode: all levels are read on the INDEX 1-minute chart, in % of the index
    react_min_pct: float = 0.03         # even a small turn from a level counts (about 8 NIFTY points)
    zone_width_pct: float = 0.03        # half width of the zone around the level (about 8 points)
    zone_base_bars: int = 10            # candles up to the turn that are checked for consolidation
    zone_strong_bars: int = 6           # this many of them close near the level = strong zone
    box_bars: int = 10                  # 1-minute bars that make the box (10 = last 10 minutes)
    box_min_range_pct: float = 0.04     # box narrower than this: too tight to trade
    box_max_range_pct: float = 0.10     # box wider than this: not a consolidation
    box_drift_max: float = 0.45         # box start->end drift at most 45% of its range (flat, not sliding)
    box_entry_zone: float = 0.25        # buy in the cheapest 25% of the box (index high for PE, low for CE)
    fall_min_pct: float = 0.20          # the box must already sit this far beyond the day's open, in trend direction
    # "premium" mode: all in % of the OPTION premium (box_bars, box_drift_max, box_entry_zone apply too)
    opt_fall_min_pct: float = 6.0       # premium must fall at least this much from its recent high to the box top
    opt_swing_pct: float = 3.0          # a rise/fall of this size counts as a turn; the fall is measured from the latest high
    opt_box_min_range_pct: float = 0.8  # premium box narrower than this: dead
    opt_box_max_range_pct: float = 8.0  # wider than this: not a consolidation
    # the fall is judged RELATIVE to the premium's own chart (opt_fall_min_pct now only helps swing_high() tell a new fall from an old one)
    opt_fall_mult: float = 6.0          # fall (swing high -> now) must be at least this many times the premium's average 1-minute candle
    opt_fall_box_mult: float = 3.0      # ...and at least this many times the height of the box that formed after it
    opt_fall_min_bars: int = 6          # the fall must take at least this many 1-minute bars (one candle is not a fall)
    opt_fall_max_single: float = 0.5    # no single candle may account for more than this share of the fall
    # "box_low" mode: the option premium goes flat, comes to the low of that box and starts to lift
    low_box_bars: int = 6               # finished 1-minute candles that make the box
    low_box_min_range_pct: float = 3.0  # box narrower than this (% of premium): no room for a target
    low_box_max_range_pct: float = 15.0 # wider than this: not a consolidation
    low_box_zone: float = 0.35          # buy only in the lowest 35% of the box
    low_box_lift: float = 0.10          # price must already be this share of the box above its recent low
    # target/stop pairs (% of premium) tracked in parallel on every entry, for comparison only
    test_exits: str = "2/2.75,3/3,5/3,7/5"
    # shadow variants "name:min-max box %:target/stop %", recorded only, never touch paper P&L ("" = off)
    variants: str = "A:3-15:2/2.75,B:3-15:5/3,C:15-30:7/5,D:15-30:10/6,E:30-40:12/8"
    variant_risk_pct: float = 1.0       # capital lost if a variant's stop is hit (same rupee risk for all)
    zone_strong_touches: int = 2        # box with this many bounces off its cheap end = strong zone: no cooldown after a non-stop exit
    trend_min_move_pct: float = 0.15    # price must be at least this far from the day's open
    trend_mode: str = "both"            # "both" (AI and rules must agree; rules alone if the AI is down), "ai", "rules"
    ai_min_confidence: int = 60         # below this the AI verdict counts as UNCLEAR
    ai_provider: str = "gemini"         # "gemini", "groq" or "anthropic". If its key is missing, any key that is set is used
    gemini_model: str = "gemini-flash-latest"
    trend_recheck_min: int = 30         # read the trend again this often (0 = once at entry_start, then locked)
    range_edge: float = 0.30            # SIDEWAYS: trade only in the top / bottom 30% of the range
    range_min_pct: float = 0.15         # SIDEWAYS: range narrower than this (% of the index) is not traded
    ai_model: str = "openai/gpt-oss-120b"       # used with "anthropic" or "groq"; set a Claude model name for "anthropic"
    groq_model: str = "openai/gpt-oss-120b"     # also the fallback when Gemini fails
    think_every_sec: int = 10           # how often the "what I am thinking" line is written to the activity log
    pullback_min_pct: float = 0.10      # bounce (down day) / dip (up day) needed before an entry
    turn_pct: float = 0.03              # ...and this much move back in the trend direction

    # market hours (times refer to BAR END)
    entry_start: dtime = dtime(10, 15)  # first 30-60 min are noisy; setup also needs ~1.5h of bars
    entry_end: dtime = dtime(14, 30)
    squareoff: dtime = dtime(15, 15)

    # volatility filter (India VIX of the previous close)
    vix_min: float = 12.0
    vix_max: float = 22.0
    iv_mult: float = 1.0                # index IV ~ India VIX
    risk_free: float = 0.065
    min_dte: int = 0                    # 0 = trade the current week's expiry, including on expiry day

    # intraday volatility filter: average 5-minute bar range (high-low as % of close)
    bar_range_min_pct: float = 0.03     # below this the market is too quiet
    bar_range_max_pct: float = 0.12     # above this the market is too wild

    # option selection
    min_premium: float = 50.0
    max_otm_steps: int = 2

    # exits (percent of option premium)
    tp_pct: float = 2.0
    sl_pct: float = 2.75                # between your 2.5% and 3%
    slippage_pct: float = 0.25          # applied on every fill

    # setup
    trend_bars: int = 12                # 12 x 5 min = 1 hour of candles used to find the leg
    consol_bars: int = 6                # 6 x 5 min = 30 min light consolidation
    leg_min_pct: float = 0.30           # the up/down leg must be at least this big
    max_retrace: float = 0.65           # pullback may retrace at most 65% of the leg (trend intact)
    min_pullback_pct: float = 0.05      # and must be a real dip / bounce, not a straight line
    consol_min_range_pct: float = 0.05  # consolidation range must be tight, but not dead
    consol_max_range_pct: float = 0.30
    zone_low: float = 0.05              # buy between 5% and 30% of the range (low, not lowest)
    zone_high: float = 0.30

    # trend filter and price level
    trend_ma_bars: int = 36             # slow average (bars); the last 12 closes must sit on the trend side of it
    use_level: bool = True              # CE only just above the average low of the last N days + the consolidation,
    level_days: int = 5                 # PE only just below the average high
    level_band_pct: float = 1.0         # "just above" = within this % of the level

    # execution: the setup is found on 5-minute candles, the entry waits for a 1-minute candle
    confirm_1m: bool = True
    max_hold_min: int = 45              # time stop: leave if the target is not reached by then (0 = off)

    # charges (VERIFY current rates; these are typical discount-broker option rates)
    brokerage_per_order: float = 20.0
    stt_sell_pct: float = 0.15
    txn_pct: float = 0.03503
    sebi_pct: float = 0.0001
    stamp_buy_pct: float = 0.003
    gst_pct: float = 18.0


# Second strategy (STRATEGY=b): same entry rules and dashboard settings, these values changed (from the 30-day
# backtest). It runs on its own with its own trades and daily limits, saved in the *_b tables.
STRATEGY_B = {"tp_pct": 3.0, "sl_pct": 3.0, "test_exits": "", "variants": ""}


def parse_exits(text: str) -> list[tuple[float, float]]:
    """"5/3,7/5" -> [(5.0, 3.0), (7.0, 5.0)] as (target %, stop %). Bad entries are ignored."""
    out = []
    for part in str(text).split(","):
        try:
            tp, sl = (float(x) for x in part.split("/"))
        except ValueError:
            continue
        if tp > 0 and sl > 0:
            out.append((tp, sl))
    return out


def parse_variants(text: str) -> list[tuple]:
    """'C:15-30:7/5' -> ('C', 15.0, 30.0, 7.0, 5.0); bad entries are ignored."""
    out = []
    for part in str(text).split(","):
        try:
            name, rng, ex = part.strip().split(":")
            lo, hi = map(float, rng.split("-"))
            tp, sl = map(float, ex.split("/"))
        except ValueError:
            continue
        if sl > 0:
            out.append((name, lo, hi, tp, sl))
    return out


def tick(p: float) -> float:
    return round(round(p / 0.05) * 0.05, 2)


def charges(cfg: Config, buy_val: float, sell_val: float) -> float:
    brokerage = 2 * cfg.brokerage_per_order
    stt = cfg.stt_sell_pct / 100 * sell_val
    txn = cfg.txn_pct / 100 * (buy_val + sell_val)
    sebi = cfg.sebi_pct / 100 * (buy_val + sell_val)
    stamp = cfg.stamp_buy_pct / 100 * buy_val
    gst = cfg.gst_pct / 100 * (brokerage + txn + sebi)
    return brokerage + stt + txn + sebi + stamp + gst


def with_trend(cfg: Config, bars: pd.DataFrame, side: str) -> bool:
    """Bigger trend: the last hour's average close must be on the trend side of the slower average."""
    cl = bars["close"]
    fast, slow = float(cl.tail(12).mean()), float(cl.tail(cfg.trend_ma_bars).mean())
    return fast >= slow if side == "CE" else fast <= slow


def detect_setup(cfg: Config, bars: pd.DataFrame):
    """`bars` = today's completed 5-minute bars, last row = the bar that just closed.

    Returns ((side, leg_pct), None) for a valid setup, else (None, reason).
      CE: up-leg -> pullback -> light consolidation with the trend still intact,
          price in the LOW part of the consolidation range.
      PE: down-leg -> bounce -> light consolidation, price in the HIGH part of the range.
    Volatility gate: the average 5-minute bar range must be neither too low nor too high.
    The same function is used by the live script, so both behave identically.
    """
    need = cfg.trend_bars + cfg.consol_bars
    if len(bars) < need:
        return None, "not_enough_bars"
    win = bars.tail(need)
    avg_rng = float(((win["high"] - win["low"]) / win["close"] * 100).mean())
    if avg_rng < cfg.bar_range_min_pct:
        return None, "too_quiet"
    if avg_rng > cfg.bar_range_max_pct:
        return None, "too_volatile"

    cons = bars.iloc[-cfg.consol_bars:]
    lead = bars.iloc[-need:-cfg.consol_bars]
    c_hi, c_lo = float(cons["high"].max()), float(cons["low"].min())
    if c_lo <= 0 or c_hi <= c_lo:
        return None, "consolidation_range"
    if not (cfg.consol_min_range_pct <= (c_hi - c_lo) / c_lo * 100 <= cfg.consol_max_range_pct):
        return None, "consolidation_range"

    lo_i, hi_i = int(lead["low"].values.argmin()), int(lead["high"].values.argmax())
    L, H = float(lead["low"].iloc[lo_i]), float(lead["high"].iloc[hi_i])
    leg_pct = (H - L) / L * 100
    if lo_i == hi_i or leg_pct < cfg.leg_min_pct:
        return None, "no_trend_leg"

    mid = float(cons["close"].mean())
    pos = (float(cons["close"].iloc[-1]) - c_lo) / (c_hi - c_lo)   # 0 = range bottom, 1 = top
    if lo_i < hi_i:                                                # uptrend
        pullback_pct = (H - mid) / H * 100
        retrace = (H - mid) / (H - L)
        if c_lo <= L or retrace > cfg.max_retrace or pullback_pct < cfg.min_pullback_pct:
            return None, "no_pullback_or_trend_broken"
        if not (cfg.zone_low <= pos <= cfg.zone_high):
            return None, "price_not_in_zone"
        if not with_trend(cfg, bars, "CE"):
            return None, "against_trend"
        return ("CE", leg_pct), None
    bounce_pct = (mid - L) / L * 100                               # downtrend
    retrace = (mid - L) / (H - L)
    if c_hi >= H or retrace > cfg.max_retrace or bounce_pct < cfg.min_pullback_pct:
        return None, "no_pullback_or_trend_broken"
    if not (1 - cfg.zone_high <= pos <= 1 - cfg.zone_low):
        return None, "price_not_in_zone"
    if not with_trend(cfg, bars, "PE"):
        return None, "against_trend"
    return ("PE", leg_pct), None


# --------------------------------------------------------------------------- Upstox client
REST_EVERY = 2.0        # seconds between REST price calls while the websocket has no price


class PriceFeed:
    """Upstox market data websocket. Keeps the latest price of every wanted key in memory.

    Upstox pushes each change, so reading a price costs no API request. If nothing arrives for STALE seconds
    the old prices are not trusted any more (get() returns None) and the connection is opened again."""
    STALE, RETRY = 5.0, 15.0

    def __init__(self, token: str, ticks_path: str | None = None):
        self.token, self.keys, self.data = token, set(), {}
        self.ws, self.is_open = None, False
        self.last_msg = self.started = 0.0
        self.error = ""
        self.lock = threading.Lock()
        self.stops: dict = {}      # key -> (sl, tp) of the open position
        self.hit: dict = {}        # key -> (bid, time) of the first tick that crossed one of them
        self.ticks = open(ticks_path, "a", encoding="utf-8") if ticks_path else None

    @property
    def live(self) -> bool:
        return self.is_open and time.time() - self.last_msg < self.STALE

    def get(self, key: str) -> dict | None:
        return self.data.get(key) if self.live else None

    def want(self, keys: list[str]):
        new = [k for k in keys if k not in self.keys]
        self.keys.update(new)
        now = time.time()
        if not self.live and now - self.started > self.RETRY:
            self.connect()
        elif new and self.is_open:
            try:
                self.ws.subscribe(new, "full")
            except Exception as e:
                self.error, self.is_open = str(e)[:150], False

    def connect(self):
        self.close()
        self.started, self.data = time.time(), {}
        conf = upstox_client.Configuration()
        conf.access_token = self.token
        ws = upstox_client.MarketDataStreamerV3(upstox_client.ApiClient(conf), [], "full")
        ws.auto_reconnect(False)                            # want() reconnects, so there is one place for it
        self.ws = ws

        def opened():
            if ws is not self.ws:
                return
            ws.subscribe(list(self.keys), "full")
            self.last_msg, self.is_open = time.time(), True
            missed = self.keys - ws.subscriptions["full"]   # asked for while the socket was opening
            if missed:
                ws.subscribe(list(missed), "full")

        def lost(*a):
            if ws is self.ws:
                self.is_open, self.error = False, str(a)[:150]

        ws.on("open", opened)
        ws.on("message", lambda m: self.on_message(m) if ws is self.ws else None)
        ws.on("error", lost)
        ws.on("close", lost)
        ws.connect()

    def on_message(self, msg: dict):
        self.last_msg = time.time()
        for key, f in (msg.get("feeds") or {}).items():
            full = f.get("fullFeed") or {}
            ff = full.get("marketFF") or full.get("indexFF") or {}
            ltp = (ff.get("ltpc") or {}).get("ltp")
            if not ltp:
                continue
            book = (ff.get("marketLevel") or {}).get("bidAskQuote") or [{}]
            bid, ask = float(book[0].get("bidP") or 0), float(book[0].get("askP") or 0)
            stop = self.stops.get(key)
            if stop and key not in self.hit and bid > 0 and (bid <= stop[0] or bid >= stop[1]):
                self.hit[key] = (bid, now_ist())            # checked on every tick, not only when the loop polls
            old = self.data.get(key)
            self.data[key] = {"last_price": float(ltp), "volume": float(ff.get("vtt") or 0),
                              "depth": {"buy": [{"price": bid}], "sell": [{"price": ask}]}}
            if self.ticks and (old is None or old["last_price"] != ltp or old["depth"] != self.data[key]["depth"]):
                with self.lock:
                    if self.ticks:
                        self.ticks.write(f"{now_ist():%H:%M:%S.%f},{key},{ltp},{bid},{ask},{self.data[key]['volume']:.0f}\n")

    def close(self, final: bool = False):
        ws, self.ws, self.is_open = self.ws, None, False
        if ws is not None:
            try:
                ws.disconnect()
            except Exception:
                pass
        if final and self.ticks:
            with self.lock:
                self.ticks.close()
                self.ticks = None


class UpstoxClient:
    def __init__(self, token: str):
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json", "Authorization": f"Bearer {token}"})
        self.feed: PriceFeed | None = None      # live prices, see start_feed()
        self.used: dict[str, float] = {}        # key -> last time it was asked for
        self.rest: dict[str, tuple] = {}        # key -> (time, quote) from the REST fallback

    def start_feed(self, ticks_path: str | None = None):
        self.feed = PriceFeed(self.s.headers["Authorization"].split(" ", 1)[1], ticks_path)

    def _get(self, path: str, params: dict | None = None, tries: int = 3) -> dict:
        last: Exception | None = None
        for i in range(tries):
            try:
                r = self.s.get(BASE + path, params=params, timeout=10)
            except requests.RequestException as e:
                last = e
                time.sleep(1 + i)
                continue
            if r.status_code == 401:
                sys.exit("Upstox returned 401: access token missing or expired "
                         "(tokens expire at 03:30 AM daily). Generate a new one.")
            if r.status_code == 429:
                time.sleep(1 + i)
                continue
            if r.ok:
                return r.json()
            last = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            time.sleep(0.5)
        raise last if last else RuntimeError("request failed")

    def quotes(self, keys: list[str]) -> dict:
        """Prices from the websocket feed. Keys it does not have yet come from REST, at most one call per
        REST_EVERY seconds for all of them together, so the API rate limit is never reached."""
        if self.feed is None:
            return self.rest_quotes(keys)
        now = time.time()
        self.used.update({k: now for k in keys})
        self.feed.want(keys)
        out = {k: q for k in keys if (q := self.feed.get(k))}
        missing = [k for k in keys if k not in out]
        if any(now - self.rest.get(k, (0, None))[0] > REST_EVERY for k in missing):
            ask = [k for k, t in self.used.items() if now - t < 10 and not self.feed.get(k)]
            got = self.rest_quotes(ask)
            self.rest.update({k: (now, got.get(k)) for k in ask})
        out.update({k: self.rest[k][1] for k in missing if self.rest[k][1]})
        return out

    def rest_quotes(self, keys: list[str]) -> dict:
        """Full market quotes, re-keyed by instrument key (e.g. 'NSE_FO|12345')."""
        data = self._get("/v3/market-quote/quotes", {"instrument_key": ",".join(keys)}).get("data", {})
        return {v.get("instrument_token", k): v for k, v in data.items()}

    @staticmethod
    def _candles_to_df(candles: list) -> pd.DataFrame:
        if not candles:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        df = pd.DataFrame(candles).iloc[:, :6]
        df.columns = ["ts", "open", "high", "low", "close", "volume"]
        df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        return df.set_index("ts").sort_index()

    def history(self, key: str, interval: int, to_date: date, from_date: date) -> pd.DataFrame:
        path = f"/v3/historical-candle/{quote(key, safe='')}/minutes/{interval}/{to_date:%Y-%m-%d}/{from_date:%Y-%m-%d}"
        return self._candles_to_df(self._get(path).get("data", {}).get("candles", []))

    def intraday(self, key: str, interval: int = 5) -> pd.DataFrame:
        path = f"/v3/historical-candle/intraday/{quote(key, safe='')}/minutes/{interval}"
        return self._candles_to_df(self._get(path).get("data", {}).get("candles", []))

    def daily(self, key: str, to_date: date, from_date: date) -> pd.DataFrame:
        path = f"/v3/historical-candle/{quote(key, safe='')}/days/1/{to_date:%Y-%m-%d}/{from_date:%Y-%m-%d}"
        df = self._candles_to_df(self._get(path).get("data", {}).get("candles", []))
        df.index = df.index.normalize()
        return df


# --------------------------------------------------------------------------- instruments
def _expiry_date(x) -> date:
    if isinstance(x, (int, float)):
        return datetime.fromtimestamp(x / 1000, IST).date()
    return pd.to_datetime(x).date()


def _load_instrument_file(exch: str, cache_dir: str) -> list:
    path = os.path.join(cache_dir, f"instruments_{exch}_{datetime.now(IST):%Y%m%d}.json.gz")
    if not os.path.exists(path):
        r = requests.get(INSTR_URLS[exch], timeout=120)
        r.raise_for_status()
        with open(path, "wb") as f:
            f.write(r.content)
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def load_instruments(symbols: list[str], cache_dir: str = ".") -> dict:
    want_fo = {(LIVE_INDEX[s]["fo"], s): s for s in symbols}
    want_idx = {(LIVE_INDEX[s]["idx_seg"], LIVE_INDEX[s]["idx_name"]): s for s in symbols}
    ins = {"spot": {}, "vix": VIX_FALLBACK, "opts": {s: {"CE": [], "PE": []} for s in symbols}}
    for exch in sorted({LIVE_INDEX[s]["exch"] for s in symbols} | {"NSE"}):   # NSE: India VIX
        for r in _load_instrument_file(exch, cache_dir):
            seg, typ = r.get("segment"), r.get("instrument_type")
            if seg in ("NSE_INDEX", "BSE_INDEX"):
                name = str(r.get("name") or r.get("trading_symbol") or "").strip().lower()
                if seg == "NSE_INDEX" and name == "india vix":
                    ins["vix"] = r["instrument_key"]
                if (seg, name) in want_idx:
                    ins["spot"][want_idx[(seg, name)]] = r["instrument_key"]
            elif typ in ("CE", "PE") and (seg, r.get("underlying_symbol")) in want_fo:
                ins["opts"][r["underlying_symbol"]][typ].append({
                    "key": r["instrument_key"], "strike": float(r["strike_price"]),
                    "expiry": _expiry_date(r["expiry"]), "lot": int(r["lot_size"]),
                })
    for s in symbols:
        ins["spot"].setdefault(s, LIVE_INDEX[s]["fallback"])
    return ins


# --------------------------------------------------------------------------- Supabase (optional)
class NullStore:
    """Used when SUPABASE_URL / SUPABASE_SERVICE_KEY are not set (local runs)."""
    enabled = False

    def get_settings(self): return {}
    def start_run(self, day, params, run_url): return None
    def update_run(self, run_id, body): pass
    def insert(self, table, rows, on_conflict=None): pass
    def upsert(self, table, row, on_conflict): pass
    def trades_for(self, day): return []


class Store:
    """Tiny Supabase (PostgREST) client. It never raises: a database problem must not stop the bot."""
    enabled = True

    def __init__(self, url: str, key: str, suffix: str = ""):
        self.suffix = suffix                          # table suffix of a second strategy ("_b")
        self.base = url.rstrip("/") + "/rest/v1"
        self.h = {"apikey": key, "Content-Type": "application/json"}
        if key.count(".") == 2:                       # legacy JWT-style key; new sb_secret_ keys use apikey only
            self.h["Authorization"] = f"Bearer {key}"

    def _req(self, method, table, params=None, body=None, prefer=None):
        headers = dict(self.h)
        if table != "settings":                       # settings are shared by all strategies
            table += self.suffix
        if prefer:
            headers["Prefer"] = prefer
        try:
            r = requests.request(method, f"{self.base}/{table}", headers=headers, params=params,
                                 json=body, timeout=10)
            if not r.ok:
                print(f"[supabase] {method} {table} -> HTTP {r.status_code}: {r.text[:200]}", flush=True)
                return None
            return r.json() if r.text else []
        except Exception as e:                                   # network, JSON, anything
            print(f"[supabase] {method} {table} failed: {e}", flush=True)
            return None

    def get_settings(self) -> dict:
        rows = self._req("GET", "settings", {"id": "eq.1", "select": "data"})
        return (rows[0].get("data") if rows else None) or {}

    def start_run(self, day, params, run_url):
        rows = self._req("POST", "runs", body={"trade_date": day.isoformat(), "status": "running",
                                               "params": params, "github_run_url": run_url},
                         prefer="return=representation")
        return rows[0]["id"] if rows else None

    def update_run(self, run_id, body):
        if run_id is not None:
            self._req("PATCH", "runs", {"id": f"eq.{run_id}"}, body, "return=minimal")

    def insert(self, table, rows, on_conflict=None):
        if not rows:
            return
        prefer = "return=minimal" + (",resolution=ignore-duplicates" if on_conflict else "")
        return self._req("POST", table, {"on_conflict": on_conflict} if on_conflict else None, rows, prefer) is not None

    def upsert(self, table, row, on_conflict):
        self._req("POST", table, {"on_conflict": on_conflict}, row, "resolution=merge-duplicates,return=minimal")

    def trades_for(self, day) -> list:
        rows = self._req("GET", "trades", {"trade_date": f"eq.{day.isoformat()}", "select": "*",
                                           "order": "entry_ts.asc"})
        return rows or []


def _coerce(cur, v):
    if isinstance(cur, bool):
        return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
    return type(cur)(v)


def apply_settings(cfg: Config, opts: LiveOpts, s: dict):
    """Overlay the numbers saved from the dashboard (settings table) on the defaults."""
    applied = {}
    cfg_names = {f.name for f in fields(Config)}
    opt_names = {f.name for f in fields(LiveOpts)}
    for k, v in (s or {}).items():
        if k in ("enabled", "symbols") or v is None or v == "":
            continue
        try:
            if k in ("entry_start", "entry_end", "squareoff"):
                hh, mm = str(v).split(":")
                cfg = replace(cfg, **{k: dtime(int(hh), int(mm))})
            elif k in cfg_names:
                cfg = replace(cfg, **{k: _coerce(getattr(cfg, k), v)})
            elif k in opt_names:
                opts = replace(opts, **{k: _coerce(getattr(opts, k), v)})
            else:
                continue
            applied[k] = v
        except Exception as e:
            print(f"[settings] ignoring {k}={v!r}: {e}", flush=True)
    return cfg, opts, applied


# --------------------------------------------------------------------------- engine
def best_price(q: dict, side: str) -> float:
    lv = (q.get("depth") or {}).get(side) or []
    return float(lv[0]["price"]) if lv and lv[0].get("price") else 0.0


class LiveEngine:
    def __init__(self, cfg: Config, opts: LiveOpts, client, ins: dict, symbols: list[str],
                 out_dir: str = ".", store=None, run_id=None):
        self.cfg, self.o, self.c, self.ins, self.symbols = cfg, opts, client, ins, symbols
        self.store = store or NullStore()
        self.run_id = run_id
        self.equity = cfg.capital
        self.pos: dict | None = None
        self.tests: list[dict] = []     # open target/stop comparisons, see test_exits
        self.vopen: dict = {}          # (variant, symbol) -> open shadow trade
        self.vdone: dict = {}          # (variant, symbol) -> net results
        self.vwait: dict = {}          # (variant, symbol) -> no entry before this time
        self.test_done: dict[tuple, list] = {}   # (target, stop) -> net results today
        self.trades: list[dict] = []
        self.realized = 0.0             # OFFICIAL P&L: frozen once the daily limit is hit
        self.shadow_realized = 0.0      # P&L of trades taken after the limit (record only)
        self.halted = False
        self.limit_hit = False
        self.finished = False
        self.status = "NORMAL"
        self.cooldown: dict[str, datetime] = {}
        self.ntr = 0                    # official trades
        self.nshadow = 0                # after-limit trades
        self.skips: dict[str, int] = {}
        self.events: list[dict] = []
        self.sigbuf: list[dict] = []    # scan / setup / confirm points for the dashboard chart
        self.candbuf: list[dict] = []   # 5-minute index candles for the dashboard chart
        self.pushed: dict[str, object] = {}
        self.hist: dict[str, pd.DataFrame] = {}
        self.trend: dict[str, dict] = {}   # symbol -> current trend: state, support, resistance, open, inval, cut
        self.flip: dict[str, str] = {}     # symbol -> a different reading that still needs a second confirmation
        self.trend_jobs: dict[str, dict] = {}   # symbol -> AI question running in the background
        self.last_side: dict[str, str] = {}
        self.swing: dict[str, tuple] = {}  # symbol -> (best price, worst price since), signed by side
        self.quiet_ok: dict[str, bool] = {}
        self.trend_try = 0.0
        self.last_think = 0.0
        self.last_hold_log = 0.0
        self.b30: dict[str, list] = {}     # symbol -> 1-minute bars built from LTP ticks: [bucket, o, h, l, c]
        self.entry_box: dict | None = None
        self.idx1: dict[str, tuple] = {}   # symbol -> (minute, finished 1-minute index candles)
        self.used_zone: dict[str, float] = {}   # symbol -> level already traded, until price leaves it
        self.watch: dict[str, dict] = {}   # symbol -> option contract whose premium is being watched
        self.last_flush = 0.0
        self.last_status = 0.0
        self.last_vix = None
        self.last_scan = ""
        d = datetime.now(IST).strftime("%Y-%m-%d")
        self.log_path = os.path.join(out_dir, f"live_log_{d}.txt")
        self.trades_path = os.path.join(out_dir, f"live_trades_{d}.csv")

    # ---- helpers
    def log(self, msg: str, now: datetime | None = None, kind: str = "info", meta: dict | None = None):
        now = now or datetime.now(IST)
        line = f"[{now:%H:%M:%S}] {msg}"
        print(line, flush=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        ev = {"run_id": self.run_id, "ts": now.isoformat(), "kind": kind, "message": msg}
        if meta:
            ev["meta"] = meta
        self.events.append(ev)

    def skip(self, why: str):
        self.skips[why] = self.skips.get(why, 0) + 1

    def flush(self, force: bool = False):
        """Send buffered log lines to Supabase (batched, so the bot stays fast)."""
        if not self.store.enabled:
            self.events.clear(); self.sigbuf.clear(); self.candbuf.clear()
            return
        if (self.events or self.sigbuf or self.candbuf) and (force or time.time() - self.last_flush > 20):
            ev, sg, cd = self.events, self.sigbuf, self.candbuf
            self.events, self.sigbuf, self.candbuf = [], [], []
            for table, rows in (("events", ev), ("signals", sg)):
                if self.store.insert(table, rows) is False and any("meta" in r for r in rows):
                    self.store.insert(table, [{k: v for k, v in r.items() if k != "meta"} for r in rows])
            self.store.insert("candles", cd, on_conflict="trade_date,symbol,ts")
            self.last_flush = time.time()

    def signal(self, now: datetime, sym: str, kind: str, price=None, side=None, note: str = "", meta: dict | None = None):
        row = {"trade_date": self.day.isoformat(), "ts": now.isoformat(), "symbol": sym, "kind": kind,
               "side": side, "price": None if price is None else round(float(price), 2), "note": note}
        if meta:
            row["meta"] = meta
        self.sigbuf.append(row)

    def push_candles(self, sym: str, df: pd.DataFrame):
        if not self.store.enabled or df.empty:
            return
        last = self.pushed.get(sym)
        for ts, r in (df if last is None else df[df.index > last]).iterrows():
            self.candbuf.append({"trade_date": self.day.isoformat(), "symbol": sym,
                                 "ts": ts.tz_localize(IST).isoformat(), "open": float(r["open"]),
                                 "high": float(r["high"]), "low": float(r["low"]), "close": float(r["close"])})
        self.pushed[sym] = df.index[-1]

    def push_status(self, now: datetime, force: bool = False):
        """One-row 'live status' the dashboard polls."""
        if not self.store.enabled or not hasattr(self, "day"):
            return
        if not force and time.time() - self.last_status < 30:
            return
        self.last_status = time.time()
        if self.finished:
            state = "done"
        elif self.pos is not None:
            state = "in_trade"
        elif self.halted:
            state = "stopped_for_day"
        elif self.limit_hit:
            state = "after_limit"
        else:
            state = "scanning"
        pos = None
        if self.pos:
            p = self.pos
            pos = {"symbol": p["sym"], "side": p["side"], "strike": p["strike"], "expiry": p["expiry"].isoformat(),
                   "lots": p["lots"], "qty": p["qty"], "entry": p["entry_fill"], "tp": round(p["tp"], 2),
                   "sl": round(p["sl"], 2), "entry_ts": p["entry_time"].isoformat(), "phase": p["phase"],
                   "last_bid": p.get("last_bid"), "unrealized": p.get("unrealized")}
        self.store.upsert("live_status", {
            "id": 1, "updated_at": now.isoformat(), "run_id": self.run_id, "trade_date": self.day.isoformat(),
            "state": state, "limit_status": self.status, "equity": round(self.equity, 2),
            "official_pnl": round(self.realized, 2), "after_limit_pnl": round(self.shadow_realized, 2),
            "official_trades": self.ntr, "after_limit_trades": self.nshadow, "vix": self.last_vix,
            "last_scan": self.last_scan, "position": pos}, "id")

    def finish_run(self, status: str):
        self.store.update_run(self.run_id, {"status": status, "finished_at": datetime.now(IST).isoformat()})

    # ---- start of day
    def init_day(self, now: datetime):
        self.day = now.date()
        self.day_start = self.equity
        self.target_amt = self.day_start * self.cfg.daily_target_pct / 100
        self.loss_amt = self.day_start * self.cfg.daily_max_loss_pct / 100
        self.log(f"Day init: capital {self.day_start:,.0f} | target +{self.target_amt:,.0f} | "
                 f"max loss -{self.loss_amt:,.0f} | trading {', '.join(self.symbols)}")

    def restore(self, now: datetime):
        """If the job was restarted mid-day, rebuild today's totals from the saved trades."""
        rows = self.store.trades_for(self.day)
        if not rows:
            return
        for r in rows:
            net, phase = float(r["net_pnl"]), r.get("phase") or "official"
            self.trades.append({"net_pnl": net, "charges": float(r.get("charges") or 0),
                                "exit_reason": r.get("exit_reason"), "phase": phase})
            try:                                            # the cooldown after the last exit must survive a restart
                ex = datetime.fromisoformat(str(r["exit_ts"])).astimezone(IST)
                cd = ex + BAR * self.cfg.cooldown_bars
                self.cooldown[r["symbol"]] = max(self.cooldown.get(r["symbol"], cd), cd)
            except Exception:
                pass
            if phase == "official":
                self.realized += net
                self.ntr += 1
            else:
                self.shadow_realized += net
                self.nshadow += 1
        self.equity = self.day_start + self.realized
        self._check_limit(now)
        self.log(f"Restored {len(rows)} earlier trade(s) for today: official {self.realized:+,.0f}, "
                 f"after-limit {self.shadow_realized:+,.0f}. An open position from the earlier run, "
                 f"if there was one, is not restored.", now)

    def _check_limit(self, now: datetime):
        if self.realized >= self.target_amt:
            self._hit_limit(now, "TARGET_HIT")
        elif self.realized <= -self.loss_amt:
            self._hit_limit(now, "MAX_LOSS_HIT")

    def _hit_limit(self, now: datetime, status: str, why: str = ""):
        if self.limit_hit:
            return
        self.status, self.limit_hit = status, True
        why = f" ({why})" if why else ""
        if self.cfg.continue_after_limit:
            self.log(f"Daily limit reached: {status}{why}. Official P&L is frozen at {self.realized:+,.0f}. "
                     f"Paper trades continue for the record and are marked 'after_limit'.", now, kind="limit")
        else:
            self.halted = True
            self.log(f"Daily limit reached: {status}{why} - no more trades today", now, kind="limit")

    # ---- position handling
    def close_pos(self, now: datetime, exit_fill: float, reason: str):
        p = self.pos
        if feed := getattr(self.c, "feed", None):
            feed.stops.pop(p["key"], None)
            feed.hit.pop(p["key"], None)
        exit_fill = tick(exit_fill)
        gross = (exit_fill - p["entry_fill"]) * p["qty"]
        ch = charges(self.cfg, p["entry_fill"] * p["qty"], exit_fill * p["qty"])
        net = gross - ch
        phase = p["phase"]
        if phase == "official":
            self.realized += net
            self.equity += net
        else:
            self.shadow_realized += net
        row = {"date": self.day, "phase": phase, "symbol": p["sym"], "side": p["side"], "strike": p["strike"],
               "expiry": p["expiry"], "entry_time": p["entry_time"].strftime("%H:%M:%S"),
               "exit_time": now.strftime("%H:%M:%S"), "entry_premium": p["entry_fill"],
               "exit_premium": exit_fill, "lots": p["lots"], "qty": p["qty"],
               "gross_pnl": round(gross, 2), "charges": round(ch, 2), "net_pnl": round(net, 2),
               "exit_reason": reason, "vix": p["vix"], "leg_pct": p["leg_pct"],
               "hold_sec": int((now - p["entry_time"]).total_seconds())}
        self.trades.append(row)
        new = not os.path.exists(self.trades_path)
        with open(self.trades_path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)
        self.store.insert("trades", [{
            "run_id": self.run_id, "trade_date": self.day.isoformat(), "phase": phase, "symbol": p["sym"],
            "side": p["side"], "strike": p["strike"], "expiry": p["expiry"].isoformat(),
            "entry_ts": p["entry_time"].isoformat(), "exit_ts": now.isoformat(),
            "entry_premium": p["entry_fill"], "exit_premium": exit_fill, "lots": p["lots"], "qty": p["qty"],
            "gross_pnl": round(gross, 2), "charges": round(ch, 2), "net_pnl": round(net, 2),
            "exit_reason": reason, "vix": p["vix"], "leg_pct": p["leg_pct"]}],
            on_conflict="trade_date,symbol,entry_ts")
        tag = "[after-limit] " if phase == "after_limit" else ""
        self.log(f"{tag}EXIT {p['sym']} {p['side']} {p['strike']:g} @ {exit_fill} ({reason}) net {net:+,.0f} | "
                 f"official day {self.realized:+,.0f} ({self.realized / self.day_start * 100:+.2f}%) | "
                 f"held {int((now - p['entry_time']).total_seconds())}s",
                 now, kind="trade", meta={"price": exit_fill, "sym": p["sym"], "side": p["side"], "reason": reason})
        self.signal(now, p["sym"], "exit", exit_fill, p["side"], reason)
        if p.get("zone_strong") and reason != "SL":
            self.cooldown.pop(p["sym"], None)               # strong zone held: re-entry is allowed straight away
            self.log(f"{p['sym']}: the zone was strong and not broken, no cooldown", now, kind="scan")
        else:
            self.cooldown[p["sym"]] = now + BAR * self.cfg.cooldown_bars
        self.pos = None
        if phase == "official":
            self._check_limit(now)
        self.push_status(now, force=True)

    def on_poll(self, now: datetime):
        """Check the open position against live bid/ask. Called every few seconds."""
        p = self.pos
        if p is None:
            return
        feed = getattr(self.c, "feed", None)
        if feed and (hit := feed.hit.get(p["key"])):
            bid, at = hit
            self.close_pos(at, bid, "SL" if bid <= p["sl"] else "TP")
            return
        q = self.c.quotes([p["key"]]).get(p["key"])
        if not q:
            return
        bid, ltp = best_price(q, "buy"), float(q.get("last_price") or 0)
        if bid > 0:
            p["last_bid"] = bid
            p["unrealized"] = round((bid - p["entry_fill"]) * p["qty"]
                                    - charges(self.cfg, p["entry_fill"] * p["qty"], bid * p["qty"]), 2)
        if bid > 0 and time.time() - self.last_hold_log >= self.cfg.think_every_sec:
            self.last_hold_log = time.time()
            self.log(f"Holding {p['sym']} {p['side']} {p['strike']:g}: bid {bid:.2f} "
                     f"({(bid / p['entry_fill'] - 1) * 100:+.2f}% of premium) | TP {p['tp']:.2f} SL {p['sl']:.2f} "
                     f"| unrealized {p['unrealized']:+,.0f}", now, kind="think",
                     meta={"price": bid, "sym": p["sym"], "side": p["side"]})
        if now.time() >= self.cfg.squareoff:
            self.close_pos(now, bid or ltp or p["entry_fill"], "EOD")
            return
        if bid <= 0:
            return                                          # no bid: cannot sell, wait
        if bid <= p["sl"]:
            self.close_pos(now, bid, "SL")
        elif bid >= p["tp"]:
            self.close_pos(now, bid, "TP")
        elif self.cfg.max_hold_min and (now - p["entry_time"]).total_seconds() >= self.cfg.max_hold_min * 60:
            self.close_pos(now, bid, "TIME")
        elif p["phase"] == "official":                      # the day limits only apply to official trades
            if self.realized + p["unrealized"] >= self.target_amt:
                self.close_pos(now, bid, "DAY_TARGET")
            elif self.realized + p["unrealized"] <= -self.loss_amt:
                self.close_pos(now, bid, "DAY_STOP")

    # ---- target/stop comparison: same entry, different exits, never touches the real paper P&L
    def poll_tests(self, now: datetime, reason: str = ""):
        """Checks all open comparisons against the live bid. `reason` closes them all at the last bid."""
        if not self.tests:
            return
        try:
            qs = self.c.quotes(sorted({t["key"] for t in self.tests}))
        except (requests.RequestException, RuntimeError):
            qs = {}
        still = []
        for t in self.tests:
            bid = best_price(qs.get(t["key"]) or {}, "buy")
            if bid > 0:
                t["bid"] = bid
            why = reason or ("EOD" if now.time() >= self.cfg.squareoff else "")
            if not why and bid > 0:
                if bid <= t["entry"] * (1 - t["sl"] / 100):
                    why = "SL"
                elif bid >= t["entry"] * (1 + t["tp"] / 100):
                    why = "TP"
                elif self.cfg.max_hold_min and (now - t["ts"]).total_seconds() >= self.cfg.max_hold_min * 60:
                    why = "TIME"
            if not why:
                still.append(t)
                continue
            net = (t["bid"] - t["entry"]) * t["qty"] - charges(self.cfg, t["entry"] * t["qty"], t["bid"] * t["qty"])
            self.test_done.setdefault((t["tp"], t["sl"]), []).append(net)
            self.log(f"Test target {t['tp']:g}% / stop {t['sl']:g}%: entry {t['ts']:%H:%M:%S} @ {t['entry']} "
                     f"-> {t['bid']} ({why}) net {net:+,.0f}", now, kind="info",
                     meta={"type": "exit_test", "tp": t["tp"], "sl": t["sl"], "net": round(net, 2), "reason": why,
                           "entry_ts": t["ts"].isoformat(), "mode": self.cfg.entry_mode})
        self.tests = still

    # ---- shadow variants: own entries and exits, side by side on the same live data
    def poll_variants(self, now: datetime, reason: str = ""):
        """`reason` closes every open variant trade at the last bid."""
        cfg = self.cfg
        for k, t in list(self.vopen.items()):
            q = self.c.quotes([t["key"]]).get(t["key"]) or {}
            bid = best_price(q, "buy")
            if bid > 0:
                t["bid"] = bid
            why = reason or ("EOD" if now.time() >= cfg.squareoff else "")
            if not why and bid > 0:
                if bid <= t["entry"] * (1 - t["sl"] / 100):
                    why = "SL"
                elif bid >= t["entry"] * (1 + t["tp"] / 100):
                    why = "TP"
                elif cfg.max_hold_min and (now - t["ts"]).total_seconds() >= cfg.max_hold_min * 60:
                    why = "TIME"
            if why:
                self.close_variant(now, k, why)
        if reason or not (cfg.entry_start <= now.time() <= cfg.entry_end):
            return
        variants = parse_variants(cfg.variants)
        for sym in self.symbols:
            tr = self.trend.get(sym)
            if not variants or not tr:
                continue
            key = self.ins["spot"][sym]
            px = float((self.c.quotes([key]).get(key) or {}).get("last_price") or 0)
            side = self.side_now(tr, px)[0] if px > 0 else None
            inv = tr.get("inval")
            if side is None or (inv and ((side == "PE" and px > inv) or (side == "CE" and px < inv))):
                continue
            c = self.watched(sym, side, px)
            if c is None:
                continue
            q = self.c.quotes([c["key"]]).get(c["key"]) or {}
            opx, ask = float(q.get("last_price") or 0), best_price(q, "sell")
            if opx <= 0:
                continue
            old = self.b30.get(c["key"])
            if old is None or (old and int(now.timestamp() // 60) - old[-1][0] > 1):
                self.seed_premium(c["key"], now)
            self.add_tick(c["key"], now, opx)
            bid = best_price(q, "buy")
            if ask < cfg.min_premium or bid <= 0 or (ask - bid) / ask * 100 > self.o.max_spread_pct:
                continue
            vix = float((self.c.quotes([self.ins["vix"]]).get(self.ins["vix"]) or {}).get("last_price") or 0)
            if not (cfg.vix_min <= vix <= cfg.vix_max):
                continue
            for name, lo, hi, tp, sl in variants:
                if (name, sym) in self.vopen or self.vwait.get((name, sym), now) > now:
                    continue
                if not self.box_low_signal(c["key"], opx, lo, hi)[0]:
                    continue
                entry = tick(ask)
                lots = int(min(cfg.capital * cfg.variant_risk_pct / 100 // (entry * sl / 100 * c["lot"]),
                               cfg.capital * cfg.alloc_pct / 100 // (entry * c["lot"])))
                if lots < 1:
                    continue
                self.vopen[(name, sym)] = {"key": c["key"], "entry": entry, "bid": bid, "qty": lots * c["lot"],
                                           "ts": now, "tp": tp, "sl": sl, "side": side, "strike": c["strike"],
                                           "expiry_day": c["expiry"] == self.day}
                self.log(f"Variant {name} [{lo:g}-{hi:g}%] ENTRY {sym} {c['strike']:g} {side} @ {entry}", now)

    def close_variant(self, now: datetime, k: tuple, why: str):
        t, (name, sym) = self.vopen.pop(k), k
        net = (t["bid"] - t["entry"]) * t["qty"] - charges(self.cfg, t["entry"] * t["qty"], t["bid"] * t["qty"])
        self.vdone.setdefault(k, []).append(net)
        self.vwait[k] = now + BAR * max(1, self.cfg.cooldown_bars)     # no instant re-entry on the same box
        self.log(f"Variant {name} EXIT {sym} {t['strike']:g} {t['side']} @ {t['bid']} ({why}) net {net:+,.0f}",
                 now, meta={"type": "variant", "variant": name, "sym": sym, "expiry_day": t["expiry_day"],
                            "tp": t["tp"], "sl": t["sl"], "net": round(net, 2), "reason": why,
                            "entry_ts": t["ts"].isoformat()})

    # ---- AI reads the index candles
    AI_SYSTEM = (
        "You are an intraday index-trend analyst for a paper-trading bot. You get the previous daily candles and "
        "today's 5-minute candles so far for an Indian index. Decide the state for the next 30 to 60 minutes; recent "
        "candles matter more than the morning. UP = the bot buys calls, DOWN = it buys puts, SIDEWAYS = price moves "
        "inside a clear range (it buys puts near the top and calls near the bottom), UNCLEAR = wild or conflicting, "
        "no trade. Take support and resistance from base candles: places where price paused in small candles or "
        "turned and then moved away sharply, and that are not broken since. For SIDEWAYS they are the two edges of "
        "the range. Reply with ONE JSON object and nothing else: {\"trend\":\"UP|DOWN|SIDEWAYS|UNCLEAR\","
        "\"confidence\":0-100,\"reason\":\"2-3 plain sentences\",\"support\":number,\"resistance\":number,"
        "\"invalidation\":number}. invalidation = the index level that, if crossed, proves an UP or DOWN call wrong "
        "(above price for DOWN, below price for UP)."
    )
    AI_KEYS = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}

    def ai_key(self):
        """(provider, key): the chosen provider, or any other one whose key is set."""
        want = self.cfg.ai_provider.lower()
        for name in [want] + [n for n in self.AI_KEYS if n != want]:
            key = os.environ.get(self.AI_KEYS.get(name, ""))
            if key:
                return name, key
        return None, None

    def ai_question(self, sym: str, bars: pd.DataFrame, now: datetime) -> str:
        try:
            dd = self.c.daily(self.ins["spot"][sym], self.day - timedelta(days=1), self.day - timedelta(days=12)).tail(5)
            daily = [f"{i:%Y-%m-%d} O{r.open:.2f} H{r.high:.2f} L{r.low:.2f} C{r.close:.2f}" for i, r in dd.iterrows()]
        except Exception:
            daily = []
        rows = [f"{i:%H:%M} O{r.open:.2f} H{r.high:.2f} L{r.low:.2f} C{r.close:.2f}" for i, r in bars.iterrows()]
        return (f"Index: {sym}. Date: {self.day:%A %d %b %Y}. India VIX: {self.last_vix}.\n"
                f"Previous daily candles:\n" + ("\n".join(daily) or "not available") +
                f"\n\nToday's 5-minute candles so far:\n" + "\n".join(rows))

    def ask_ai(self, provider: str, key: str, user: str, out: dict):
        """Runs in a background thread, so an open position is still watched. Fills out["ai"] or out["error"]."""
        cfg = self.cfg
        models = ([cfg.gemini_model, cfg.gemini_model, "gemini-3.5-flash-lite"] if provider == "gemini"
                  else [cfg.groq_model if provider == "groq" else cfg.ai_model] * 2)
        tries = [(provider, mdl, key) for mdl in models]
        backup = os.environ.get("GROQ_API_KEY")
        if backup and provider != "groq":
            tries.append(("groq", cfg.groq_model, backup))
        for n, (provider, model, key) in enumerate(tries):
            try:
                if provider == "gemini":
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                    headers = {"x-goog-api-key": key}
                    body = {"systemInstruction": {"parts": [{"text": self.AI_SYSTEM}]},
                            "contents": [{"role": "user", "parts": [{"text": user}]}],
                            "generationConfig": {"responseMimeType": "application/json"}}
                elif provider == "groq":                    # OpenAI-compatible chat API
                    url, headers = "https://api.groq.com/openai/v1/chat/completions", {"Authorization": f"Bearer {key}"}
                    body = {"model": model, "max_tokens": 2000, "temperature": 0.2, "reasoning_effort": "low",
                            "response_format": {"type": "json_object"},
                            "messages": [{"role": "system", "content": self.AI_SYSTEM}, {"role": "user", "content": user}]}
                else:
                    url, headers = "https://api.anthropic.com/v1/messages", {"x-api-key": key, "anthropic-version": "2023-06-01"}
                    body = {"model": model, "max_tokens": 700, "system": self.AI_SYSTEM,
                            "messages": [{"role": "user", "content": user}]}
                r = requests.post(url, timeout=40, json=body, headers={**headers, "content-type": "application/json"})
                r.raise_for_status()
                j = r.json()
                if provider == "gemini":
                    txt = "".join(x.get("text", "") for x in j["candidates"][0]["content"]["parts"])
                elif provider == "groq":
                    txt = j["choices"][0]["message"]["content"]
                else:
                    txt = "".join(x.get("text", "") for x in j.get("content", []) if x.get("type") == "text")
                ans = json.loads(txt[txt.index("{"): txt.rindex("}") + 1])
                trend = str(ans.get("trend", "")).upper()
                if trend not in ("UP", "DOWN", "SIDEWAYS", "UNCLEAR"):
                    raise ValueError(f"bad trend {trend!r}")
                num = lambda x: float(x) if isinstance(x, (int, float)) else None
                out["ai"] = {"trend": trend, "confidence": int(num(ans.get("confidence")) or 0),
                             "reason": str(ans.get("reason", ""))[:600], "support": num(ans.get("support")),
                             "resistance": num(ans.get("resistance")), "invalidation": num(ans.get("invalidation")),
                             "model": model}
                return
            except Exception as e:
                out["error"] = f"{type(e).__name__}: {str(e)[:120]}"
                if n + 1 < len(tries):
                    time.sleep(3)

    # ---- trend: read at entry_start, then again every trend_recheck_min
    def trend_cut(self, now: datetime) -> datetime:
        """The latest reading time that has passed. Fixed clock times, so a restart reads the same candles."""
        start = datetime.combine(self.day, self.cfg.entry_start)
        step = self.cfg.trend_recheck_min
        last = min(now.replace(tzinfo=None), datetime.combine(self.day, self.cfg.entry_end))
        if step <= 0 or last <= start:
            return start
        return start + timedelta(minutes=int((last - start).total_seconds() // 60 // step * step))

    def decide_trend(self, now: datetime, sym: str, df: pd.DataFrame, cut: datetime):
        """Number rules on the last hour, plus a background question to the AI. finish_trend() applies the answer."""
        cfg = self.cfg
        bars = df[df.index + BAR <= cut]
        if bars.empty or bars.index[-1] + BAR < cut:
            return                                          # last candle not published yet: retry
        win = bars.tail(12)                                 # at 10:15 this is the whole first hour
        first, last = float(win["open"].iloc[0]), float(win["close"].iloc[-1])
        lo, hi, avg = float(win["low"].min()), float(win["high"].max()), float(win["close"].mean())
        move = (last - first) / first * 100
        steady = abs(last - first) >= 0.5 * (hi - lo)       # most of the hour's range went one way
        rule = "SIDEWAYS"
        if steady and move >= cfg.trend_min_move_pct and last > avg:
            rule = "UP"
        elif steady and move <= -cfg.trend_min_move_pct and last < avg:
            rule = "DOWN"
        job = {"cut": cut, "rule": rule, "lo": lo, "hi": hi, "last": last, "open": float(bars["open"].iloc[0]),
               "rule_txt": f"rules say {rule} (last hour {move:+.2f}%, range {lo:.0f}-{hi:.0f})",
               "t0": bars.index[0], "out": {}, "thread": None}
        provider, key = self.ai_key()
        if cfg.trend_mode in ("ai", "both"):
            if key:
                job["thread"] = threading.Thread(target=self.ask_ai, daemon=True,
                                                 args=(provider, key, self.ai_question(sym, bars, now), job["out"]))
                job["thread"].start()
            else:
                job["out"]["error"] = "no AI key is set"
        self.trend_jobs[sym] = job

    def poll_trend(self, now: datetime):
        for sym, job in list(self.trend_jobs.items()):
            if job["thread"] is None or not job["thread"].is_alive():
                del self.trend_jobs[sym]
                self.finish_trend(now, sym, job)

    def finish_trend(self, now: datetime, sym: str, job: dict):
        cfg, ai, last, cut = self.cfg, job["out"].get("ai"), job["last"], job["cut"]
        meta = {"mode": cfg.trend_mode, "rules": job["rule"], "open": job["open"], "last": last,
                "window": [job["t0"].tz_localize(IST).isoformat(), cut.replace(tzinfo=IST).isoformat()]}
        sup, res, inval = job["lo"], job["hi"], None
        if ai is None:
            state, src = job["rule"], "rules" + (" (AI unavailable)" if cfg.trend_mode != "rules" else "")
            if cfg.trend_mode != "rules":
                self.log(f"AI trend failed ({job['out'].get('error')}), using the number rules", now, kind="ai")
        else:
            state = ai["trend"] if ai["confidence"] >= cfg.ai_min_confidence else "UNCLEAR"
            src = "AI"
            if cfg.trend_mode == "both":
                src = "AI + rules agree" if state == job["rule"] else "AI and rules disagree"
                state = state if state == job["rule"] else "UNCLEAR"
            s_, r_ = ai["support"], ai["resistance"]
            if s_ and r_ and s_ < last < r_:                # a nonsense range is replaced by the last hour's
                sup, res = s_, r_
            inval = ai["invalidation"]
            if inval is not None and not ((state == "DOWN" and inval > last) or (state == "UP" and inval < last)):
                inval = None
            meta["ai"] = ai
            self.log(f"AI read the 5-minute chart until {cut:%H:%M}: {ai['trend']} with {ai['confidence']}% confidence. "
                     f"{ai['reason']} Support {ai['support']}, resistance {ai['resistance']}, invalidation "
                     f"{ai['invalidation']}. ({job['rule_txt']})", now, kind="ai", meta={"price": last, **meta})
        cur = self.trend.get(sym)
        if cur and cur["state"] not in (state, "PAUSED") and self.flip.get(sym) != state:
            self.flip[sym], cur["cut"] = state, cut         # first different reading: wait for a second one
            self.log(f"{sym}: trend reading changed from {cur['state']} to {state} ({src}). It is applied if the next "
                     f"reading says the same. {job['rule_txt']}", now, kind="scan")
            return
        self.flip.pop(sym, None)
        new = not cur or cur["state"] != state
        self.trend[sym] = {"state": state, "support": sup, "resistance": res, "open": job["open"], "inval": inval, "cut": cut}
        name = {"UP": "UP -> only CE", "DOWN": "DOWN -> only PE", "UNCLEAR": "UNCLEAR -> no trades until the next reading",
                "SIDEWAYS": f"SIDEWAYS {sup:.0f}-{res:.0f} -> PE near the top, CE near the bottom"}[state]
        self.last_scan = f"{sym} trend at {cut:%H:%M} ({src}): {name}"
        meta.update({"source": src, "invalidation": inval, "state": state, "support": sup, "resistance": res})
        self.log(f"{self.last_scan}. {job['rule_txt']}", now, kind="scan", meta={"price": last, **meta})
        if new:
            self.signal(now, sym, "trend", last, {"UP": "CE", "DOWN": "PE"}.get(state), self.last_scan, meta=meta)

    def side_now(self, tr: dict, px: float):
        """(side, why not): which option may be bought at this index price."""
        if tr["state"] in ("UP", "DOWN"):
            return ("CE" if tr["state"] == "UP" else "PE"), ""
        if tr["state"] != "SIDEWAYS":
            return None, ""
        lo, hi, edge = tr["support"], tr["resistance"], self.cfg.range_edge
        if (hi - lo) / px * 100 < self.cfg.range_min_pct:
            return None, f"range {lo:.0f}-{hi:.0f} is too narrow"
        pos = (px - lo) / (hi - lo)                         # 0 = support, 1 = resistance
        if not -0.1 <= pos <= 1.1:
            return None, f"price left the range {lo:.0f}-{hi:.0f}, waiting for the next trend reading"
        if pos >= 1 - edge:
            return "PE", ""
        if pos <= edge:
            return "CE", ""
        return None, f"price is in the middle of the range {lo:.0f}-{hi:.0f}"

    # ---- every 5 minutes: chart candles and the "too quiet / too wild" check
    def on_bar_close(self, now: datetime):
        now_naive = now.replace(tzinfo=None)
        for s in self.symbols:
            df = self.c.intraday(self.ins["spot"][s])
            if df.empty:
                continue
            df = df[(df.index.date == self.day) & (df.index + BAR <= now_naive + timedelta(seconds=30))]
            if df.empty:
                continue
            self.push_candles(s, df)
            win = df.tail(self.cfg.consol_bars)
            rng = float(((win["high"] - win["low"]) / win["close"] * 100).median())
            ok = self.cfg.bar_range_min_pct <= rng <= self.cfg.bar_range_max_pct
            self.quiet_ok[s] = ok
            if not ok and self.cfg.entry_mode not in ("premium", "zone", "box_low"):
                self.log(f"{s}: 5-minute range {rng:.3f}% outside limits, entries paused", now, kind="scan")
            if now.time() >= self.cfg.entry_start and s not in self.trend_jobs:
                cut = self.trend_cut(now)
                if s not in self.trend or self.trend[s]["cut"] < cut:
                    self.decide_trend(now, s, df, cut)

    # ---- 1-minute bars from the 2-second LTP
    def add_tick(self, sym: str, now: datetime, px: float):
        bucket = int(now.timestamp() // 60)
        bars = self.b30.setdefault(sym, [])
        if bars and bars[-1][0] == bucket:
            b = bars[-1]
            b[2], b[3], b[4] = max(b[2], px), min(b[3], px), px
        else:
            bars.append([bucket, px, px, px, px])
            del bars[:-750]

    def box_signal(self, sym: str, side: str, px: float, d: int, day_open: float):
        """Returns (fire, note, box). note = plain-English state for the activity log, box = the box for the chart."""
        cfg, bars = self.cfg, self.b30.get(sym, [])
        run = [bars[-1]]                                    # only an unbroken run of bars counts
        for b in reversed(bars[:-1]):
            if b[0] != run[0][0] - 1:
                break
            run.insert(0, b)
        if len(run) < cfg.box_bars:
            return False, f"Building 1-minute candles: {len(run)}/{cfg.box_bars}", None
        w = run[-cfg.box_bars:]
        hi, lo = max(b[2] for b in w), min(b[3] for b in w)
        rng = hi - lo
        rng_pct = rng / px * 100
        if not (cfg.box_min_range_pct <= rng_pct <= cfg.box_max_range_pct):
            return False, (f"Last {cfg.box_bars} min range is {rng_pct:.3f}%, outside "
                           f"{cfg.box_min_range_pct}-{cfg.box_max_range_pct}%: not a consolidation yet"), None
        box = {"hi": round(hi, 2), "lo": round(lo, 2), "range_pct": round(rng_pct, 3),
               "t0": datetime.fromtimestamp(w[0][0] * 60, IST).isoformat(),
               "t1": datetime.fromtimestamp((w[-1][0] + 1) * 60, IST).isoformat()}
        if abs(w[-1][4] - w[0][1]) > cfg.box_drift_max * rng:
            return False, "Price is still sliding, not a flat box", None
        mid_v = (hi + lo) / 2 * d
        fallen = (mid_v - day_open) / abs(day_open) * 100
        if fallen < cfg.fall_min_pct:
            return False, f"Flat box {lo:.0f}-{hi:.0f}, but only {fallen:.2f}% from the open (needs {cfg.fall_min_pct}%)", box
        v = px * d
        vlo, vhi = min(hi * d, lo * d), max(hi * d, lo * d)
        if v > vlo + cfg.box_entry_zone * (vhi - vlo):
            return False, f"Flat box {lo:.0f}-{hi:.0f} found; waiting for price to reach the cheap end", box
        return True, f"Box {lo:.0f}-{hi:.0f}, price is in the cheapest zone", box

    def swing_high(self, before: list, hi: float, lo: float) -> float:
        """High where the LATEST fall into the box started. A later rise above the box, then a fall, replaces it.
        Small moves inside the box's own height are part of the consolidation, not a new fall."""
        turn = self.cfg.opt_swing_pct / 100
        highs = []                                          # [swing high, lowest price after it]
        rising, peak, trough = True, before[0][2], before[0][3]
        for b in before[1:]:
            high, low = b[2], b[3]
            if rising:
                peak = max(peak, high)
                if low <= peak * (1 - turn):
                    rising, trough = False, low
                    highs.append([peak, low])
            else:
                trough = min(trough, low)
                highs[-1][1] = trough
                if high >= trough * (1 + turn):
                    rising, peak = True, high
        if rising:
            highs.append([peak, peak])
        low_since = float("inf")
        for top, bottom in reversed(highs):
            low_since = min(low_since, bottom)
            if top > hi * (1 + turn):
                came_from_below = low_since < lo * (1 - self.cfg.opt_fall_min_pct / 100)
                return hi if came_from_below else top
        return hi

    # ---- "premium" mode: the option itself must fall first, then consolidate
    def premium_signal(self, key: str, px: float):
        """Returns (fire, note, box). All prices here are option premium."""
        cfg, bars = self.cfg, self.b30.get(key, [])
        run = [bars[-1]]                                    # only an unbroken run of bars counts
        for b in reversed(bars[:-1]):
            if b[0] != run[0][0] - 1:
                break
            run.insert(0, b)
        if len(run) <= cfg.box_bars:
            return False, f"Building 1-minute premium candles: {len(run)}/{cfg.box_bars + 1}", None
        w = run[-cfg.box_bars:]
        before = run[:-cfg.box_bars]
        hi, lo = max(b[2] for b in w), min(b[3] for b in w)
        rng = hi - lo
        peak = self.swing_high(before, hi, lo)
        fall_pts = peak - px if peak > hi else 0.0          # swing high -> current premium, in points
        fall = fall_pts / peak * 100
        recent = before[-60:]
        avg_bar = sum(x[2] - x[3] for x in recent) / len(recent) or 1e-9   # this option's normal 1-minute candle
        if fall_pts < cfg.opt_fall_mult * avg_bar:
            return False, (f"Fall from swing high {peak:.2f} to now {px:.2f} is {fall_pts / avg_bar:.1f}x a normal "
                           f"candle (needs {cfg.opt_fall_mult:g}x)"), None
        pk = max((i for i, x in enumerate(before) if x[2] >= peak - 1e-9), default=0)   # latest bar at the swing high
        leg = before[pk:]
        if len(leg) < cfg.opt_fall_min_bars:
            return False, f"The drop took only {len(leg)} bars; a real fall needs {cfg.opt_fall_min_bars}+", None
        if max(x[1] - x[4] for x in leg) > cfg.opt_fall_max_single * (peak - hi):
            return False, "The fall is mostly one candle, not a steady fall", None
        rng_pct = rng / px * 100
        if not (cfg.opt_box_min_range_pct <= rng_pct <= cfg.opt_box_max_range_pct):
            return False, (f"Premium fell {fall:.1f}%, but the range is {rng_pct:.1f}%, outside "
                           f"{cfg.opt_box_min_range_pct}-{cfg.opt_box_max_range_pct}%: not flat yet"), None
        zone_top = lo + cfg.box_entry_zone * rng
        touches = sum(1 for x in w if x[3] <= zone_top and x[4] > zone_top)   # bounces off the cheap end
        strong = touches >= cfg.zone_strong_touches
        box = {"hi": round(hi, 2), "lo": round(lo, 2), "range_pct": round(rng_pct, 2), "fall_pct": round(fall, 2),
               "fall_x": round(fall_pts / avg_bar, 1), "touches": touches, "strong": strong}
        if rng > 0 and (peak - hi) < cfg.opt_fall_box_mult * rng:
            return False, f"Flat box {lo:.2f}-{hi:.2f}, but the fall is not much bigger than the box", box
        if abs(w[-1][4] - w[0][1]) > cfg.box_drift_max * rng:
            return False, "Premium is still sliding, not a flat box", box
        if px > zone_top:
            return False, f"Flat box {lo:.2f}-{hi:.2f} found; waiting for the cheap end", box
        zt = "strong zone" if strong else "weak zone"
        return True, (f"Premium fell {fall:.1f}% ({fall_pts / avg_bar:.0f}x a normal candle), flat box "
                      f"{lo:.2f}-{hi:.2f} ({zt}, {touches} bounces), price in the cheapest zone"), box

    # ---- "box_low" mode: premium goes flat, dips to the low of the box, buy as it lifts
    def box_low_signal(self, key: str, px: float, min_pct: float | None = None, max_pct: float | None = None):
        """Returns (fire, note, box). All prices here are option premium."""
        cfg, bars = self.cfg, self.b30.get(key, [])
        n = cfg.low_box_bars
        min_pct = cfg.low_box_min_range_pct if min_pct is None else min_pct
        max_pct = cfg.low_box_max_range_pct if max_pct is None else max_pct
        if not bars:
            return False, "No premium candles yet", None
        run = [bars[-1]]                                    # only an unbroken run of bars counts
        for b in reversed(bars[:-1]):
            if b[0] != run[0][0] - 1:
                break
            run.insert(0, b)
        if len(run) <= n:
            return False, f"Building 1-minute premium candles: {len(run)}/{n + 1}", None
        w, cur = run[-n - 1:-1], run[-1]                    # finished candles make the box, the live one triggers
        hi, lo = max(b[2] for b in w), min(b[3] for b in w)
        rng = hi - lo
        rng_pct = rng / lo * 100
        if not (min_pct <= rng_pct <= max_pct):
            return False, (f"Last {n} min premium range is {rng_pct:.1f}%, outside {min_pct:g}-"
                           f"{max_pct:g}%: not a consolidation"), None
        box = {"hi": round(hi, 2), "lo": round(lo, 2), "range_pct": round(rng_pct, 2)}
        if abs(w[-1][4] - w[0][1]) > cfg.box_drift_max * rng:
            return False, "Premium is still sliding, not a flat box", box
        if cur[3] < lo:
            return False, f"Premium broke below the box low {lo:.2f}: no buy", box
        zone_top = lo + cfg.low_box_zone * rng
        dip = min(w[-1][3], cur[3])                         # lowest price of the last finished and the live candle
        if dip > zone_top:
            return False, f"Flat box {lo:.2f}-{hi:.2f}: waiting for price to come to the low", box
        if px < dip + cfg.low_box_lift * rng:
            return False, f"Near the box low {lo:.2f}: waiting for the lift", box
        if px > zone_top:
            return False, f"Flat box {lo:.2f}-{hi:.2f}: price already left the low, not chasing", box
        return True, f"Flat box {lo:.2f}-{hi:.2f}, lifting from the low {dip:.2f}", box

    def seed_premium(self, key: str, now: datetime):
        """Load today's 1-minute option candles, so a start/restart sees the earlier fall."""
        cur = int(now.timestamp() // 60)
        try:
            df = self.c.intraday(key, 1)
        except (requests.RequestException, RuntimeError) as e:
            self.log(f"Could not load earlier premium candles, building from live ticks: {e}", now, kind="error")
            return
        bars = []
        for ts, r in df.iterrows():
            if ts.date() != self.day:
                continue
            first = int(ts.tz_localize(IST).timestamp() // 60)
            o, h, l, c = (float(r[k]) for k in ("open", "high", "low", "close"))
            if first >= cur:                                # current minute is built from live ticks
                break
            while bars and first - bars[-1][0] > 1:         # a minute without trades: price unchanged
                last = bars[-1][4]
                bars.append([bars[-1][0] + 1, last, last, last, last])
            bars.append([first, o, h, l, c])
        if bars and cur - bars[-1][0] <= 3:                 # bridge the last few minutes up to now
            last = bars[-1][4]
            while bars[-1][0] < cur - 1:
                bars.append([bars[-1][0] + 1, last, last, last, last])
        self.b30[key] = bars[-750:]
        self.log(f"Loaded {len(self.b30[key])} earlier 1-minute premium candles", now, kind="scan")

    def contracts_near(self, sym: str, side: str, spot: float) -> list:
        """ATM and up to max_otm_steps OTM strikes of the nearest allowed expiry (ATM first)."""
        contracts = [c for c in self.ins["opts"][sym][side]
                     if (c["expiry"] - self.day).days >= self.cfg.min_dte]
        if not contracts:
            return []
        expiry = min(c["expiry"] for c in contracts)
        chain = sorted((c for c in contracts if c["expiry"] == expiry), key=lambda c: c["strike"])
        atm = min(range(len(chain)), key=lambda i: abs(chain[i]["strike"] - spot))
        step = 1 if side == "CE" else -1
        return [chain[atm + step * k] for k in range(self.cfg.max_otm_steps + 1)
                if 0 <= atm + step * k < len(chain)]

    def pick_contract(self, sym: str, side: str, cand: list):
        """Most OTM strike that passes the premium, spread and volume filters -> (contract, ask) or None."""
        qs = self.c.quotes([c["key"] for c in cand]) if cand else {}
        for c in reversed(cand):
            q = qs.get(c["key"])
            if not q:
                continue
            ask, bid = best_price(q, "sell"), best_price(q, "buy")
            if ask <= 0 or bid <= 0 or ask < self.cfg.min_premium:
                continue
            if (ask - bid) / ask * 100 > self.o.max_spread_pct:
                self.skip("spread_too_wide")
                continue
            if float(q.get("volume") or 0) < self.o.min_opt_volume:
                self.skip("option_volume_low")
                continue
            return c, ask
        return None

    def watched(self, sym: str, side: str, spot: float):
        """Keep watching one strike (so its candles stay continuous) until spot moves well away from it."""
        near = self.contracts_near(sym, side, spot)
        if not near:
            return None
        c = self.watch.get(sym)
        if c:
            gap = abs(near[1]["strike"] - near[0]["strike"]) if len(near) > 1 else 0
            if c["side"] == side and c["expiry"] == near[0]["expiry"] and abs(c["strike"] - spot) <= gap * (self.cfg.max_otm_steps + 1):
                return c
        pick = self.pick_contract(sym, side, near)
        if not pick:
            return None
        self.watch[sym] = {**pick[0], "side": side}
        self.log(f"{sym}: now watching the premium of {pick[0]['strike']:g} {side}", kind="scan")
        return self.watch[sym]

    def think(self, sym: str, now: datetime, side: str, note: str, px: float, box: dict | None):
        """One throttled 'what the bot is thinking' line for the activity log, plus the box for the chart."""
        if time.time() - self.last_think < self.cfg.think_every_sec:
            return
        self.last_think = time.time()
        idx = "" if self.cfg.entry_mode in ("premium", "box_low") else f" | LTP {px:.2f}"
        self.log(f"{sym} watching for {side}: {note}{idx}", now, kind="think",
                 meta={"price": round(px, 2), "box": box})
        if box and self.cfg.entry_mode == "consolidation":     # the dashboard chart is in index points
            self.signal(now, sym, "box", px, side, note, meta=box)

    # ---- "zone" mode: resistance (PE) / support (CE) on the index chart
    def index_bars(self, sym: str, now: datetime):
        minute = int(now.timestamp() // 60)
        if self.idx1.get(sym, (None,))[0] != minute:
            df = self.c.intraday(self.ins["spot"][sym], 1)
            start = now.replace(second=0, microsecond=0, tzinfo=None)
            self.idx1[sym] = (minute, df[(df.index.date == self.day) & (df.index < start)])
        return self.idx1[sym][1]

    def zone_signal(self, sym: str, side: str, px: float, df: pd.DataFrame):
        """Returns (fire, note, box). For CE all prices are sign-flipped, so support is handled like resistance."""
        cfg = self.cfg
        name = "resistance" if side == "PE" else "support"
        d = 1 if side == "PE" else -1
        high = [float(x) for x in (df["high"] if d == 1 else -df["low"])]
        low = [float(x) for x in (df["low"] if d == 1 else -df["high"])]
        close = [float(x) * d for x in df["close"]]
        v, w = px * d, px * cfg.zone_width_pct / 100
        used = self.used_zone.get(sym)
        if used is not None and v < used * d - 2 * w:       # price left the zone: it may be traded again
            del self.used_zone[sym]
            used = None
        zones = []
        for i in range(2, len(high) - 2):
            level = high[i]
            if level < max(high[i - 2:i + 3]):
                continue
            if any(c > level + w for c in close[i + 1:]):   # broken: no longer a level
                continue
            if level - min(low[i + 1:]) < px * cfg.react_min_pct / 100:
                continue
            base = close[max(0, i - cfg.zone_base_bars + 1):i + 1]
            near = sum(1 for c in base if level - c <= 2 * w)
            zones.append((level, near >= cfg.zone_strong_bars))
        here = [z for z in zones if abs(v - z[0]) <= w]
        if not here:
            ahead = [z[0] for z in zones if z[0] > v]
            if not ahead:
                return False, f"No {name} on the index chart near the price yet", None
            return False, f"Waiting for a pullback to {name} {min(ahead) * d:.2f}", None
        level, strong = max(here, key=lambda z: z[1])       # prefer the strong one
        real = level * d
        if used is not None and abs(real - used) <= w:
            return False, f"{name} {real:.2f} already traded: price must leave the zone first", None
        box = {"level": round(real, 2), "hi": round(real + w, 2), "lo": round(real - w, 2), "strong": strong}
        return True, f"Index at {'strong' if strong else 'weak'} {name} {real:.2f}", box

    # ---- every 2 seconds: tick entry in the direction of the day trend
    def on_tick(self, now: datetime):
        cfg = self.cfg
        self.poll_trend(now)
        if self.halted or self.pos is not None or not (cfg.entry_start <= now.time() <= cfg.entry_end):
            self.swing.clear()
            return
        count, cap = ((self.nshadow, cfg.max_shadow_trades) if self.limit_hit
                      else (self.ntr, cfg.max_trades_per_day))
        if count >= cap:
            return
        for sym in self.symbols:
            if sym not in self.trend:
                if sym not in self.trend_jobs and time.time() - self.trend_try >= 10:
                    self.trend_try = time.time()
                    self.on_bar_close(now)
                continue
            tr = self.trend[sym]
            key = self.ins["spot"][sym]
            px = float((self.c.quotes([key]).get(key) or {}).get("last_price") or 0)
            if px <= 0:
                continue
            self.add_tick(sym, now, px)                     # keeps building bars during the cooldown too
            side, why = self.side_now(tr, px)
            if side is None:
                if why:
                    self.think(sym, now, "an entry", why, px, None)
                continue
            if self.last_side.get(sym) != side:             # pullback mode measures its swing per side
                self.swing.pop(sym, None)
                self.last_side[sym] = side
            inv = tr.get("inval")
            if inv and ((side == "PE" and px > inv) or (side == "CE" and px < inv)):
                tr["state"], tr["inval"] = "PAUSED", None
                self.flip.pop(sym, None)
                self.log(f"{sym} crossed the AI invalidation level {inv:.2f} (LTP {px:.2f}): the trend call is "
                         f"wrong, no entries until the next trend reading", now, kind="ai", meta={"price": px, "level": inv})
                self.signal(now, sym, "invalidated", px, side, f"crossed {inv:.2f}", meta={"level": inv})
                continue
            contract = None
            if cfg.entry_mode in ("premium", "box_low"):
                contract = self.watched(sym, side, px)
                if contract is None:
                    continue
                okey = contract["key"]
                opx = float((self.c.quotes([okey]).get(okey) or {}).get("last_price") or 0)
                if opx <= 0:
                    continue
                old = self.b30.get(okey)                    # None = never loaded
                if old is None or (old and int(now.timestamp() // 60) - old[-1][0] > 1):
                    self.seed_premium(okey, now)
                self.add_tick(okey, now, opx)               # keeps building bars during the cooldown too
            zone = None
            if cfg.entry_mode == "zone":                    # also runs in cooldown, to see price leave a zone
                try:
                    zone = self.zone_signal(sym, side, px, self.index_bars(sym, now))
                except (requests.RequestException, RuntimeError) as e:
                    self.log(f"{sym}: could not load index candles: {e}", now, kind="error")
                    continue
            if self.cooldown.get(sym, now) > now:
                self.swing.pop(sym, None)
                if cfg.entry_mode != "pullback":
                    self.think(sym, now, side, f"cooling down until {self.cooldown[sym]:%H:%M}", px, None)
                continue
            d = 1 if side == "CE" else -1                   # flip the sign so "higher" = with the trend
            v, day_open = px * d, self.trend[sym]["open"] * d
            box = None
            if cfg.entry_mode == "premium":
                fire, note, box = self.premium_signal(okey, opx)
                if not fire:
                    self.think(sym, now, side, f"{contract['strike']:g} {side} @ {opx:.2f}: {note}", px, box)
                    continue
                what = f"{contract['strike']:g} {side} premium fell and consolidated ({opx:.2f}), index"
            elif cfg.entry_mode == "box_low":
                fire, note, box = self.box_low_signal(okey, opx)
                if not fire:
                    self.think(sym, now, side, f"{contract['strike']:g} {side} @ {opx:.2f}: {note}", px, box)
                    continue
                what = f"{contract['strike']:g} {side} @ {opx:.2f}: {note}, index"
            elif cfg.entry_mode == "zone":
                fire, note, box = zone
                if not fire:
                    self.think(sym, now, side, note, px, box)
                    continue
                what = note
            elif cfg.entry_mode == "consolidation":
                fire, note, box = self.box_signal(sym, side, px, d, day_open)
                if not fire:
                    self.think(sym, now, side, note, px, box)
                    continue
                what = "consolidation box, cheapest zone"
            else:
                best, worst = self.swing.get(sym, (v, v))
                best, worst = (v, v) if v > best else (best, min(worst, v))
                self.swing[sym] = (best, worst)
                if (best - worst) / px * 100 < cfg.pullback_min_pct or (v - worst) / px * 100 < cfg.turn_pct:
                    continue
                self.swing[sym] = (v, v)                    # this pullback is used up
                if worst <= day_open or (best - worst) / (best - day_open) > cfg.max_retrace:
                    self.skip("pullback_too_deep")
                    continue
                what = "pullback over"
            if cfg.entry_mode not in ("premium", "zone", "box_low") and not self.quiet_ok.get(sym, False):   # index range filter
                self.skip("bar_range")
                continue
            vq = self.c.quotes([self.ins["vix"]]).get(self.ins["vix"])
            if not vq:
                continue
            vix = float(vq["last_price"])
            self.last_vix = round(vix, 2)
            if not (cfg.vix_min <= vix <= cfg.vix_max):
                self.skip("vix_out_of_band")
                continue
            leg = abs(px / self.trend[sym]["open"] - 1) * 100
            self.last_scan = f"{sym}: {what} at {px:.2f} -> {side}"
            self.log(self.last_scan, now, kind="scan", meta={"price": px, "box": box if cfg.entry_mode != "pullback" else None})
            if cfg.entry_mode == "consolidation" and box:
                self.signal(now, sym, "box", px, side, note, meta=box)
            self.entry_box = box if cfg.entry_mode in ("premium", "zone", "box_low") else None
            self.try_enter(now, sym, side, vix, leg, contract)
            if self.pos is not None:
                if cfg.entry_mode == "zone":
                    self.used_zone[sym] = box["level"]
                return

    def wait_for_uptick(self, sym: str, key: str) -> bool:
        """True as soon as LTP trades at least uptick_step above the price at setup time."""
        ref, end, checked = 0.0, time.time() + self.o.uptick_timeout_sec, time.time()
        while time.time() < end:
            ltp = float((self.c.quotes([key]).get(key) or {}).get("last_price") or 0)
            if ltp > 0 and not ref:
                ref = ltp                                   # price when the setup was found
            elif ref and ltp >= ref + self.o.uptick_step - 1e-9:
                self.log(f"{sym}: premium moved up from {ref:.2f}, buying", kind="scan")
                return True
            if time.time() - checked >= self.o.feed_poll_sec:   # open shadow trades keep their stops meanwhile
                checked = time.time()
                self.poll_tests(now_ist())
                self.poll_variants(now_ist())
            time.sleep(0.05)
        self.log(f"{sym}: premium did not move above {ref:.2f}, setup skipped" if ref else
                 f"{sym}: no live price, setup skipped", kind="scan" if ref else "error")
        return False

    def try_enter(self, now: datetime, sym: str, side: str, vix: float, leg: float, contract: dict | None = None):
        cfg = self.cfg
        phase = "after_limit" if self.limit_hit else "official"
        spot_q = self.c.quotes([self.ins["spot"][sym]]).get(self.ins["spot"][sym])
        if not spot_q:
            return
        spot = float(spot_q["last_price"])
        cand = [contract] if contract else self.contracts_near(sym, side, spot)   # buy the strike we watched
        if not cand:
            self.skip("no_contracts")
            return
        pick = self.pick_contract(sym, side, cand)
        if pick is None:
            self.watch.pop(sym, None)
            self.log(f"{sym}: no strike passes premium>={cfg.min_premium:g}, spread<={self.o.max_spread_pct}%, "
                     f"volume>={self.o.min_opt_volume}", now)
            return
        c, ask = pick
        if not self.wait_for_uptick(sym, c["key"]):
            return
        pick = self.pick_contract(sym, side, [c])           # fresh ask after the uptick
        if pick is None:
            return
        c, ask = pick
        now = now_ist()
        entry_fill = tick(ask)
        base = self.day_start if phase == "after_limit" else self.equity
        nlots = int(base * cfg.alloc_pct / 100 // (entry_fill * c["lot"]))
        tp, sl = entry_fill * (1 + cfg.tp_pct / 100), entry_fill * (1 - cfg.sl_pct / 100)
        sl_exit = tick(sl * (1 - cfg.slippage_pct / 100))   # buffer for a bad stop fill
        budget = self.loss_amt if phase == "after_limit" else self.loss_amt + self.realized
        lots_by_capital = nlots
        while nlots >= 1:                                   # worst case must fit the daily loss budget
            q_ = nlots * c["lot"]
            worst = (entry_fill - sl_exit) * q_ + charges(cfg, entry_fill * q_, sl_exit * q_)
            if worst <= budget:
                break
            nlots -= 1
        if nlots < 1:
            if lots_by_capital >= 1 and phase == "official":
                # Sizing keeps a stop-loss inside the daily loss limit, so the -8% line is never crossed;
                # when the budget left cannot fund even one lot the limit is effectively reached.
                self._hit_limit(now, "MAX_LOSS_HIT", "remaining loss budget too small for one lot")
                return
            self.skip("capital_or_loss_budget_too_small")
            self.log(f"{sym}: not enough capital for 1 lot", now)
            return
        qty = nlots * c["lot"]
        net_tp = (tp - entry_fill) * qty - charges(cfg, entry_fill * qty, tp * qty)
        if net_tp <= 0:
            self.skip("target_does_not_cover_charges")
            self.log(f"{sym}: +{cfg.tp_pct}% target would not cover charges, skipped", now)
            return
        self.pos = {"sym": sym, "side": side, "key": c["key"], "strike": c["strike"], "expiry": c["expiry"],
                    "lots": nlots, "qty": qty, "entry_fill": entry_fill, "tp": tp, "sl": sl,
                    "entry_time": now, "vix": round(vix, 2), "leg_pct": round(leg, 2), "phase": phase,
                    "zone_strong": bool((self.entry_box or {}).get("strong"))}
        if feed := getattr(self.c, "feed", None):           # arm the tick-level stop and target
            feed.hit.pop(c["key"], None)
            feed.stops[c["key"]] = (sl, tp)
        self.tests += [{"key": c["key"], "entry": entry_fill, "bid": entry_fill, "qty": qty, "ts": now, "tp": tp_, "sl": sl_}
                       for tp_, sl_ in parse_exits(cfg.test_exits)]
        if phase == "official":
            self.ntr += 1
        else:
            self.nshadow += 1
        tag = "[after-limit] " if phase == "after_limit" else ""
        self.log(f"{tag}ENTRY {sym} {side} {c['strike']:g} exp {c['expiry']} | {nlots} lot(s) x {c['lot']} "
                 f"@ ask {entry_fill} | TP {tp:.2f} SL {sl:.2f} | VIX {vix:.2f} leg {leg:.2f}% "
                 f"| spot {spot:.2f}", now, kind="trade",
                 meta={"price": entry_fill, "spot": spot, "strike": c["strike"], "side": side, "sym": sym})
        self.signal(now, sym, "entry", entry_fill, side, f"{nlots} lot(s), premium {entry_fill}")
        self.push_status(now, force=True)

    # ---- end of day
    def report(self, now: datetime):
        t = pd.DataFrame(self.trades)
        pct = lambda x: x / self.day_start * 100
        lines = [f"===== DAY REPORT {self.day} ({self.status}) =====",
                 f"OFFICIAL: {self.realized:+,.2f} ({pct(self.realized):+.2f}%) from {self.ntr} trade(s)",
                 f"AFTER LIMIT (record only): {self.shadow_realized:+,.2f} from {self.nshadow} trade(s)",
                 f"IF TRADING HAD CONTINUED: {self.realized + self.shadow_realized:+,.2f} "
                 f"({pct(self.realized + self.shadow_realized):+.2f}%)"]
        if not t.empty:
            lines.append(f"all trades: wins {(t.net_pnl > 0).sum()} / losses {(t.net_pnl <= 0).sum()} | "
                         f"charges {t.charges.sum():,.2f}")
            lines.append("exits: " + ", ".join(f"{k}={v}" for k, v in t.exit_reason.value_counts().items()))
        for (name, sym), nets in sorted(self.vdone.items()):
            lines.append(f"variant {name} {sym}: {len(nets)} trade(s), {sum(n > 0 for n in nets)} won, "
                         f"net {sum(nets):+,.0f}, per trade {sum(nets) / len(nets):+,.0f}")
        for (tp, sl), nets in sorted(self.test_done.items()):
            lines.append(f"test target {tp:g}% / stop {sl:g}%: {len(nets)} trade(s), {sum(n > 0 for n in nets)} won, "
                         f"net {sum(nets):+,.0f}")
        if self.skips:
            lines.append("skipped: " + ", ".join(f"{k}={v}" for k, v in self.skips.items()))
        lines.append("PAPER TRADING ONLY - no real orders were placed.")
        for ln in lines:
            self.log(ln, now, kind="report")
        off = t[t.phase == "official"] if not t.empty and "phase" in t else t
        self.store.upsert("daily_summary", {
            "trade_date": self.day.isoformat(), "run_id": self.run_id, "status": self.status,
            "official_pnl": round(self.realized, 2), "official_pnl_pct": round(pct(self.realized), 2),
            "official_trades": self.ntr, "after_limit_pnl": round(self.shadow_realized, 2),
            "after_limit_trades": self.nshadow,
            "wins": int((off.net_pnl > 0).sum()) if len(off) else 0,
            "losses": int((off.net_pnl <= 0).sum()) if len(off) else 0,
            "charges": round(float(t.charges.sum()), 2) if not t.empty else 0,
            "skips": self.skips}, "trade_date")


# --------------------------------------------------------------------------- runner
def now_ist() -> datetime:
    return datetime.now(IST)


def run(engine: LiveEngine, opts: LiveOpts):
    cfg = engine.cfg
    started = time.time()
    now = now_ist()
    engine.init_day(now)

    def stop(msg: str, status: str):
        engine.log(msg, now_ist())
        engine.finish_run(status)
        engine.flush(force=True)
        sys.exit(0)

    if now.weekday() >= 5:
        stop("Weekend - market is closed.", "skipped_weekend")
    open_dt = now.replace(hour=9, minute=15, second=0, microsecond=0)
    close_dt = now.replace(hour=15, minute=30, second=0, microsecond=0)
    if now >= close_dt:
        stop("Market is already closed for today (15:30).", "skipped_closed")
    if now < open_dt:
        engine.log(f"Waiting for market open (09:15). Now {now:%H:%M:%S}")
        while now_ist() < open_dt:
            time.sleep(min(30, max(1, (open_dt - now_ist()).total_seconds())))
        time.sleep(opts.bar_grace_sec)

    # holiday check: the index must have ticked today
    spot0 = engine.ins["spot"][engine.symbols[0]]
    nq = engine.c.quotes([spot0]).get(spot0, {})
    ts = str(nq.get("timestamp", ""))
    if ts and ts[:10] != engine.day.isoformat():
        stop(f"Index last tick is from {ts[:10]}, not today - market looks closed (holiday?).", "skipped_holiday")

    engine.c.start_feed(engine.log_path.replace("live_log_", "live_ticks_"))
    feed_live = None
    engine.restore(now_ist())
    now = now_ist()
    next_bar = now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 5) + BAR
    next_scan = next_bar + timedelta(seconds=opts.bar_grace_sec)
    engine.log("Running. Ctrl+C to stop (an open paper position will be closed at the last bid).")
    engine.push_status(now, force=True)
    try:
        engine.on_bar_close(now)            # candles so far (and the trend, if started late)
    except (requests.RequestException, RuntimeError) as e:
        engine.log(f"data error, retrying: {e}", now, kind="error")
    status = "crashed"                      # replaced below on every clean exit path
    try:
        while True:
            now = now_ist()
            try:
                engine.on_poll(now)
                engine.poll_tests(now)
                engine.poll_variants(now)
                if now >= next_scan:
                    next_scan += BAR
                    engine.on_bar_close(now)
                    engine.push_status(now, force=True)
                else:
                    engine.push_status(now)
                engine.on_tick(now)
            except (requests.RequestException, RuntimeError) as e:
                engine.log(f"data error, retrying: {e}", now, kind="error")
            engine.flush()
            if time.time() - started > opts.max_runtime_min * 60:
                engine.log("Runner time limit reached - closing any open position and stopping.", now)
                if engine.pos is not None:
                    engine.close_pos(now, engine.pos.get("last_bid") or engine.pos["entry_fill"], "RUNNER_LIMIT")
                status = "time_limit"
                break
            if engine.pos is None and (engine.halted or now.time() >= cfg.squareoff):
                status = "done"
                break
            feed = engine.c.feed
            if feed.live != feed_live and (feed.live or time.time() - feed.started > 5):
                feed_live = feed.live
                engine.log("Price feed: live websocket" if feed_live else
                           f"Price feed: websocket down, using REST every {REST_EVERY:g}s. {feed.error}",
                           now, kind="info" if feed_live else "error")
            time.sleep(opts.feed_poll_sec if feed.live else opts.poll_sec)
    except KeyboardInterrupt:
        status = "stopped"
        if engine.pos is not None:
            q = engine.c.quotes([engine.pos["key"]]).get(engine.pos["key"], {})
            engine.close_pos(now_ist(), best_price(q, "buy") or engine.pos["entry_fill"], "MANUAL_STOP")
    finally:
        if status == "crashed":
            engine.log("Run ended with an error - see the GitHub Actions log.", now_ist(), kind="error")
        engine.poll_tests(now_ist(), reason="RUN_END")
        engine.poll_variants(now_ist(), reason="RUN_END")
        engine.c.feed.close(final=True)
        engine.report(now_ist())
        engine.finished = True
        engine.push_status(now_ist(), force=True)
        engine.finish_run(status)
        engine.flush(force=True)


def check(client: UpstoxClient, ins: dict, symbols: list[str]):
    print("Spot keys:", ins["spot"], "| VIX key:", ins["vix"])
    keys = list(ins["spot"].values()) + [ins["vix"]]
    got = client.quotes(keys)
    for k in keys:
        q = got.get(k)
        print(f"  {k}: " + (f"last {q.get('last_price')} prev_close {q.get('prev_close_price')} "
                            f"ts {q.get('timestamp')}" if q else "NO QUOTE - key may be wrong"))
    for s in symbols:
        chain = ins["opts"][s]
        exps = sorted({c["expiry"] for t in ("CE", "PE") for c in chain[t]})
        lots = sorted({c["lot"] for t in ("CE", "PE") for c in chain[t]})
        print(f"  {s}: CE {len(chain['CE'])}, PE {len(chain['PE'])} contracts | lot size {lots} "
              f"| next expiries {[e.isoformat() for e in exps[:3]]}")
        df = client.intraday(ins["spot"][s])
        print(f"  {s}: {len(df)} five-minute candles from the intraday API today")
    print("Check done.")


def main():
    ap = argparse.ArgumentParser(description="Live paper trading on Upstox data (no real orders)")
    ap.add_argument("--symbols", nargs="+", default=None, choices=list(LIVE_INDEX))
    ap.add_argument("--capital", type=float, default=None)
    ap.add_argument("--tp", type=float, default=None)
    ap.add_argument("--sl", type=float, default=None)
    ap.add_argument("--leg", type=float, default=None, help="minimum trend leg size %% of the index")
    ap.add_argument("--vix-min", type=float, default=None)
    ap.add_argument("--vix-max", type=float, default=None)
    ap.add_argument("--min-opt-volume", type=int, default=None)
    ap.add_argument("--max-spread", type=float, default=None, help="max bid-ask spread %% of ask")
    ap.add_argument("--no-continue", action="store_true",
                    help="stop for the day at the +10%% / -8%% limit instead of continuing as after_limit")
    ap.add_argument("--check", action="store_true", help="smoke test the API connection and exit")
    a = ap.parse_args()

    token = os.environ.get("UPSTOX_ACCESS_TOKEN")
    if not token:
        sys.exit("Set UPSTOX_ACCESS_TOKEN first (see the notes at the top of this file).")
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_KEY")
    strategy_b = os.environ.get("STRATEGY", "").strip().lower() == "b"
    store = Store(url, key, "_b" if strategy_b else "") if url and key else NullStore()

    settings = store.get_settings()                          # defaults < dashboard settings < CLI flags
    cfg, opts, applied = apply_settings(Config(), LiveOpts(), settings)
    cli = {"capital": a.capital, "tp_pct": a.tp, "sl_pct": a.sl, "leg_min_pct": a.leg, "vix_min": a.vix_min,
           "vix_max": a.vix_max}
    cfg = replace(cfg, **{k: v for k, v in cli.items() if v is not None})
    if a.min_opt_volume is not None:
        opts = replace(opts, min_opt_volume=a.min_opt_volume)
    if a.max_spread is not None:
        opts = replace(opts, max_spread_pct=a.max_spread)
    if a.no_continue:
        cfg = replace(cfg, continue_after_limit=False)
    if strategy_b:
        cfg = replace(cfg, **STRATEGY_B)
        print(f"STRATEGY B: target {cfg.tp_pct:g}% / stop {cfg.sl_pct:g}%, separate *_b tables", flush=True)
    symbols = a.symbols or DAY_SYMBOLS.get(now_ist().weekday())
    if not symbols:
        if not a.check:
            print("No trading scheduled today (only Mon, Tue, Wed, Thu). Exiting.")
            return
        symbols = list(LIVE_INDEX)

    client = UpstoxClient(token)
    ins = load_instruments(symbols)
    if a.check:
        check(client, ins, symbols)
        if store.enabled:
            ok = store._req("GET", "settings", {"id": "eq.1", "select": "id"})
            print("  Supabase:", "connected" if ok is not None else "FAILED (see message above)",
                  "| saved settings:", sorted(applied) or "none")
        else:
            print("  Supabase: not configured (SUPABASE_URL / SUPABASE_SERVICE_KEY missing)")
        return

    params = {k: (str(v) if isinstance(v, dtime) else v) for k, v in asdict(cfg).items()}
    params.update({"symbols": symbols, "max_spread_pct": opts.max_spread_pct,
                   "min_opt_volume": opts.min_opt_volume})
    run_id = store.start_run(now_ist().date(), params, os.environ.get("GITHUB_RUN_URL"))
    if settings.get("enabled") is False:
        print("Trading is switched off in the dashboard settings (enabled = false). Exiting.")
        store.update_run(run_id, {"status": "disabled", "finished_at": now_ist().isoformat()})
        return
    run(LiveEngine(cfg, opts, client, ins, symbols, store=store, run_id=run_id), opts)


if __name__ == "__main__":
    main()