#!/bin/bash
# Build "Disk Space.app" (a small launcher around disk_space.py) and install the
# LaunchAgent that starts it at login. Re-run after changing launcher/ or moving the repo.
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
APP="$REPO/build/Disk Space.app"
LABEL="com.diskspace.menubar"
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"

echo "Building $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
swiftc -O -o "$APP/Contents/MacOS/DiskSpace" "$REPO/launcher/main.swift"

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

sed -e "s|__APP__|$APP/Contents/MacOS/DiskSpace|" -e "s|__REPO__|$REPO|" -e "s|__HOME__|$HOME|g" \
    "$REPO/$LABEL.plist" > "$AGENT"
echo "Installed $AGENT"

"$REPO/restart_service.sh"
echo ""
echo "To show Trash size: System Settings > Privacy & Security > Full Disk Access > +"
echo "  and add: $APP"
