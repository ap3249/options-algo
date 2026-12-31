"""Strategy B: the same bot as options_live.py with one change, saved in the *_b tables.

  - buys only in the lowest 20% of the box (A uses the dashboard value, 35% by default)
Target, stop, speed and limits are the same as A, so the two can be compared day by day.
options_live.py is not modified; this file only swaps those parts, then runs it.
"""
from dataclasses import replace

import compound
import options_live as bot
import sideways

OVERRIDES = {"low_box_zone": 0.2, "test_exits": "", "variants": ""}


compound.install("B")                  # before StoreB: the balance view has no _b copy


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
    print(f"STRATEGY B: buy zone {OVERRIDES['low_box_zone']:g} of the box, *_b tables", flush=True)
    sideways.install()
    bot.main()
