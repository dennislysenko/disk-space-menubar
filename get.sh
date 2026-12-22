#!/bin/bash
# One-command install for Disk Space:
#   curl -fsSL https://raw.githubusercontent.com/dennislysenko/disk-space-menubar/main/get.sh | bash
# Downloads the app's source to ~/disk-space-menubar (or $DISK_SPACE_DIR), builds it and starts it.
set -euo pipefail

DIR="${DISK_SPACE_DIR:-$HOME/disk-space-menubar}"
URL="https://github.com/dennislysenko/disk-space-menubar.git"

if ! xcode-select -p >/dev/null 2>&1 || ! command -v swiftc >/dev/null 2>&1; then
    echo "Disk Space needs Apple's Command Line Tools to build (a free download from Apple)."
    echo "A window should open now. Click Install, wait for it to finish, then run this command again."
    xcode-select --install 2>/dev/null || true
    exit 1
fi

if [ -d "$DIR/.git" ]; then
    echo "Updating $DIR"
    git -C "$DIR" pull --ff-only
elif [ -e "$DIR" ]; then
    echo "$DIR already exists and isn't a copy of Disk Space. Move it, or set DISK_SPACE_DIR to another folder."
    exit 1
else
    echo "Downloading to $DIR"
    git clone --depth 50 "$URL" "$DIR"
fi

"$DIR/install.sh"
echo "Done. Look for the drive icon and a number like \"68GB\" in your menu bar, and click it."
