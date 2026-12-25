#!/bin/bash
# Download recorded tick files from GitHub to this Mac, then delete them from GitHub.
# Result: one gzipped CSV per day in ~/ticks, one tick per line.
#   bash sync_ticks.sh            sync now
#   bash sync_ticks.sh --install  also sync at every login and every 30 minutes
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
REPO="ap3249/options-algo"
DEST="${TICKS_DIR:-$HOME/ticks}"
mkdir -p "$DEST"

if [ "$1" = "--install" ]; then
    script="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"
    plist="$HOME/Library/LaunchAgents/com.options-algo.sync-ticks.plist"
    mkdir -p "$(dirname "$plist")"
    cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.options-algo.sync-ticks</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$script</string></array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>1800</integer>
  <key>StandardOutPath</key><string>$DEST/sync.log</string>
  <key>StandardErrorPath</key><string>$DEST/sync.log</string>
</dict></plist>
PLIST
    launchctl unload "$plist" 2>/dev/null
    launchctl load "$plist" && echo "Installed. Log: $DEST/sync.log"
    exit
fi

ids=$(gh api --paginate "repos/$REPO/actions/artifacts?per_page=100" \
      -q '.artifacts[] | select(.expired == false and (.name | startswith("ticks-"))) | .id') || exit 1
HEADER="date,time,symbol,side,strike,expiry,ltp,bid,ask,volume,key"

# append every run in folder $1 to the file of its day
append_days() {
    local f stamp day keys out
    set -o pipefail
    for f in "$1"/ticks_*.csv; do
        [ -e "$f" ] || continue
        stamp="${f##*/ticks_}"; stamp="${stamp%.csv}"; day="${stamp%%_*}"
        keys="$1/keys_$stamp.csv"; [ -e "$keys" ] || keys=/dev/null
        out="$DEST/ticks_$day.csv.gz"
        # build a new copy first, so a failure never leaves a half written day file
        # (gzip files can be appended: gzip -dc reads them as one file)
        { if [ -e "$out" ]; then cat "$out"; else echo "$HEADER" | gzip; fi
          awk -F, -v OFS=, -v day="$day" '
              { sub(/\r$/, "") }
              FILENAME == ARGV[1] { info[$1] = $2 OFS $3 OFS $4 OFS $5; next }
              NF >= 6 { print day, $1, ($2 in info ? info[$2] : $2 ",,,"), $3, $4, $5, $6, $2 }
          ' "$keys" "$f" | gzip
        } > "$out.tmp" && mv "$out.tmp" "$out" || return 1
    done
}

done_list="$DEST/.imported"      # artifacts already added, so a retry never adds them twice
touch "$done_list"
for id in $ids; do
    zip="$DEST/.download-$id.zip"
    # delete from GitHub only after the download is complete and extracted
    tmp="$DEST/.tmp-$id"
    if grep -qx "$id" "$done_list" || {
           gh api "repos/$REPO/actions/artifacts/$id/zip" > "$zip" && unzip -tq "$zip" >/dev/null &&
           unzip -oq "$zip" -d "$tmp" && append_days "$tmp" && echo "$id" >> "$done_list"; }; then
        gh api -X DELETE "repos/$REPO/actions/artifacts/$id" && echo "$(date '+%F %T') saved and removed artifact $id"
    else
        echo "$(date '+%F %T') failed, kept on GitHub: artifact $id"
    fi
    rm -rf "$zip" "$tmp"
done
