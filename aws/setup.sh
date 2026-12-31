#!/bin/bash
# One time setup of an Ubuntu server (AWS Mumbai).
#   bash setup.sh          install everything (does not start trading)
#   bash setup.sh --start  install the daily schedule
set -e
REPO="$HOME/options-algo"

if [ "$1" = "--start" ]; then
    grep -q '=$' <(grep -E '^(UPSTOX_ACCESS_TOKEN|SUPABASE_URL|SUPABASE_SERVICE_KEY)=' "$HOME/options-algo.env") &&
        { echo "Fill $HOME/options-algo.env first."; exit 1; }
    crontab - <<CRON
35 9 * * 1-4 bash $REPO/aws/run.sh a
35 9 * * 1-4 bash $REPO/aws/run.sh b
35 9 * * 1-4 bash $REPO/aws/run.sh c
50 9 * * 1-5 bash $REPO/aws/run.sh ticks
CRON
    echo "Schedule installed (IST):"; crontab -l
    echo "Now switch off both cron-job.org jobs, otherwise every trade is saved twice."
    exit
fi

sudo apt-get update
sudo apt-get install -y git python3-venv cron
sudo timedatectl set-timezone Asia/Kolkata
sudo systemctl restart cron
[ -d "$REPO" ] || git clone https://github.com/ap3249/options-algo.git "$REPO"
python3 -m venv "$REPO/.venv"
"$REPO/.venv/bin/pip" install -r "$REPO/bot/requirements.txt"
if [ ! -f "$HOME/options-algo.env" ]; then
    printf 'UPSTOX_ACCESS_TOKEN=\nSUPABASE_URL=\nSUPABASE_SERVICE_KEY=\nGEMINI_API_KEY=\nGROQ_API_KEY=\n' > "$HOME/options-algo.env"
    chmod 600 "$HOME/options-algo.env"
fi
echo "Done. Next: nano ~/options-algo.env, then: bash $REPO/aws/setup.sh --start"
