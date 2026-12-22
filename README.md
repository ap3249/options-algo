# Options paper trader

Live **paper trading** of an index-options strategy (Nifty, optionally Sensex).
No real orders are ever placed. The bot only reads market data from Upstox.

```
GitHub Actions (starts ~10:00 IST: Nifty on Mon and Tue, Sensex on Thu and Fri)
      |  runs bot/options_live.py
      v
Upstox market data  --->  bot  --->  Supabase (trades, log, status, daily summary)
                                          ^
                                          |  read + edit settings
                              GitHub Pages dashboard (docs/)
```

## What the bot does

- Reads the trend from today's 5-minute candles. Uptrend: a dip and a light pause, then buy a CE.
  Downtrend: a bounce and a light pause, then buy a PE.
- Skips the day or the moment when India VIX or the candle size is too low or too high.
- Picks an option with premium above 50, a tight bid-ask gap and real volume.
- Buys at the ask, sells at the bid. +2% take profit, -2.75% stop loss, square-off at 15:15.
- All profit and loss includes brokerage, STT, exchange fees, GST and stamp duty.
- **Daily limits:** +10% and -8% of the day's capital are the official limits. When one is hit, the
  official P&L is frozen. The bot keeps taking paper trades and marks them `after_limit`, so you can
  see what would have happened. Turn this off in Settings ("Keep paper trading after the daily limit").

## One-time setup

### 1. Upstox token (free, valid for one year)

1. Go to <https://upstox.com/developer/apps> and create an app (any name, any redirect URL).
2. Open the **Analytics** tab and generate an **Analytics Token**. It is read-only and lasts one year.
   Only one is active per account: generating a new one cancels the old one.
3. Copy it. This is `UPSTOX_ACCESS_TOKEN`.

### 2. Supabase (free)

1. Create a project at <https://supabase.com>.
2. **SQL Editor -> New query**, paste all of `supabase/schema.sql`, press **Run**.
3. **Authentication -> Users -> Add user**: create your own email and password.
   Then **Authentication -> Sign In / Providers**: switch **off** "Allow new users to sign up".
4. **Project Settings -> API Keys**. You need three values:
   - Project URL (for example `https://abcd.supabase.co`)
   - The **public** key (`anon` or `publishable`). Goes into the dashboard.
   - The **secret** key (`service_role` or `secret`). Goes into GitHub secrets only. Never into `docs/`.

### 3. GitHub repository

1. Create a new repository and upload everything in this folder.
   **Public or private?** GitHub Actions is free without limit for public repositories. A private
   repository on the Free plan has a monthly allowance of minutes (2,000 as far as I know: check
   GitHub's billing page), and this bot runs about 5.5 hours per market day, which is roughly 7,000
   minutes a month. So: public repository, or a paid plan. In a public repository other people can read
   your code (not your secrets, and not your numbers: those are in Supabase).
2. **Settings -> Secrets and variables -> Actions -> New repository secret**. Add three secrets:
   `UPSTOX_ACCESS_TOKEN`, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`.
   Optional fourth secret: `GROQ_API_KEY` (free key from console.groq.com). With it the AI reads the first hour and decides
   the day trend; without it the bot uses the number rules and says so in the activity log.
   Also run `supabase/migration_003.sql` once in the SQL Editor (it adds the details the dashboard shows).
3. **Settings -> Pages**: Source = "Deploy from a branch", Branch = `main`, folder = `/docs`. Save.
4. Edit `docs/config.js`: put in your Supabase URL, the **public** key and `your-username/your-repo`.
   Commit. The dashboard appears at `https://your-username.github.io/your-repo/`.

### 4. Test the connection

**Actions -> check-connection -> Run workflow.** The log should show:
- the Nifty and India VIX keys with prices,
- the lot size and the next expiries,
- "five-minute candles from the intraday API",
- `Supabase: connected`.

If something says `NO QUOTE`, send me that log.

### 5. First real run

Do nothing: the schedule starts it around 10:00 IST (Nifty Mon/Tue, Sensex Thu/Fri, nothing on Wednesday). To start by hand: **Actions -> paper-trade -> Run workflow**.
Open the dashboard and watch the **Today** tab.

## Every day

Nothing. Look at the dashboard: **Today** (live), **History** (days and running total),
**Trades**, **Why no trades** (which rule blocks most scans), **Settings** (all numbers; they apply from the next run).

## Things to know

- **Start time.** GitHub can start a scheduled run a few minutes late. That is fine, because the bot
  reads today's candles from Upstox and does not need to be running since 09:15. The first possible
  trade is about 10:45 anyway.
- **6-hour limit.** GitHub stops a job after 6 hours. The bot stops itself at 15:15 or after 345 minutes.
- **If a run is restarted** the same day, the bot reloads today's trades from Supabase and carries on with the
  right totals. An open position at that moment is not restored.
- **Holidays.** The bot sees that the index did not trade today and exits.
- **Token expiry.** In a year the Analytics Token stops working and the run fails with an `401` message.
  Generate a new one and update the secret.
- **Scheduled workflows** can be switched off by GitHub after a long time with no repository activity,
  and the schedule can be skipped under heavy load. If a day is missing, start it by hand.
- **Supabase free projects** are paused after about a week without activity. Daily runs count as activity.
- **Sensex** is supported (BSE options). The BSE instrument file and the index name are from Upstox's
  documentation and are not yet tested on a live day. Start with Nifty only.
- The lot sizes, charges and expiry weekdays are read or estimated at run time. Check the charges in
  `bot/options_live.py` (class `Config`) against your broker's current rates.

## Files

| Path | What it is |
| --- | --- |
| `bot/options_live.py` | The bot (strategy, simulated fills, Supabase logging) |
| `.github/workflows/paper-trade.yml` | Daily run (schedule and manual button) |
| `.github/workflows/check-connection.yml` | Manual connection test |
| `supabase/schema.sql` | Database tables and access rules |
| `docs/` | The dashboard (static page for GitHub Pages) |

## Run on your own computer instead

```
pip install -r bot/requirements.txt
set UPSTOX_ACCESS_TOKEN=...        (Windows)   |   export UPSTOX_ACCESS_TOKEN=...   (Linux, macOS)
python bot/options_live.py --check
python bot/options_live.py
```
Without the Supabase variables the bot writes `live_log_<date>.txt` and `live_trades_<date>.csv` only.
