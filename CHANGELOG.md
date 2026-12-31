# Changelog

## Events

| Date | What happened |
|---|---|
| 2026-12-25 | Tick recording started (GitHub Actions) |
| 2026-12-29 | Order book (5 levels) recorded; Strategy B changed to a 20% buy zone |
| 2026-12-31 | 20:50 | - | Sideways rule removed from A and B; new Strategy C runs it alone (*_c tables, own balance), first run Mon 4 Jan |
| 2026-12-31 | 20:25 | a2fcf15 | loss_filter.py: study entry conditions of winning and losing trades (analysis only) |
| 2026-12-31 | 18:10 | 933226b | Live paper A and B: sideways breakout rule added (bot/sideways.py), first run Mon 4 Jan |
| 2026-12-31 | 17:55 | a507e54 | Sideways candidate fixed: breakout, target 6 / stop 6 / 5 minutes (test only) |
| 2026-12-31 | 17:45 | f8775ba | range_test.py --breakout (experiment only) |
| 2026-12-31 | 17:35 | a954971 | range_test.py: experimental sideways strategy on recorded ticks (live bot unchanged) |
| 2026-12-31 | 16:25 | f8bac70 | tick_speed.py: compare tick arrival gaps between days |
| 2026-12-31 | 11:00 | 2f52876 | Lab: --mix runs all settings together and shows odds per value (live bot unchanged) |
| 2026-12-31 | 10:50 | d8c9322 | Lab: --range tries box range and length mixes (live bot unchanged) |
| 2026-12-30 | Compounding balance for A and B (used from 31 Dec) |
| 2026-12-30 | Moved to AWS (Mumbai, t3.small, options-bot); first run there 31 Dec; cron-job.org jobs disabled |

Which code ran on a day: the `runs` table (`github_run_url`) links every run; on AWS it links the commit.

## Code changes (IST, newest first)

| Date | Time | Commit | Change |
|---|---|---|---|
| 2026-12-30 | 17:15 | 271affd | Fix: replay / lab ignored the zone for B runs and leaked it into A runs |
| 2026-12-30 | 17:05 | 6248e62 | Lab: saved results, only new days are run |
| 2026-12-30 | 16:55 | cfe24b9 | Lab: --grid for every target / stop / zone mix |
| 2026-12-30 | 16:45 | 2ff5d58 | Lab: many strategies on all days in one command |
| 2026-12-30 | 16:35 | 5f11df0 | Replay: same premium candles as live (variants on) |
| 2026-12-30 | 16:30 | 0c208c7 | Replay: order book fills (--depth) |
| 2026-12-30 | 14:52 | 226454d | Dashboard: show the compounding balance of A and B |
| 2026-12-30 | 14:51 | 201c582 | Start each day with the compounded paper balance |
| 2026-12-29 | 18:04 | 0ab74c9 | Replay: --sweep compares target, stop and zone choices |
| 2026-12-29 | 18:00 | e954c3b | Save the early index candles with the ticks so replay works for any day |
| 2026-12-29 | 17:29 | 0a69e3a | Strategy B: A with a 20% buy zone; add an A/B switch to the dashboard |
| 2026-12-29 | 17:07 | ebbb381 | Replay: change strategy numbers from the command line |
| 2026-12-29 | 17:05 | 0831f5a | Replay: option to skip a strike at a given minute |
| 2026-12-29 | 17:03 | 2174b43 | Show strike choices in the replay |
| 2026-12-29 | 17:00 | bd0ba90 | Add replay of the bot on recorded ticks |
| 2026-12-29 | 15:50 | 467ecd2 | Record the 5 level order book in a separate depth file |
| 2026-12-29 | 15:40 | 927cdd5 | Do not report the price feed as down before it was first started |
| 2026-12-26 | 13:20 | 8aa87b7 | Strategy B: read prices every 3 s for entries, like the backtest |
| 2026-12-26 | 13:02 | 6775f88 | Move strategy B into its own file; options_live.py back to its previous version |
| 2026-12-26 | 13:01 | 762ee27 | Add strategy B (target 3% / stop 3%) as a second paper-trade job with its own tables |
| 2026-12-26 | 11:29 | 508a31f | Recorder: print a data quality summary at the end of a run |
| 2026-12-26 | 11:00 | fea9045 | Sync script for Windows |
| 2026-12-25 | 22:17 | 6017fc3 | Gzip the daily tick files; record at least 30 strikes each side |
| 2026-12-25 | 21:53 | 09bfc3f | Recorder: cover the biggest daily move of the last 60 days from the start |
| 2026-12-25 | 21:52 | 2a57923 | Recorder: strike width from the average daily index move |
| 2026-12-25 | 21:50 | 2232b5b | Recorder: files only, no database copy |
| 2026-12-25 | 21:46 | c402908 | DB ticks: ATM +/-5 strikes |
| 2026-12-25 | 20:16 | d6f39b8 | DB ticks: ATM +/-3 strikes, every tick from 09:50 |
| 2026-12-25 | 16:46 | df07d23 | Sync script: one self-describing tick CSV per day |
| 2026-12-25 | 16:35 | 4737f35 | Script to move recorded ticks from GitHub to a local Mac |
| 2026-12-25 | 14:11 | 0cbff0f | One recorder run a day, from 09:50 |
| 2026-12-25 | 14:08 | ff10145 | Also save the previous day's candles for tradable strikes |
| 2026-12-25 | 14:06 | 4886bf5 | Ticks only in trading time, 1-minute candles otherwise |
| 2026-12-25 | 14:05 | 6e53e68 | Save every tick of tradable strikes to Supabase |
| 2026-12-25 | 13:32 | 914b9e3 | Check stop loss and target on every websocket tick |
| 2026-12-25 | 12:04 | 21a84cb | Fall back to Groq when Gemini fails; replace retired Groq model |
| 2026-12-25 | 12:01 | 119f536 | Save traded volume with every tick |
| 2026-12-25 | 11:50 | 065cd7e | Start the tick recorder from cron-job.org |
| 2026-12-25 | 11:47 | 9e3f44e | Add live tick recorder |
| 2026-12-24 | 22:58 | 87e1000 | My trades: strike by rule, automatic SL and target, movable chart lines |
| 2026-12-24 | 22:45 | 851bc1d | Add My trades: paper desk with limit, SL, target and reasons |
| 2026-12-24 | 21:47 | 32c9e36 | Read live prices from one websocket feed, save ticks for replay |
| 2026-12-24 | 21:03 | d8bb882 | Add shadow variants for box range and target/stop comparison |
| 2026-12-23 | 18:27 | a557b83 | Measure the trader's rules on every trade, add the Only-if opinion |
| 2026-12-23 | 17:37 | b824345 | Blind trade review: index and premium charts, trader opinion before the result |
| 2026-12-23 | 17:02 | 9d95dee | Link the trade review from the dashboard, keep the GitHub token in Supabase |
| 2026-12-23 | 16:58 | 26936eb | Trend every 30 min: AI and rules must agree, trade both edges when sideways |
| 2026-12-23 | 16:53 | 9da0cd5 | WIP: periodic trend reading with sideways state (untested) |
| 2026-12-23 | 16:40 | 28d793c | Add box_low entry mode and parallel target/stop comparison |
| 2026-12-23 | 14:49 | d797187 | Start the review from the page |
| 2026-12-23 | 14:35 | 93784e6 | Pick the review day with a date picker |
| 2026-12-23 | 14:34 | 5e7414c | Give the AI the charts and the strategy |
| 2026-12-23 | 14:27 | 939d928 | Retry Gemini and fall back to a second model |
| 2026-12-23 | 14:27 | 4f6cde5 | Update README.md |
| 2026-12-23 | 14:19 | 0772f6b | Show why the AI opinion is missing |
| 2026-12-23 | 14:15 | de51b3f | Add review page and optional Gemini opinion |
| 2026-12-23 | 14:10 | 93a0dff | Add post-trade review from Supabase data |
| 2026-12-23 | 10:36 | 934ec2d | Add upstox-python-sdk dependency |
| 2026-12-23 | 10:32 | 355f218 | entry price will trigger while going up only |
| 2026-12-23 | 10:32 | aa152ee | entry price will trigger while going up only |
| 2026-12-23 | 10:10 | 51ff36c | code will trade current week expiry |
| 2026-12-23 | 10:05 | 02147f7 | changed from wednesday to friday trade will not run on friday |
| 2026-12-22 | 17:41 | 0161b9b | resistance based change |
| 2026-12-22 | 16:57 | 3601a64 | 1-min candles and NIFTY support/resistance zone entry |
| 2026-12-22 | 16:41 | 7ff3fe2 | Add new parameters for option trading strategy |
| 2026-12-22 | 16:39 | 04f6245 | Relative premium fall check and zone-strength cooldown |
| 2026-12-22 | 11:33 | d955e48 | Update options_live.py |
| 2026-12-22 | 11:26 | 5c2dd51 | Update options_live.py |
| 2026-12-22 | 11:19 | 5acd89c | Update options_live.py |
| 2026-12-22 | 11:04 | ba34f79 | Update options_live.py |
| 2026-12-22 | 11:03 | 0ae05ef | Update options_live.py |
| 2026-12-22 | 10:56 | 2bb83eb | Update options_live.py |
| 2026-12-22 | 10:25 | 7312f1d | option trend fix |
| 2026-12-22 | 10:03 | 0852623 | Update config.js |
| 2026-12-22 | 09:59 | 758acb0 | config.js |
| 2026-12-22 | 09:41 | 11dbac5 | day trend lock + consolidation entry |
| 2026-12-22 | 08:19 | 97046f7 | day trend lock + consolidation entry |
| 2026-12-21 | 16:52 | 99afaf4 | 1-min confirmation, 5-day level, trend filter, chart tab |
| 2026-12-21 | 16:47 | bbd83a3 | 1-min confirmation, 5-day level, trend filter, chart tab |
| 2026-12-21 | 09:52 | 285703b | first commit |
