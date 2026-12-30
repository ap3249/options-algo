#!/bin/bash
# Copy the tick files from the AWS server to ~/ticks on this Mac. Nothing is deleted on either side.
#   bash aws/pull_ticks.sh <server IP>     first time: the IP is remembered
#   bash aws/pull_ticks.sh                 pull now
#   bash aws/pull_ticks.sh --install       pull automatically every hour while the Mac is on
#   bash aws/pull_ticks.sh --uninstall     stop the automatic pull
saved="$HOME/.options-aws-host"
okfile="$HOME/.options-aws-last-ok"
label="com.options-algo.pull-ticks"
plist="$HOME/Library/LaunchAgents/$label.plist"
self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"

case "$1" in
    --install)
        [ -s "$saved" ] || { echo "Run once with the server IP first: bash aws/pull_ticks.sh <server IP>"; exit 1; }
        mkdir -p "$HOME/Library/LaunchAgents" "$HOME/ticks"
        [ -f "$okfile" ] || touch "$okfile"
        cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
    <key>Label</key><string>$label</string>
    <key>ProgramArguments</key><array><string>/bin/bash</string><string>$self</string></array>
    <key>StartInterval</key><integer>3600</integer>
    <key>RunAtLoad</key><true/>
    <key>StandardOutPath</key><string>$HOME/ticks/pull.log</string>
    <key>StandardErrorPath</key><string>$HOME/ticks/pull.log</string>
</dict></plist>
PLIST
        launchctl unload "$plist" 2>/dev/null
        launchctl load "$plist" && echo "Installed. Log: $HOME/ticks/pull.log"
        exit ;;
    --uninstall)
        launchctl unload "$plist" 2>/dev/null
        rm -f "$plist" && echo "Removed."
        exit ;;
esac

[ -n "$1" ] && echo "$1" > "$saved"
host=$(cat "$saved" 2>/dev/null)
[ -n "$host" ] || { echo "usage: bash aws/pull_ticks.sh <server IP>"; exit 1; }
mkdir -p "$HOME/ticks"
date '+%F %T pull'
if rsync -av --partial --exclude 'raw/' -e "ssh -o StrictHostKeyChecking=accept-new -o BatchMode=yes -o ConnectTimeout=15" \
    "ubuntu@$host:ticks/" "$HOME/ticks/"; then
    touch "$okfile"
else
    echo "Failed. If it timed out, your internet IP has probably changed: update the SSH rule in the AWS security group."
    # tell the user only when nothing has come through for two days
    if [ -f "$okfile" ] && [ -n "$(find "$okfile" -mtime +1)" ] && command -v osascript >/dev/null; then
        osascript -e 'display notification "No ticks pulled for 2 days. Check the AWS SSH rule." with title "Options ticks"'
    fi
    exit 1
fi
