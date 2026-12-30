#!/bin/bash
# Copy the tick files from the AWS server to ~/ticks on this Mac. Nothing is deleted on either side.
#   bash aws/pull_ticks.sh <server IP>     first time: the IP is remembered
#   bash aws/pull_ticks.sh                 afterwards
saved="$HOME/.options-aws-host"
[ -n "$1" ] && echo "$1" > "$saved"
host=$(cat "$saved" 2>/dev/null)
[ -n "$host" ] || { echo "usage: bash aws/pull_ticks.sh <server IP>"; exit 1; }
mkdir -p "$HOME/ticks"
rsync -av --partial --exclude 'raw/' -e "ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15" \
    "ubuntu@$host:ticks/" "$HOME/ticks/" ||
    echo "Failed. If it timed out, your internet IP has probably changed: update the SSH rule in the AWS security group."
