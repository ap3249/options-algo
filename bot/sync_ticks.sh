#!/bin/bash
# Download recorded tick files from GitHub to this Mac, then delete them from GitHub.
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
for id in $ids; do
    zip="$DEST/.download-$id.zip"
    # delete from GitHub only after the download is complete and extracted
    if gh api "repos/$REPO/actions/artifacts/$id/zip" > "$zip" && unzip -tq "$zip" >/dev/null && unzip -oq "$zip" -d "$DEST"; then
        gh api -X DELETE "repos/$REPO/actions/artifacts/$id" && echo "$(date '+%F %T') saved and removed artifact $id"
    else
        echo "$(date '+%F %T') failed, kept on GitHub: artifact $id"
    fi
    rm -f "$zip"
done
