# Source of Truth - Disk Space Menu Bar

**Last Updated:** 2026-12-21

Master reference for all features and behavior. Update this file when adding or modifying functionality.

---

## What It Does

Disk Space Menu Bar is a macOS menu bar app that shows your real free disk space at a glance, using accurate APFS container data instead of the misleading `df` output.

---

## Core Features

### Menu Bar Display
- Shows available disk space in GB (e.g., "80GB"), matching Finder / System Settings
- Native SF Symbol icon changes based on severity
- Refreshes every 60 seconds
- No dock icon — runs as a pure menu bar utility

### Color-Coded Status Icons

| Free Space | Icon | Color | SF Symbol |
|---|---|---|---|
| > 30 GB | Drive | Green | `internaldrive.fill` |
| 20-30 GB | Drive | Yellow | `internaldrive.fill` |
| 10-20 GB | Warning | Orange | `exclamationmark.triangle.fill` |
| < 10 GB | Error | Red | `xmark.circle.fill` |

### Popover
Click the menu bar item to see:
- **Free space** (the figure Finder shows), total and used, with a bar and legend of what the cleanup categories take up
- **Trash card** after a cleanup (see the Trash row below), and a card when a macOS update is staged or a restart would free space
- **Clean recommended**: selects every item that is safe to remove and rebuilds itself
- **Categories**, biggest first; open one to tick items or reveal them in Finder
- **Review sheet** before anything is removed: grouped list with checkboxes, an Exclude link per recommended item (remembered), and a note naming anything that can't go to the Trash
- Footer: last scan time, Empty Trash, Rescan. Right-click the menu bar item for Rescan and Quit
- First run shows a setup screen: Downloads access (one macOS pop-up), start at login, and optional Full Disk Access

### Cleanup Watchers
Space that builds up while coding agents build apps and run simulators. Scanned by `watchers.py` on a background thread at launch and every 15 minutes (~10 s per scan). The header shows the total reclaimable and when it was last scanned. Each section lists its items with size and reason, and is hidden when empty.

| Section | Flagged when | Clicking an item |
|---|---|---|
| DerivedData | Lists **every** folder in `~/Library/Developer/Xcode/DerivedData` with its size, largest first, and the section title shows the total. Folders whose `info.plist` `LastAccessedDate` (or, without one, build-log activity) is 7+ days old, or whose `WorkspacePath` no longer exists (e.g. a removed worktree), are marked stale; only those count toward "reclaimable" and "Clean up stale…". Shared module caches (`*.noindex`, `SDKExplicitPrecompiledModules`) are listed but never stale. Projects with the same name (worktrees) show their checkout folder | Move to Trash |
| Xcode archives | Lists every `.xcarchive` in `~/Library/Developer/Xcode/Archives` (date folders and loose ones), grouped by app (bundle ID). The newest 2 per app are kept; older ones are marked "old" and count toward reclaimable / "Clean up old…". Old archives only matter for symbolicating crashes from those exact builds | Move to Trash |
| Stray build folders | Xcode `-derivedDataPath` folders (anything containing `Build/Intermediates.noindex`) and SwiftPM `.build` folders under `~/dev`, unused 7+ days | Move to Trash |
| Idle simulators | Devices not booted for 14+ days (by `device.plist` mtime) using 50+ MB. Devices whose runtime is missing ("unavailable") are always listed regardless of size or idle time, and get a **Delete N unavailable simulators…** entry that runs `xcrun simctl delete unavailable` after confirmation. Also lists installed runtimes with size, device count and last use (info only) | `simctl delete` |
| Simulator leftovers | Inside each shut-down simulator: app containers left behind by reinstalls (`Library/Caches/com.apple.containermanagerd/Dead`, which the simulator never reaps) plus its log store (`var/db/diagnostics`, `uuidtext`), when they total 500+ MB. The device, its apps and settings are kept | Move those folders to Trash (refused if the device is booted) |
| Stale worktrees | Git worktrees under `~/dev` repos idle 7+ days, or whose folder is gone | `git worktree remove` (no `--force`; branch kept). Dirty worktrees are reveal-only |
| Big caches | Any folder in `~/Library/Caches` or `~/.cache`, plus `~/.npm` and the pnpm store, over 1 GB | Move to Trash. macOS-managed caches and the pnpm store are reveal-only |
| Docker | Asks the running engine (OrbStack, Docker Desktop, Colima or Rancher Desktop) over its local socket; never starts one and never talks to a remote host. **Build cache** and **unused images from a registry** are recommended. **Unused images built on this Mac**, **stopped containers** and **volumes no container uses** are listed but never recommended. With no engine running, only the size of its disk file is shown. **Docker Desktop leftovers** (10+ MB) appear when that app is gone; `~/.docker` itself is kept because other engines share it | Removed for good through Docker's API, never with force, so anything back in use is refused. Leftovers go to the Trash. The result shows how much Docker's disk file really shrank |
| Trash | While it empties, the card shows a spinner and a bar that fills as free space comes back. After a cleanup the card shows what the app moved to the Trash and offers **Empty Trash**; the reminder stays until the Trash is emptied. Reading `~/.Trash` needs Full Disk Access, which is optional: with it the card shows the real size from 50 MB up, without it the card goes by the app's own cleanups and the footer always offers a plain Empty Trash | Empty Trash (asks first), or open it in Finder |
| Temp & swap | Always shown: `/private/tmp`, `$TMPDIR`, swap used, uptime. Becomes **Reboot recommended** at 15 GB combined, since a reboot clears all three | Info only |

Every removal asks for confirmation (with a "Reveal in Finder" option), and sections with 2+ removable items get a **Clean up all…** entry. Caches are not counted toward "reclaimable" since they're in use and refill.

The menu bar title gets a `•` when 5+ GB is reclaimable and a `↻` when a reboot is recommended.

Thresholds are constants at the top of `watchers.py` (`STALE_*_DAYS`, `KEEP_ARCHIVES_PER_APP`, `MIN_SIM_JUNK_BYTES`, `MIN_CACHE_BYTES`, `REBOOT_RECLAIM_BYTES`, `SCAN_ROOTS`) and `app/DiskSpace.swift` (scan interval, the 5 GB badge).

### Disk Space Sources
- `diskutil apfs list` for `Size (Capacity Ceiling)`, `Capacity In Use By Volumes`, and `Capacity Not Allocated` (the strict container view)
- `NSURL` resource key `NSURLVolumeAvailableCapacityForImportantUsageKey` on `/` for the "Available" figure — this matches what Finder, System Settings, and `df` show because it adds purgeable space (Time Machine local snapshots, evictable iCloud content, etc.) on top of unallocated bytes
- The menu bar title and color thresholds use the **Available** number, since that's what users see elsewhere in macOS

---

## Architecture

### Tech Stack
- **Swift/AppKit** app (`app/DiskSpace.swift`): status item, popover, web view. Built with `swiftc`
- **HTML/CSS/JS** popover (`web/`)
- **Python** scans and actions on `/usr/bin/python3`, standard library only (`backend.py`, `watchers.py`, `updater.py`)
- **LaunchAgent** for auto-start on login and crash recovery

### Files

| File | Purpose |
|---|---|
| `app/DiskSpace.swift` | The app: menu bar item, popover, bridge to the page, Trash handling |
| `web/` | The popover's page |
| `backend.py` | `scan`, `act`, `update-check`, `update-apply`; prints JSON for the app |
| `watchers.py` | Read-only cleanup scans; run directly to print a report |
| `docker_engine.py` | Docker scan and removal over the engine's local API |
| `updater.py` | Update check and apply |
| `requirements.txt` | Empty on purpose; old (rumps) copies need it to exist to update themselves |
| `com.diskspace.menubar.plist` | LaunchAgent template (filled in by `install.sh`) |
| `install.sh` | Builds `Disk Space.app` and installs the LaunchAgent (`--preview` builds a side copy) |
| `get.sh` | One-command installer: clones to `~/disk-space-menubar` and runs `install.sh` |
| `restart_service.sh` | Service restart helper |

### Key Implementation Details
- Dock icon hidden via `LSUIElement` in the bundle's Info.plist
- The page and Swift talk through `window.webkit.messageHandlers.ds` and `window.ds.receive`
- Timers: menu bar title every 60 s, scan every 15 min, update check every 6 h
- The Trash card does not depend on reading `~/.Trash`; see the Trash row above

---

## Service Management

### Install as LaunchAgent
```bash
./install.sh
```
Builds `build/Disk Space.app` (gitignored) from `app/DiskSpace.swift`. The repo path is written into the app's Info.plist (`DSRepoPath`), and the app loads `web/` and runs `backend.py` from there. `com.diskspace.menubar.plist` is a template; `install.sh` fills in the paths and installs it, then restarts the service.

`backend.py` runs as a child of the app, so macOS privacy permissions attach to `Disk Space.app`, not to Python. With the default ad-hoc signature a rebuild needs fresh grants; a `.sign-identity` file keeps them.

### Restart
```bash
./restart_service.sh
```

### Logs
- stdout: `~/Library/Logs/diskspace-output.log`
- stderr: `~/Library/Logs/diskspace-error.log`
