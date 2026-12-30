"""Start each day with the compounded paper balance (the paper_balance view) instead of a fixed capital.

install("A") wraps options_live.apply_settings. If the balance cannot be read, the dashboard capital is used.
"""
import os
from dataclasses import replace

import options_live as bot


def balance(store, url: str, key: str, strategy: str):
    rows = store(url, key)._req("GET", "paper_balance", {
        "strategy": f"eq.{strategy}", "trade_date": f"lt.{bot.now_ist().date().isoformat()}",
        "select": "end_balance", "order": "trade_date.desc", "limit": "1"})
    return float(rows[0]["end_balance"]) if rows else None


def install(strategy: str):
    apply_settings, store = bot.apply_settings, bot.Store      # the plain Store: no table suffix

    def apply_with_balance(cfg, opts, saved):
        cfg, opts, applied = apply_settings(cfg, opts, saved)
        url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_KEY")
        if url and key:
            amount = balance(store, url, key, strategy)
            if amount:
                cfg = replace(cfg, capital=amount)
                print(f"Capital (compounded balance {strategy}): {amount:,.0f}", flush=True)
            else:
                print(f"WARNING: balance not found, using capital {cfg.capital:,.0f}", flush=True)
        return cfg, opts, applied

    bot.apply_settings = apply_with_balance
