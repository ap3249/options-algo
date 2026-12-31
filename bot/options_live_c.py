"""Strategy C: only the sideways breakout rule (sideways.py), saved in the *_c tables, with its own paper balance.

The box_low rule of strategies A and B never buys here. options_live.py is not modified; this file only
swaps those parts, then runs it.
"""
from dataclasses import replace

import compound
import options_live as bot
import sideways

OVERRIDES = {"test_exits": "", "variants": ""}


compound.install("C")                  # before StoreC: the balance view has no _c copy


class StoreC(bot.Store):
    """Writes to the *_c tables. Settings are shared with strategy A."""

    def _req(self, method, table, *args, **kwargs):
        if table != "settings":
            table += "_c"
        return super()._req(method, table, *args, **kwargs)


_apply_settings = bot.apply_settings


def apply_settings_c(cfg, opts, saved):
    cfg, opts, applied = _apply_settings(cfg, opts, saved)
    return replace(cfg, **OVERRIDES), opts, applied


def only_sideways():
    """Switch the box_low rule off and the sideways rule on (also used by replay.py --only-sideways)."""
    bot.LiveEngine.on_tick = lambda self, now: None          # the box_low rule: never looks for an entry
    bot.LiveEngine.decide_trend = lambda self, *a: None      # no trend reading, so no AI calls
    sideways.install()


bot.Store = StoreC
bot.apply_settings = apply_settings_c

if __name__ == "__main__":
    print("STRATEGY C: sideways breakout only, *_c tables", flush=True)
    only_sideways()
    bot.main()
