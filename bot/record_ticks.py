"""Record live ticks (LTP, bid, ask) for Nifty, Sensex, VIX and options around the money. Never trades."""
import csv, os, time
from datetime import time as dtime

import options_live as m

STRIKES = 10            # strikes on each side of the money
SPLIT, CLOSE = dtime(12, 30), dtime(15, 31)      # two runs a day: GitHub kills a job after 6 hours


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
                        for c in near[:2 * STRIKES + 1]:
                            keys.add(c["key"])
                            if c["key"] not in seen:
                                seen.add(c["key"])
                                names.writerow([c["key"], sym, side, c["strike"], c["expiry"], c["lot"]])
            except Exception as e:                            # keep recording if one refresh fails
                print("strike refresh failed:", e, flush=True)
        feed.want(list(keys))
        time.sleep(1)
    feed.close(final=True)
    with open(f"ticks_{stamp}.csv") as f:
        print(f"keys: {len(keys)} | ticks: {sum(1 for _ in f)} | feed error: {feed.error or 'none'}")


if __name__ == "__main__":
    main()
