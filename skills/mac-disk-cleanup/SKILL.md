---
name: mac-disk-cleanup
description: Find and safely reclaim regenerable disk space on a Mac, especially a developer Mac (Xcode DerivedData, simulators and runtimes, package caches, stale build folders and venvs, worktrees, temp Chrome copies). Reports first, moves only approved items to the Trash. Also installs the Disk Space menubar app that keeps watching for this. Use when the user asks to install the disk space menubar app, or when the user says "disk is full", "free up space", "crawl for disk opportunities", "what can I clean up", or asks why free space keeps shrinking.
---

# Mac disk cleanup

Find space that rebuilds or re-downloads by itself, show a short numbered list, and move only what the user approves to the Trash.

## Rules

1. **Report first, delete nothing** until the user picks items by number. End the report with one plain question naming what you'd remove.
2. **Trash, never `rm`.** Use `clean.sh` (below), which calls `trash <path>…` (built into macOS 26+ at `/usr/bin/trash`; on older macOS use `brew install trash`, or `osascript -e 'tell application "Finder" to delete POSIX file "<path>"'`). Tool-native cleanup commands (`brew cleanup -s`, `pnpm store prune`, `npm cache clean --force`, `uv cache clean`, `xcrun simctl delete unavailable`) are fine. Say up front when something is permanent rather than Trash (`simctl delete`, `simctl runtime delete`).
3. **Never remove the only copy of something.** Photos, Messages, Notes, WhatsApp, Mail, Documents, Downloads, chat/agent session transcripts and app data are not "ephemeral" even when large. Ask whether the Mac has a backup; if not, say so.
4. **Check for live use before trashing anything shared.** Run `pgrep -fl 'xcodebuild|XCBBuildService|swift-build'` and `xcrun simctl list devices booted`. If anything is building or booted, skip SwiftPM caches, DerivedData and simulator data (or ask). For venvs and other project folders, run `lsof +D <dir>` and `grep -l <dir> ~/Library/LaunchAgents/*.plist`: a background service may be running from it (see *Your call*).
5. **Report as short bullets, 15–20 lines max**: number, what, size, how it comes back. Lead with the safe items; put "your call" items in a line or two; add **Recurring** / **Growing** lines (step 4).
6. **Measure real gains with `df`, not `du`.** APFS clones (Chrome copies) and hardlinks (pnpm `node_modules`) make `du` overstate. Note `df -h /` (or `diskutil info / | grep "Container Free"`) before and after. After trashing, report how much went to the Trash and the Trash total. Space is only freed when the Trash is emptied; don't empty it for the user.
7. **Keep searching bounded.** No `grep -r` / `find` across all of `~`, `~/Library` or `~/.claude/projects` (it thrashes a busy Mac). Use `du` on known paths, `scan.sh`, and the disk-analyzer snapshots. Run one long scan at a time, in the background.
8. **If the Disk Space menubar app is running and the user is looking at it, use its numbers** instead of rescanning, and don't restart it without asking.

## Steps

All scripts sit next to this SKILL.md, in this skill's base directory (`$SKILL` below). History lives in `~/.local/share/mac-disk-cleanup/` (`findings.tsv`, `cleaned.tsv`).

1. **Start a full scan in the background** with the [disk-analyzer CLI](https://github.com/dennislysenko/macos-disk-analyzer) (takes ~3–10 min; its snapshots are what `changes` compares):
   ```bash
   SCANS=$(sed -n 's/^output_dir *= *"\(.*\)"/\1/p' ~/.config/disk-analyzer/config.toml 2>/dev/null); SCANS=${SCANS:-$HOME/.local/share/mac-disk-cleanup/scans}; SCANS=${SCANS/#\~/$HOME}
   disk-analyzer scan ~ -q -m 1 -o "$SCANS"      # run_in_background
   ```
   If `disk-analyzer` isn't installed, offer to install it once (`curl -fsSL https://raw.githubusercontent.com/dennislysenko/macos-disk-analyzer/main/install.sh | sh`) and skip this step if they decline. Each snapshot has a `disk_usage.txt` per folder (e.g. `$SCANS/<date>/Library/disk_usage.txt`): read those for breakdowns instead of running `du` again.
2. **Run the quick scanner** (read-only, ~1 min; also appends to `findings.tsv`):
   ```bash
   bash "$SKILL/scan.sh"            # options: --dev-root ~/code --idle-days 30 --no-log
   ```
   Each line is `GB|category|path|note`. The first two lines show free space, Trash, swap, live builds and booted simulators.
3. **Check what keeps coming back and what grew:**
   ```bash
   bash "$SKILL/recurring.sh"                       # categories cleaned before that are back
   disk-analyzer changes --days 7 -o "$SCANS"      # after the background scan finishes
   ```
4. **Report** (rule 5): the safe items ranked by size, then at most two extra lines: **Recurring** (category, how often, GB each time, likely cause from *Recurring culprits*) and **Growing** (top 1–3 folders from `changes` not already in the list, with what they are). If a sudden drop is mostly swap, say a restart is the fix. Ask which numbers to remove.
5. **On approval:** re-run the live-use check (rule 4), then move each group with
   ```bash
   bash "$SKILL/clean.sh" <Category> <path>...      # trashes and records in cleaned.tsv
   ```
   using the scan.sh category name, so `recurring.sh` can track it. For simulator leftovers, recreate the emptied `…/com.apple.containermanagerd/Dead` folder (`mkdir -p`). For worktrees, `git -C <repo> worktree prune` afterwards (the branch stays). Never `git worktree remove --force` a worktree with uncommitted changes.
6. **Report:** what went, total size, Trash size, free space before/after (`df`).

## Recurring culprits (what to say when something keeps coming back)

- **Swap** above ~10 GB: many agents/simulators/apps at once. Free space can swing 10–20 GB with it; only a restart clears it. Compare free space at similar uptimes.
- **ChromeClones**: an automation tool (Playwright, Puppeteer, Claude in Chrome) is killing Chrome instead of closing it. They are APFS clones, so they cost little real space (see *Gotchas*).
- **DerivedData** for the same project: parallel worktrees or agents each get their own DerivedData; trash ones whose worktree is gone.
- **SimLeftovers**: frequent reinstalls on the same simulator; `xcrun simctl erase <udid>` when it's not in use (keeps the UDID, unlike `delete`).
- **XcodeExportTemp**: archive exports/uploads; harmless to clear after each release.
- **Simulator runtime downloads** (~8 GB each): installing a new Xcode/iOS runtime while old ones stay.
- **Staged macOS update** (~15–20 GB that du can't see): a downloaded-but-not-installed update grows the Preboot, System and Recovery volumes. When a drop doesn't show up in folder sizes, compare `diskutil apfs list` "Capacity Consumed" per volume and check `softwareupdate --list`. Fix: install the update and restart, which also clears swap (54 → 17 → 63 GiB in one real case).

## What is safe (regenerates)

- **DerivedData** `~/Library/Developer/Xcode/DerivedData/<Project>-<hash>`: rebuilt on next build. ORPHAN ones (project path gone) are free wins. `ModuleCache.noindex` / `SDKExplicitPrecompiledModules` are shared: safe, but every app's next build is slower once.
- **Device install deltas** `~/Library/Containers/com.apple.CoreDevice.CoreDeviceService/Data/Library/Caches/AppInstallationBinaryDeltas`: next device install is a full copy.
- **iOS DeviceSupport** for OS versions no device runs anymore. The current device's folder comes back on next plug-in, so if they develop on device soon, it's not worth removing.
- **Xcode export temp** `$(getconf DARWIN_USER_TEMP_DIR)XcodeDistPipeline.*`.
- **Simulator leftovers** inside each non-booted device: `data/Library/Caches/com.apple.containermanagerd/Dead`, `data/var/db/diagnostics`, `data/var/db/uuidtext`. Installed apps stay. Also `xcrun simctl delete unavailable` (devices whose runtime is gone).
- **Package caches**: SwiftPM, CocoaPods, Homebrew, npm, Yarn (`~/.yarn/berry/cache`), pip, uv, bun, Gradle, Playwright browser downloads (`~/Library/Caches/ms-playwright`). Use each tool's own clean command; `pnpm store prune`, never trash the pnpm store directly.
- **Build output in idle projects** (> 30 days): `node_modules`, `.next`, `.build`, `Pods`, `.gradle`, `.dart_tool`. `.next` is a build cache: safe even in active projects when no dev server is running. pnpm `node_modules` are mostly hardlinks into the store, so real gain is less than `du` says.
- **Old toolchain versions** not set as default: `~/.nvm/versions/node/*` (check `~/.nvm/alias/default`), extra rubies in `~/.rvm/rubies`, extra Flutter SDKs in `~/fvm/versions`.

## Your call (ask, explain trade-off)

- **Python venvs** (`.venv`, `venv`, `.venv-*`): rebuildable only if a lockfile/requirements file pins versions. If none: `<venv>/bin/pip freeze > requirements-<name>.txt` first. If a LaunchAgent with KeepAlive runs from it, `launchctl bootout gui/$(id -u)/<label>` first (keep the plist), or launchd will relaunch a missing Python in a loop. Offer to write the rebuild + re-enable commands into the project's CLAUDE.md.
- **Simulator runtimes** (`xcrun simctl runtime list -j`: `lastUsedAt`, plus how many devices use each). Ask why an old one is kept: often it's the only OS where an app works (OS-specific bugs) or the oldest supported iOS. Delete with `xcrun simctl runtime delete <id>` (permanent; re-download with `xcodebuild -downloadPlatform iOS -buildVersion <build>`; a bare `-downloadPlatform iOS` can also pull a ~8 GB device-specific runtime, e.g. `iOS-27-2-iPhone19-4` for iPhone Duo, plus an auto-created simulator for it). A runtime whose identifier ends in a device name only serves that one device: report it separately. Afterwards run `xcrun simctl delete unavailable` and tell the user agents need new simulators (old UDIDs stop working).
- **Idle simulators**: name differs from its device type = someone's QA simulator; ask. `erase` keeps the UDID, `delete` doesn't.
- **Xcode archives**: hold dSYMs. Older builds of the same version are usually safe; the only archive of a shipped version is not, unless the crash reporter already has its dSYMs.
- **Git worktrees**: only clean ones whose branch is merged or pushed. Show branch, size, uncommitted-file count.
- **Browsers the user stopped using**: app + `~/Library/Application Support/<Browser>` + caches; export bookmarks/passwords first.
- **Playwright MCP profiles** `~/Library/Caches/ms-playwright-mcp/mcp-chrome-*`: hold the automation browser's logins.
- **ML model caches** (`~/.cache/torch`, `~/.cache/huggingface`, Ollama): re-download is slow; check recent use.
- **Universal Clipboard archives** `~/Library/Group Containers/group.com.apple.coreservices.useractivityd/shared-pasteboard/archives/*`: full copies of big folders copied in Finder with Handoff on (survive restart). `aa list -i <file> | head` shows what's inside. Can be the only copy (e.g. a camera card): ask before trashing.

## Not levers (say so, don't propose)

- **Photos** with iCloud Photos "Optimize Mac Storage": originals aren't local (`originals/` is tiny); the library is previews Photos manages. Only moving the library to an external drive frees it.
- **Messages** with Messages in iCloud: deleting attachments deletes them on every device.
- **Agent/chat transcripts** (`~/.claude/projects`, etc.).
- When the regenerable items run out short of the user's target, say the target isn't realistic without moving personal data to an external drive.

## Install the Disk Space menubar app (optional, offer once)

[disk-space-menubar](https://github.com/dennislysenko/disk-space-menubar) shows free space in the menu bar and lists the same reclaimable items, moving items to the Trash only after a confirm. Offer it after a cleanup, or install when the user asks. Needs Python 3 and Xcode Command Line Tools (`xcode-select --install`, for `swiftc`).

```bash
git clone https://github.com/dennislysenko/disk-space-menubar.git ~/disk-space-menubar
cd ~/disk-space-menubar
python3 -m venv venv && venv/bin/pip install -r requirements.txt
./install.sh          # builds "build/Disk Space.app", installs a LaunchAgent, starts it at login
```

- Check it's running: a disk icon with free GB appears in the menu bar; logs are in `~/Library/Logs/diskspace-output.log`.
- To show the Trash size, grant Full Disk Access to the app (not Python): System Settings › Privacy & Security › Full Disk Access › **+** › `~/disk-space-menubar/build/Disk Space.app` (`open "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"`). Re-running `install.sh` needs the grant again.
- Restart after changes: `./restart_service.sh`. Uninstall: `launchctl bootout gui/$(id -u)/com.diskspace.menubar`, then `trash ~/Library/LaunchAgents/com.diskspace.menubar.plist ~/disk-space-menubar`.

## Gotchas

- **Chrome code-sign clones** (`<var/folders>/X/com.google.Chrome.code_sign_clone/*`) show ~1.4 GB each in `du` but are APFS clones of Chrome.app: trashing 8 of them (11.7 GB by `du`) freed ~0.5 GB. Rank them last; don't promise their `du` size.
- Finder hides dot-named items (`.venv`, `.next`) in the Trash too: ⌘⇧. shows them.
- `du` on `/System/Volumes/Update` double-counts during macOS update prep.
- `xcrun simctl runtime list` can show stuck "Deleting" ghost entries; don't count them twice.
- `~/.Trash` needs Full Disk Access for the terminal app to measure it.
- APFS frees space a minute or two after the Trash is emptied.
- `/private/tmp` (including agent scratchpads) is wiped on restart: make sure anything worth keeping was saved first.
