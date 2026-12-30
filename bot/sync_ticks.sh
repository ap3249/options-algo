#!/bin/bash
# Download recorded tick files from GitHub to this Mac, then delete them from GitHub.
# Result in ~/ticks, per day: ticks_<day>.csv.gz (one tick per line) and
# depth_<day>.csv.gz (the 5 level order book at each option tick), and candles_<day>.csv
# (index candles before recording starts).
#   bash sync_ticks.sh            sync now
#   bash sync_ticks.sh --install  also sync at every login and every 30 minutes
#   bash sync_ticks.sh --local DIR  no GitHub: pack the recorder files in DIR into the day files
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

HEADER="date,time,symbol,side,strike,expiry,ltp,bid,ask,volume,key"
DEPTH_HEADER="date,time,symbol,side,strike,expiry,bid1,bid_qty1,ask1,ask_qty1,bid2,bid_qty2,ask2,ask_qty2,bid3,bid_qty3,ask3,ask_qty3,bid4,bid_qty4,ask4,ask_qty4,bid5,bid_qty5,ask5,ask_qty5,key"

# append every run in folder $1 to the file of its day
append_days() {
    local f name kind stamp day keys out header fields
    set -o pipefail
    for f in "$1"/candles_*.csv; do                  # one small file per day
        [ -s "$f" ] || continue
        name="${f##*/}"; stamp="${name#*_}"
        cp "$f" "$DEST/candles_${stamp%%_*}.csv" || return 1
    done
    for f in "$1"/ticks_*.csv "$1"/depth_*.csv; do
        [ -e "$f" ] || continue
        name="${f##*/}"; kind="${name%%_*}"; stamp="${name#*_}"; stamp="${stamp%.csv}"; day="${stamp%%_*}"
        if [ "$kind" = depth ]; then header="$DEPTH_HEADER"; fields=22; else header="$HEADER"; fields=6; fi
        keys="$1/keys_$stamp.csv"; [ -e "$keys" ] || keys=/dev/null
        out="$DEST/${kind}_$day.csv.gz"
        # build a new copy first, so a failure never leaves a half written day file
        # (gzip files can be appended: gzip -dc reads them as one file)
        { if [ -e "$out" ]; then cat "$out"; else echo "$header" | gzip; fi
          awk -F, -v OFS=, -v day="$day" -v fields="$fields" '
              { sub(/\r$/, "") }
              FILENAME == ARGV[1] { info[$1] = $2 OFS $3 OFS $4 OFS $5; next }
              NF >= fields { rest = $3; for (i = 4; i <= fields; i++) rest = rest OFS $i
                             print day, $1, ($2 in info ? info[$2] : $2 ",,,"), rest, $2 }
          ' "$keys" "$f" | gzip
        } > "$out.tmp" && mv "$out.tmp" "$out" || return 1
    done
}

if [ "$1" = "--local" ]; then     # pack the raw files of folder $2 (used on the AWS server)
    append_days "$2"; exit
fi

ids=$(gh api --paginate "repos/$REPO/actions/artifacts?per_page=100" \
      -q '.artifacts[] | select(.expired == false and (.name | test("^(ticks|depth|candles)-"))) | .id') || exit 1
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
