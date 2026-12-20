#!/bin/bash
# Build "Disk Space.app" (app/DiskSpace.swift: menu bar item + web popover from web/,
# scans via backend.py on the system Python) and install the LaunchAgent that starts it
# at login. Re-run after changing app/ or moving the repo.
#
#   ./install.sh            build, install the login agent, restart
#   ./install.sh --preview  build a copy to build/preview/ and open it, leaving the
#                           installed app and login agent alone
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.diskspace.menubar"
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"
PREVIEW=0
[ "${1:-}" = "--preview" ] && PREVIEW=1
if [ $PREVIEW = 1 ]; then APP="$REPO/build/preview/Disk Space.app"; else APP="$REPO/build/Disk Space.app"; fi

echo "Building $APP"
mkdir -p "$APP/Contents/MacOS"
swiftc -O -o "$APP/Contents/MacOS/DiskSpace" "$REPO/app/DiskSpace.swift"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>$LABEL</string>
    <key>CFBundleName</key><string>Disk Space</string>
    <key>CFBundleExecutable</key><string>DiskSpace</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>1.0</string>
    <key>LSUIElement</key><true/>
    <key>NSAppleEventsUsageDescription</key><string>Disk Space asks Finder to empty the Trash when you click Empty Trash.</string>
    <key>DSRepoPath</key><string>$REPO</string>
</dict>
</plist>
PLIST

# macOS ties privacy grants (Full Disk Access, Downloads) to the app's signature. An ad-hoc
# signature changes on every build, so each rebuild asks again. A real signing identity keeps
# grants across rebuilds: put its name in .sign-identity (gitignored) or DISK_SPACE_SIGN_IDENTITY,
# e.g. "Apple Development: Jane Doe (AB12CD34EF)" from `security find-identity -v -p codesigning`.
IDENTITY="${DISK_SPACE_SIGN_IDENTITY:-}"
[ -z "$IDENTITY" ] && [ -f "$REPO/.sign-identity" ] && IDENTITY="$(head -n1 "$REPO/.sign-identity")"
if [ -n "$IDENTITY" ] && security find-identity -v -p codesigning | grep -qF "\"$IDENTITY\""; then
    codesign --force --sign "$IDENTITY" "$APP"
    echo "Signed with $IDENTITY"
else
    [ -n "$IDENTITY" ] && echo "Signing identity not found in this keychain: $IDENTITY (using ad-hoc)"
    codesign --force --sign - "$APP"
    echo "Signed ad-hoc: macOS will ask for permissions again after each rebuild"
fi

if [ $PREVIEW = 1 ]; then
    pkill -f "build/preview/Disk Space.app" 2>/dev/null || true
    open "$APP"
    echo "Opened the preview. Quit it from Activity Monitor or: pkill -f 'build/preview/Disk Space.app'"
    exit 0
fi

sed -e "s|__APP__|$APP/Contents/MacOS/DiskSpace|" -e "s|__REPO__|$REPO|" -e "s|__HOME__|$HOME|g" \
    "$REPO/$LABEL.plist" > "$AGENT"
echo "Installed $AGENT"

"$REPO/restart_service.sh"
echo ""
