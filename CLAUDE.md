# Disk Space Menu Bar - Agent Guide

## Project Overview
macOS menu bar app showing free disk space with a color-coded icon, and a popover that lists what can be cleaned up (stale DerivedData, old Xcode archives, idle simulators and their leftovers, stale worktrees, stray build folders, big caches, old downloads, temp/swap growth, a staged macOS update) and moves what the user picks to the Trash. Runs as a LaunchAgent.

## Tech Stack
- Swift/AppKit app (`NSStatusItem` + `NSPopover` + `WKWebView`), built with `swiftc`, no Xcode project
- Popover UI in plain HTML/CSS/JS (`web/`)
- Scans and actions in Python on `/usr/bin/python3` (system Python 3.9, standard library only, no venv)
- No database, no config files; the only network call is the update check to GitHub

## Key Files
- `app/DiskSpace.swift` — the app: menu bar item, popover, bridge to the page, timers, Trash handling
- `web/index.html`, `web/app.js`, `web/style.css`, `web/icons.js` — the popover
- `backend.py` — `scan`, `act`, `update-check`, `update-apply`; prints JSON
- `watchers.py` — read-only cleanup scans; `python3 watchers.py` prints a report
- `docker_engine.py` — Docker scan and removal over the engine's local socket; never starts an engine, never uses force. Only `stat()` files in other apps' Group Containers: listing them is blocked by macOS
- `docker_engine.py` — Docker scan and removal over the engine's local socket; never starts an engine, never uses force. Only `stat()` files in other apps' Group Containers: listing them is blocked by macOS
- `updater.py` — update check and apply (every push to `main` is a release)
- `install.sh` — builds `build/Disk Space.app`, signs it, installs the LaunchAgent; `--preview` builds a side copy
- `get.sh` — the one-command installer from the README
- `com.diskspace.menubar.plist` — LaunchAgent template filled in by `install.sh`
- `requirements.txt` — empty on purpose; copies of the old rumps version need it to exist to update themselves
- `docs/SOT.md` — source of truth for features and thresholds

## Architecture Notes
- The page talks to Swift with `window.webkit.messageHandlers.ds.postMessage({cmd, ...})`; Swift answers with `window.ds.receive(json)`
- `backend.py` runs as a child of the app, so macOS privacy grants attach to Disk Space.app, not to Python
- The app reads `web/` and `backend.py` from the repo folder (`DSRepoPath` in Info.plist), so most changes need only a restart; changes under `app/` need `install.sh`
- The Trash card must not depend on reading `~/.Trash`: that needs Full Disk Access, which macOS 27.3 hides behind a "Bypass System Protections" flow. Without it the card goes by what the app itself moved to the Trash
- Full Disk Access is detected by listing `~/.Trash` (reading TCC.db fails on macOS 27). Grants are tied to the code signature: use `.sign-identity` so rebuilds keep them
- Items go to the Trash with `/usr/bin/trash`; simulators and runtimes are removed with `simctl` and are flagged as permanent in the review sheet
- Free space uses the same "available" figure as Finder (includes purgeable space)
- User state lives in UserDefaults (`com.diskspace.menubar`): `onboarded`, `downloadsAllowed`, `excluded`, `lastCleanup`

## Thresholds (menu bar icon)
| Free GB | Color |
|---------|-------|
| > 30 | Green |
| 20-30 | Yellow |
| 10-20 | Orange |
| < 10 | Red |

## Development
```bash
./install.sh --preview        # build and open a second copy; leaves the installed app alone
./install.sh                  # build, install the login agent, restart
./restart_service.sh          # restart the installed app
/usr/bin/python3 backend.py scan | head -c 600
tail -f ~/Library/Logs/diskspace-error.log
```
