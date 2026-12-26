"""Strategy B: the same bot as options_live.py with a 3% target / 3% stop, saved in the *_b tables.

options_live.py is not modified; this file only swaps the table names and those settings, then runs it.
"""
from dataclasses import replace

import options_live as bot

# values that differ from strategy A (from the 30-day backtest); everything else follows the dashboard settings
OVERRIDES = {"tp_pct": 3.0, "sl_pct": 3.0, "test_exits": "", "variants": ""}


class StoreB(bot.Store):
    """Writes to the *_b tables. Settings are shared with strategy A."""

    def _req(self, method, table, *args, **kwargs):
        if table != "settings":
            table += "_b"
        return super()._req(method, table, *args, **kwargs)


_apply_settings = bot.apply_settings


def apply_settings_b(cfg, opts, saved):
    cfg, opts, applied = _apply_settings(cfg, opts, saved)
    return replace(cfg, **OVERRIDES), opts, applied


bot.Store = StoreB
bot.apply_settings = apply_settings_b

if __name__ == "__main__":
    print(f"STRATEGY B: target {OVERRIDES['tp_pct']:g}% / stop {OVERRIDES['sl_pct']:g}%, *_b tables", flush=True)
    bot.main()
