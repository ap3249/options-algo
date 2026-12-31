#!/bin/bash
# Run one job on the server with the latest code: run.sh a | b | c | ticks
job="$1"
REPO="${REPO_DIR:-$HOME/options-algo}"
LOGS="$HOME/logs"
TICKS="${TICKS_DIR:-$HOME/ticks}"
export TICKS_DIR="$TICKS"
mkdir -p "$LOGS" "$TICKS/raw"
exec >> "$LOGS/${job}_$(date +%F).log" 2>&1

exec 9> "$LOGS/$job.lock"
flock -n 9 || { echo "$(date '+%F %T') $job is already running"; exit 1; }

( flock 8; git -C "$REPO" pull --ff-only || echo "git pull failed, running the old code" ) 8> "$LOGS/git.lock"
commit=$(git -C "$REPO" rev-parse --short HEAD)
echo "$(date '+%F %T') start $job | code $commit | host aws"

set -a; . "$HOME/options-algo.env"; set +a
# saved in the runs table, so every trading day shows which code ran and where
export GITHUB_RUN_URL="https://github.com/ap3249/options-algo/commit/$commit#aws"
export PYTHONUNBUFFERED=1
py="$REPO/.venv/bin/python"

case "$job" in
    a|b|c)
        cd "$REPO/bot" && timeout 7h "$py" "options_live_$job.py" ;;
    ticks)
        work="$TICKS/raw/$(date +%F_%H%M)"
        mkdir -p "$work" && cd "$work" || exit 1
        # ticks stay in files only, as on GitHub: no database keys for the recorder
        env -u SUPABASE_URL -u SUPABASE_SERVICE_KEY timeout 7h "$py" "$REPO/bot/record_ticks.py"
        # the raw files are removed only after they are safely packed
        bash "$REPO/bot/sync_ticks.sh" --local "$work" && cd "$TICKS" && rm -rf "$work" ;;
    *)
        echo "usage: run.sh a|b|c|ticks"; exit 2 ;;
esac
echo "$(date '+%F %T') end $job (exit $?)"
