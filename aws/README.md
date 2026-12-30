# Running on AWS

Server: EC2, region Mumbai (ap-south-1), Ubuntu 24.04, t3.small, 30 GB disk. No inbound ports except SSH.

1. Launch the server in the AWS console and connect (EC2 Instance Connect).
2. `curl -fsSLO https://raw.githubusercontent.com/ap3249/options-algo/main/aws/setup.sh && bash setup.sh`
3. `nano ~/options-algo.env` and fill the same values as the GitHub secrets. Never commit this file.
4. Check: `cd ~/options-algo/bot && set -a && . ~/options-algo.env && set +a && ../.venv/bin/python options_live.py --check`
5. `bash ~/options-algo/aws/setup.sh --start`, then switch off the two cron-job.org jobs.
6. Add the date of the move under "Events" in CHANGELOG.md.

Logs: `~/logs/`. Ticks: `~/ticks/` (same files as on the Mac). Replay: `.venv/bin/python bot/replay.py`.

Go back to GitHub: `crontab -r` on the server and switch the cron-job.org jobs on.
