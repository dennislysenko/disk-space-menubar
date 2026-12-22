# Disk Space Menu Bar

Your Mac's free space in the menu bar, and one click to clear the junk that fills a developer's disk.

## Install

Paste this into Terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/dennislysenko/disk-space-menubar/main/get.sh | bash
```

Then click the drive icon that appears in your menu bar. That's it.

![The Disk Space popover: what's using space, a cleanup of 37 GB, and the result after emptying the Trash](docs/screenshot.png)

<sub>Screenshot uses demo data.</sub>

Needs macOS 12 or later and Apple's Command Line Tools; if they're missing, the script opens Apple's installer and asks you to run the command again. Nothing else gets installed. The source goes to `~/disk-space-menubar`, and the app is one small Swift program whose scans run on the Python that comes with macOS.

Prefer to look before you run? It's the same thing by hand:

```bash
git clone https://github.com/dennislysenko/disk-space-menubar.git ~/disk-space-menubar
~/disk-space-menubar/install.sh
```

## What you get

**In the menu bar:** a drive icon and your free space, refreshed every minute. The icon is green above 30 GB, yellow at 20–30, orange at 10–20 and red under 10. A `•` appears when 5 GB or more is worth cleaning.

**Click it** for a breakdown of what's taking space and what you can get back:

- **DerivedData**, Xcode archives and stray build folders
- **Simulators and runtimes** you haven't used, and leftovers inside the ones you have
- **Big caches** (SwiftPM, npm, Homebrew, Playwright and the rest)
- **Docker** build cache, unused images, stopped containers and volumes nobody uses. Tested on OrbStack only so far; Docker Desktop, Colima and Rancher Desktop use the same code but haven't been tried yet
- **Stale git worktrees**, with a warning when one has work that isn't on GitHub
- **Downloads** you've already unpacked or haven't opened in a long time
- **A downloaded macOS update** waiting to install, which can hold 15–20 GB that folder sizes don't show
- **Xcode components for other Xcode versions**, with a pointer to where Xcode lets you remove them

**Clean recommended** picks the items that are safe to remove and rebuild themselves. You see the full list first and can untick anything, or exclude an item so it's never suggested again.

**Nothing is deleted without you.** Files go to the Trash, so you can put them back. The few things that can't go to the Trash (simulators and runtimes, removed through Xcode's own tools, and anything inside Docker) are named before you confirm. After a cleanup the app reminds you to empty the Trash, since the space only comes back then, and can empty it for you.

## Permissions

The first time it runs, macOS asks whether Disk Space may look in your Downloads folder. Say yes or no; everything else works either way.

It does not need Full Disk Access. If you grant it anyway, the app can also show how much is in your Trash from things you deleted yourself.

Everything stays on your Mac. The app reads sizes and dates, and the only network request is the update check to GitHub.

## Updates

Every push to `main` is a release. Every 6 hours the app checks GitHub, and when there's something new an **Install Update** bar appears. Clicking it pulls the changes and restarts. A copy on another branch or with local changes is left alone.

## Uninstall

```bash
launchctl bootout gui/$(id -u)/com.diskspace.menubar
```

Then move `~/Library/LaunchAgents/com.diskspace.menubar.plist` and `~/disk-space-menubar` to the Trash.

## For developers

- `app/DiskSpace.swift`: the menu bar item and popover (a web view).
- `web/`: the popover's HTML, CSS and JavaScript.
- `backend.py`, `watchers.py`, `docker_engine.py`, `updater.py`: scans, cleanup actions and updates, on `/usr/bin/python3` with no dependencies.
- `./install.sh` builds `build/Disk Space.app` and installs the login agent. `./install.sh --preview` builds a second copy to try changes without touching the installed one.
- `./restart_service.sh` restarts it. Logs are in `~/Library/Logs/diskspace-output.log` and `diskspace-error.log`.
- macOS ties privacy permissions to the app's signature. With the default ad-hoc signature, each rebuild asks again. To keep them, put a code-signing identity from `security find-identity -v -p codesigning` in a `.sign-identity` file next to `install.sh`.

## Claude Code skill

This repo is also a Claude Code plugin with a `mac-disk-cleanup` skill. It crawls a Mac for space that rebuilds by itself (DerivedData, simulator leftovers, temp Chrome copies, package caches, stale `node_modules`, worktrees), lists it in a few lines, moves only what you approve to the Trash, and can install this menu bar app for you.

In Claude Code (terminal or the desktop app):

```
/plugin install mac-disk-cleanup --marketplace dennislysenko/disk-space-menubar
```

On older Claude Code versions, add the marketplace first:

```
/plugin marketplace add dennislysenko/disk-space-menubar
/plugin install mac-disk-cleanup@disk-space-menubar
```

Then ask "free up disk space" or run `/mac-disk-cleanup`.

## License

MIT
