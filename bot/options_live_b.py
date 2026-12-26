"""Strategy B: kept as close to the 30-day backtest as possible, saved in the *_b tables.

The same bot as options_live.py, except:
  - 3% target / 3% stop
  - prices are read for entries every 3 seconds, like the backtest's simulated ticks
The stop and target of an open position still trigger on every websocket tick, so fills stay near the level.
options_live.py is not modified; this file only swaps those parts, then runs it.
"""
import time
from dataclasses import replace

import options_live as bot

# values that differ from strategy A (from the 30-day backtest); everything else follows the dashboard settings
OVERRIDES = {"tp_pct": 3.0, "sl_pct": 3.0, "test_exits": "", "variants": ""}
STEP_SEC = 3.0          # the backtest looked at the price 20 times a minute


class StoreB(bot.Store):
    """Writes to the *_b tables. Settings are shared with strategy A."""

    def _req(self, method, table, *args, **kwargs):
        if table != "settings":
            table += "_b"
        return super()._req(method, table, *args, **kwargs)


class EngineB(bot.LiveEngine):
    def wait_for_uptick(self, sym, key):
        """The backtest's version: compare the price every STEP_SEC seconds."""
        ref = float((self.c.quotes([key]).get(key) or {}).get("last_price") or 0)
        for _ in range(int(self.o.uptick_timeout_sec // STEP_SEC)):
            time.sleep(STEP_SEC)
            ltp = float((self.c.quotes([key]).get(key) or {}).get("last_price") or 0)
            if ref and ltp >= ref + self.o.uptick_step - 1e-9:
                self.log(f"{sym}: premium moved up from {ref:.2f}, buying", kind="scan")
                return True
        self.log(f"{sym}: premium did not move above {ref:.2f}, setup skipped", kind="scan")
        return False


_apply_settings = bot.apply_settings


def apply_settings_b(cfg, opts, saved):
    cfg, opts, applied = _apply_settings(cfg, opts, saved)
    opts = replace(opts, poll_sec=STEP_SEC, feed_poll_sec=STEP_SEC)
    return replace(cfg, **OVERRIDES), opts, applied


bot.Store = StoreB
bot.LiveEngine = EngineB
bot.apply_settings = apply_settings_b

if __name__ == "__main__":
    print(f"STRATEGY B: target {OVERRIDES['tp_pct']:g}% / stop {OVERRIDES['sl_pct']:g}%, *_b tables", flush=True)
    bot.main()
