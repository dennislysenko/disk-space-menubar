#!/usr/bin/env python3
"""Disk Space Menu Bar - shows free disk space with color-coded SF Symbols."""

import os
import subprocess
import threading
import time
import rumps
from AppKit import (
    NSBundle, NSImage, NSImageSymbolConfiguration, NSColor,
    NSButton, NSButtonTypeSwitch, NSFont, NSView, NSMakeRect,
)
from Foundation import NSURL, NSFileManager, NSObject
import objc

import updater
import watchers

# The cleanup scan walks ~/dev and runs du, so it runs off the main thread
SCAN_INTERVAL_SECONDS = 15 * 60
# How often to ask GitHub whether main has new commits
UPDATE_CHECK_SECONDS = 6 * 3600
# Title gets a "•" once this much is reclaimable, and "↻" when a reboot would help
CLEANABLE_BADGE_BYTES = 5_000_000_000
# The Trash row shows once it holds this much (it counts toward the "•" badge too)
TRASH_SHOW_BYTES = 100_000_000

# Matches what Finder / System Settings report (includes purgeable space:
# snapshots, evictable iCloud files, caches, etc.)
NSURLVolumeAvailableCapacityForImportantUsageKey = "NSURLVolumeAvailableCapacityForImportantUsageKey"

# Hide dock icon
bundle = NSBundle.mainBundle()
info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
if info:
    info['LSUIElement'] = '1'


# Apple switched all user-facing storage figures to decimal in OS X 10.6, so
# Finder/System Settings/`df -H`/diskutil all report decimal GB. Using 1024^3
# (GiB) here would show ~86 where macOS shows ~92.
BYTES_PER_GB = 1_000_000_000


def get_available_gb():
    """Available space as macOS reports it (unallocated + purgeable), in GB."""
    url = NSURL.fileURLWithPath_('/')
    ok, val, _ = url.getResourceValue_forKey_error_(
        None, NSURLVolumeAvailableCapacityForImportantUsageKey, None
    )
    if not ok or val is None:
        return None
    return int(val) / BYTES_PER_GB


def get_disk_info():
    """Get disk space info in GB. Returns (total, used, unallocated, available) or None.

    - total/used/unallocated come from `diskutil apfs list` (strict container view)
    - available comes from the same Foundation API Finder/System Settings use,
      which adds purgeable space (snapshots, caches) on top of unallocated.
    """
    result = subprocess.run(
        ['diskutil', 'apfs', 'list'],
        capture_output=True, text=True
    )
    total = used = unallocated = None
    for line in result.stdout.splitlines():
        if 'Size (Capacity Ceiling)' in line:
            parts = line.split()
            total = int(parts[parts.index('B') - 1]) / BYTES_PER_GB
        elif 'Capacity In Use By Volumes' in line:
            parts = line.split()
            used = int(parts[parts.index('B') - 1]) / BYTES_PER_GB
        elif 'Capacity Not Allocated' in line:
            parts = line.split()
            unallocated = int(parts[parts.index('B') - 1]) / BYTES_PER_GB
        if all(v is not None for v in (total, used, unallocated)):
            break
    if total is None or used is None or unallocated is None:
        return None
    available = get_available_gb()
    if available is None:
        available = unallocated
    return total, used, unallocated, available


def status_config(gb):
    """Return (sf_symbol_name, NSColor) based on free space."""
    if gb > 30:
        return "internaldrive.fill", NSColor.systemGreenColor()
    elif gb > 20:
        return "internaldrive.fill", NSColor.systemYellowColor()
    elif gb > 10:
        return "exclamationmark.triangle.fill", NSColor.systemOrangeColor()
    else:
        return "xmark.circle.fill", NSColor.systemRedColor()


def create_tinted_icon(symbol_name, color):
    """Create a colored SF Symbol NSImage using native symbol configuration."""
    symbol = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol_name, None)
    if symbol is None:
        return None
    config = NSImageSymbolConfiguration.configurationWithHierarchicalColor_(color)
    tinted = symbol.imageWithSymbolConfiguration_(config)
    tinted.setTemplate_(False)
    return tinted


def fmt_size(num_bytes):
    if num_bytes >= BYTES_PER_GB:
        return f"{num_bytes / BYTES_PER_GB:.1f} GB"
    return f"{num_bytes / 1_000_000:.0f} MB"


def fmt_age(seconds):
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds / 60:.0f} min ago"
    return f"{seconds / 3600:.0f} h ago"


def move_to_trash(path):
    """Move to the Trash (recoverable with Put Back), not a permanent delete."""
    ok, _, err = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
        NSURL.fileURLWithPath_(path), None, None
    )
    return ok, (err.localizedDescription() if err else '')


def _simulator_booted(udid):
    r = subprocess.run(['xcrun', 'simctl', 'list', 'devices'], capture_output=True, text=True)
    return f"({udid}) (Booted)" in r.stdout


def erase_simulator(item):
    """Wipe a simulator's apps and data but keep the device and its UDID."""
    if _simulator_booted(item.extra['udid']):
        return False, "That simulator is running now. Shut it down first."
    r = subprocess.run(['xcrun', 'simctl', 'erase', item.extra['udid']], capture_output=True, text=True)
    return r.returncode == 0, r.stderr.strip()


def remove_item(item):
    """Perform the cleanup for one watchers.Item. Returns (ok, error message).
    Files go to the Trash; simulator/runtime deletes and pnpm prune are permanent and are
    only reached after a confirm that says so."""
    if item.kind == 'simulator':
        if _simulator_booted(item.extra['udid']):
            return False, "That simulator is running now. Shut it down first."
        r = subprocess.run(['xcrun', 'simctl', 'delete', item.extra['udid']],
                           capture_output=True, text=True)
        return r.returncode == 0, r.stderr.strip()
    if item.kind == 'runtime':
        r = subprocess.run(['xcrun', 'simctl', 'runtime', 'delete', item.extra['identifier']],
                           capture_output=True, text=True)
        return r.returncode == 0, r.stderr.strip()
    if item.kind == 'sim_junk':
        # Re-check: the device may have been booted since the scan
        if _simulator_booted(item.extra['udid']):
            return False, "That simulator is running now. Shut it down first."
        for path in item.extra['paths']:
            ok, err = move_to_trash(path)
            if not ok:
                return False, err
            if path.endswith('/Dead'):
                os.makedirs(path, exist_ok=True)  # containermanagerd expects the folder
        return True, ''
    if item.kind == 'worktree':
        # The folder (uncommitted changes included) goes to the Trash; prune then drops
        # git's record of it. The branch is kept.
        if os.path.isdir(item.path):
            ok, err = move_to_trash(item.path)
            if not ok:
                return False, err
        r = subprocess.run(['git', '-C', item.extra['repo'], 'worktree', 'prune'],
                           capture_output=True, text=True)
        return r.returncode == 0, r.stderr.strip()
    if item.kind == 'export_temp' and watchers._open_under(item.path):
        return False, "An export is still using it."
    if item.extra.get('command'):
        r = subprocess.run(item.extra['command'], capture_output=True, text=True,
                           cwd=os.path.expanduser('~'))
        return r.returncode == 0, (r.stderr or r.stdout).strip()[-300:]
    return move_to_trash(item.path)


# --- multi-select rows -------------------------------------------------------
# A normal menu item closes the menu when clicked, so every item is drawn
# as a checkbox row (a custom view): ticking one keeps the menu open, and the
# section's "Move N selected…" item acts on everything ticked.

ROW_HEIGHT = 22
ROW_LEFT_PAD = 14
ROW_RIGHT_PAD = 14


class _RowTarget(NSObject):
    """Receives checkbox / reveal clicks from the custom menu rows."""

    def initWithApp_(self, app):
        self = objc.super(_RowTarget, self).init()
        if self is not None:
            self.app = app
        return self

    def toggle_(self, sender):
        self.app._on_toggle(sender)

    def reveal_(self, sender):
        self.app._on_reveal(sender)


class _MenuDelegate(NSObject):
    """Re-enables section rows each time the menu opens. After the sections gained
    checkbox rows, one launch showed every submenu row greyed out and unopenable;
    setting a delegate cleared it, so it stays as a guard."""

    def menuWillOpen_(self, menu):
        for i in range(menu.numberOfItems()):
            item = menu.itemAtIndex_(i)
            if item.submenu() is not None and item.submenu().numberOfItems():
                item.setEnabled_(True)


def make_check_row(label, checked, target):
    """An NSView with a checkbox titled `label` and a small reveal button on the right."""
    font = NSFont.menuFontOfSize_(0)
    box = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 10, ROW_HEIGHT))
    box.setButtonType_(NSButtonTypeSwitch)
    box.setTitle_(label)
    box.setFont_(font)
    box.setState_(1 if checked else 0)
    box.setTarget_(target)
    box.setAction_("toggle:")
    box.sizeToFit()
    box_w = box.frame().size.width

    reveal = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, 22, ROW_HEIGHT))
    reveal.setBordered_(False)
    image = NSImage.imageWithSystemSymbolName_accessibilityDescription_("magnifyingglass", "Reveal in Finder")
    if image is not None:
        reveal.setImage_(image)
    else:
        reveal.setTitle_("↗")
    reveal.setToolTip_("Reveal in Finder")
    reveal.setTarget_(target)
    reveal.setAction_("reveal:")

    width = ROW_LEFT_PAD + box_w + 12 + 22 + ROW_RIGHT_PAD
    view = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, width, ROW_HEIGHT))
    box.setFrameOrigin_((ROW_LEFT_PAD, (ROW_HEIGHT - box.frame().size.height) / 2))
    reveal.setFrame_(NSMakeRect(width - ROW_RIGHT_PAD - 22, 0, 22, ROW_HEIGHT))
    reveal.setAutoresizingMask_(1)  # NSViewMinXMargin: stay pinned right when the menu is wider
    view.setAutoresizingMask_(2)    # NSViewWidthSizable
    view.addSubview_(box)
    view.addSubview_(reveal)
    return view, box, reveal


# (section title, Report attribute, confirm button) in menu order
SECTIONS = [
    ("DerivedData", 'derived_data', "Move to Trash"),
    ("Xcode archives", 'archives', "Move to Trash"),
    ("Stray build folders", 'build_dirs', "Move to Trash"),
    ("Simulators", 'simulators', "Delete"),
    ("Simulator leftovers", 'sim_junk', "Move to Trash"),
    ("Stale worktrees", 'worktrees', "Move to Trash"),
    ("Big caches", 'caches', "Move to Trash"),
    ("Downloads", 'downloads', "Move to Trash"),
]
# Groups rendered inside another menu: runtimes under Simulators, export leftovers under Temp
SUB_GROUPS = {'runtimes': ("Simulator runtimes", "Delete"),
              'export_temp': ("Xcode export leftovers", "Move to Trash")}
# Sections that list everything (with a total) and flag only part of it
LIST_ALL_SECTIONS = {'derived_data': "stale", 'archives': "old", 'downloads': "old",
                     'simulators': "unused"}
# What each group's action does, shown in its confirm
PERMANENT = {'simulators': "Delete removes the simulator for good; Erase wipes its apps and "
                           "data but keeps the device and its ID.",
             'runtimes': "Deleting a runtime is permanent; Xcode downloads it again (~8 GB) if needed."}


def group_info(attr):
    """(title, verb) for a section or sub-group."""
    if attr.startswith('archives:'):
        return f"{attr.split(':', 1)[1]} archives", "Move to Trash"
    for title, a, verb in SECTIONS:
        if a == attr:
            return title, verb
    return SUB_GROUPS[attr]


class DiskSpaceApp(rumps.App):
    def __init__(self):
        info = get_disk_info()
        self._available = info[3] if info else None
        self._report = None
        self._pending_report = None
        self._scanning = False
        self._selected = {}          # section attr -> {path: Item} ticked in the menu
        self._row_controls = []      # button tag -> (attr, Item)
        self._selected_items = {}    # section attr -> its "Move N selected…" MenuItem
        self._row_target = _RowTarget.alloc().initWithApp_(self)
        super().__init__(self._compose_title(), quit_button=None)
        self._total_item = rumps.MenuItem("")
        self._used_item = rumps.MenuItem("")
        self._available_item = rumps.MenuItem("")
        self._unallocated_item = rumps.MenuItem("")
        self._cleanup_header = rumps.MenuItem("Cleanup: scanning…")
        self._section_items = {attr: rumps.MenuItem(title) for title, attr, _ in SECTIONS}
        self._xcode_item = rumps.MenuItem("Xcode components")
        self._temp_item = rumps.MenuItem("Temp & swap")
        self._trash_item = rumps.MenuItem("Trash", callback=self._open_trash)
        self._update_item = rumps.MenuItem("Update available", callback=self._on_update)
        self._update_info = None
        self._update_pending = False
        self.menu = [
            self._total_item,
            self._used_item,
            self._available_item,
            self._unallocated_item,
            None,
            self._cleanup_header,
            *self._section_items.values(),
            self._xcode_item,
            self._temp_item,
            self._trash_item,
            rumps.MenuItem("Rescan now", callback=self._rescan),
            None,
            self._update_item,
            rumps.MenuItem("Quit", callback=rumps.quit_application),
        ]
        for item in (*self._section_items.values(), self._xcode_item, self._temp_item,
                     self._trash_item, self._update_item):
            item.hidden = True
        if info:
            self._update_menu_items(*info)

    def _compose_title(self):
        if self._available is None:
            return "??GB"
        badge = ""
        if self._report:
            if self._report.cleanable_bytes + (self._report.trash_bytes or 0) >= CLEANABLE_BADGE_BYTES:
                badge += " •"
            if self._report.reboot_due:
                badge += " ↻"
        return f" {self._available:.0f}GB{badge}"

    # --- cleanup scan (runs on a background thread, rendered on the main thread) ---

    def _start_scan(self):
        if self._scanning:
            return
        self._scanning = True
        self._cleanup_header.title = "Cleanup: scanning…"
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        try:
            report = watchers.scan()
            trash = "no access" if report.trash_bytes is None else fmt_size(report.trash_bytes)
            print(f"{time.strftime('%Y-%m-%d %H:%M')} scan: {fmt_size(report.cleanable_bytes)} "
                  f"reclaimable, Trash {trash}", flush=True)
            self._pending_report = report
        except Exception as e:
            print(f"Cleanup scan failed: {e}")
        finally:
            self._scanning = False

    @rumps.timer(2)
    def apply_pending_report(self, _):
        if self._pending_report is None:
            return
        self._report, self._pending_report = self._pending_report, None
        self._render_report()
        self.title = self._compose_title()

    # --- updates from GitHub (every push to main is a release) ---

    @rumps.timer(UPDATE_CHECK_SECONDS)
    def periodic_update_check(self, _):
        threading.Thread(target=self._update_worker, daemon=True).start()

    def _update_worker(self):
        info = updater.check()
        if info is not None:
            self._update_info = info
            self._update_pending = True

    @rumps.timer(3)
    def apply_update_info(self, _):
        if not self._update_pending:
            return
        self._update_pending = False
        info = self._update_info
        if info and info['available']:
            n = info['behind']
            self._update_item.title = f"⬆ Update available ({n} new change{'s' if n != 1 else ''})"
            self._update_item.hidden = False
        else:
            self._update_item.hidden = True

    def _on_update(self, _):
        info = self._update_info
        if not info or not info['available']:
            return
        changes = "\n".join(f"• {c}" for c in info['commits'][:12])
        if len(info['commits']) > 12:
            changes += f"\n…and {len(info['commits']) - 12} more"
        if not info['can_apply']:
            rumps.alert(title="Update available", message=f"{changes}\n\n{info['why_not']}")
            return
        if rumps.alert(title="Update Disk Space?", message=f"{changes}\n\nThe app restarts after updating.",
                       ok="Update", cancel="Later") != 1:
            return
        ok, message = updater.apply()
        if not ok:
            rumps.alert(title="Update failed", message=message)
        else:
            self._update_item.hidden = True
            rumps.notification("Disk Space", "Updating", message)

    @rumps.timer(SCAN_INTERVAL_SECONDS)
    def periodic_scan(self, _):
        self._start_scan()

    def _rescan(self, _=None):
        self._start_scan()

    def _update_cleanup_header(self):
        if self._report and not self._scanning:
            total = fmt_size(self._report.cleanable_bytes)
            age = fmt_age(time.time() - self._report.scanned_at)
            self._cleanup_header.title = f"Cleanup: {total} reclaimable · scanned {age}"

    def _add_rows(self, menu, attr, items):
        """Checkbox rows for `items` plus the group's "<verb> N selected…" action."""
        # Keep ticks across rescans for items that are still there
        still_there = {i.path: i for i in items}
        self._selected[attr] = {p: still_there[p] for p in self._selected.get(attr, {})
                                if p in still_there}
        for item in items:
            label = f"{item.label} · {fmt_size(item.size)}"
            if item.note:
                label += f" · {item.note}"
            menu_item = rumps.MenuItem(label)
            menu.add(menu_item)
            view, box, reveal = make_check_row(label, item.path in self._selected[attr],
                                               self._row_target)
            menu_item._menuitem.setView_(view)
            # PyObjC wrappers aren't stable, so match clicks by tag
            box.setTag_(len(self._row_controls))
            reveal.setTag_(len(self._row_controls))
            self._row_controls.append((attr, item))
        if items:
            sel_item = rumps.MenuItem(f"selected:{attr}")  # unique key; title is set below
            sel_item.section_attr = attr
            self._selected_items[attr] = sel_item
            menu.add(sel_item)
            self._refresh_selected_item(attr)

    def _add_archive_apps(self, section, items):
        """One submenu per app, rows oldest first, each app with its own selection."""
        apps = []
        for item in items:
            name = item.extra.get('app_name', '?')
            if name not in apps:
                apps.append(name)
        for name in apps:
            group = [i for i in items if i.extra.get('app_name') == name]
            old = [i for i in group if i.flagged]
            title = f"{name}: {fmt_size(sum(i.size for i in group))}"
            if old:
                title += f" · {len(old)} old ({fmt_size(sum(i.size for i in old))})"
            app_menu = rumps.MenuItem(title)
            section.add(app_menu)
            self._add_rows(app_menu, f"archives:{name}", group)
            self._finish_submenu(app_menu)
        if apps:
            section.add(None)

    def _finish_submenu(self, menu):
        # macOS only re-validates menu items when a menu opens, so the "selected" items
        # are enabled by hand, live, with auto-enabling off
        if len(menu):
            menu._menuitem.submenu().setAutoenablesItems_(False)

    def _render_report(self):
        report = self._report
        self._row_controls = []
        self._selected_items = {}
        for title, attr, verb in SECTIONS:
            items = getattr(report, attr)
            section = self._section_items[attr]
            if len(section):  # rumps' clear() crashes if no submenu exists yet
                section.clear()
            flagged = [i for i in items if i.flagged]
            if attr in LIST_ALL_SECTIONS:
                # Lists everything, so lead with the total and call out the flagged share
                section.title = f"{title}: {fmt_size(sum(i.size for i in items))}"
                if flagged:
                    section.title += (f" · {len(flagged)} {LIST_ALL_SECTIONS[attr]}"
                                      f" ({fmt_size(sum(i.size for i in flagged))})")
            else:
                section.title = f"{title}: {len(items)} · {fmt_size(sum(i.size for i in items))}"
            if attr == 'archives':
                self._add_archive_apps(section, items)
            else:
                self._add_rows(section, attr, items)
            if len(flagged) > 1 and attr != 'caches':
                word = LIST_ALL_SECTIONS.get(attr, "all")
                all_item = rumps.MenuItem(f"{verb} {word} {len(flagged)}…", callback=self._on_section)
                all_item.section_attr = attr
                section.add(all_item)
            unavailable = [i for i in items if i.extra.get('unavailable')]
            if unavailable:
                section.add(rumps.MenuItem(f"Delete {len(unavailable)} unavailable simulators…",
                                           callback=self._on_delete_unavailable))
            if attr == 'simulators' and report.runtimes:
                section.add(None)
                self._add_rows(section, 'runtimes', report.runtimes)
                items = items or report.runtimes  # show the section for runtimes alone
            self._finish_submenu(section)
            section.hidden = not items

        self._render_xcode_assets(report.xcode_assets)

        t, sysv = report.temp, report.system
        if len(self._temp_item):
            self._temp_item.clear()
        if sysv.update_staged:
            name = sysv.update_title or "macOS update"
            held = f"~{fmt_size(sysv.held_bytes)}" if sysv.held_bytes else "space"
            self._temp_item.title = (f"Install {name} + restart: {held} held"
                                     f" + {fmt_size(t.reclaimable)} temp & swap")
        elif report.reboot_due:
            self._temp_item.title = f"Reboot recommended: {fmt_size(t.reclaimable)} in temp & swap"
        else:
            self._temp_item.title = f"Temp & swap: {fmt_size(t.reclaimable)}"
        if sysv.update_staged:
            self._temp_item.add(rumps.MenuItem(
                f"{sysv.update_title or 'A macOS update'} is downloaded and staged on hidden system "
                f"volumes ({fmt_size(sysv.volume_bytes)}; folder sizes don't show it)"))
            self._temp_item.add(rumps.MenuItem("Open Software Update…",
                                               callback=self._open_software_update))
            self._temp_item.add(None)
        self._add_rows(self._temp_item, 'export_temp', report.export_temp)
        if report.export_temp:
            self._temp_item.add(None)
        for line in (f"/private/tmp: {fmt_size(t.tmp_bytes)}",
                     f"Your temp folder: {fmt_size(t.user_temp_bytes)}",
                     f"Swap: {fmt_size(t.swap_bytes)}",
                     f"Up {t.uptime_days:.1f} days · temp and swap clear on reboot"):
            self._temp_item.add(rumps.MenuItem(line))
        self._finish_submenu(self._temp_item)
        self._temp_item.hidden = False

        trash = report.trash_bytes
        if trash is None:
            self._trash_item.title = "Trash: size unknown (give Python Full Disk Access)"
        else:
            self._trash_item.title = f"Trash: {fmt_size(trash)} · freed when you empty it"
        self._trash_item.hidden = trash is not None and trash < TRASH_SHOW_BYTES
        self._update_cleanup_header()

    def _render_xcode_assets(self, items):
        """Info rows only: macOS protects these files, so they're removed in Xcode."""
        menu = self._xcode_item
        if len(menu):
            menu.clear()
        other = [i for i in items if i.flagged]
        menu.title = f"Xcode components: {fmt_size(sum(i.size for i in items))}"
        if other:
            menu.title += f" · {len(other)} for other Xcode versions ({fmt_size(sum(i.size for i in other))})"
        for item in items:
            label = f"{item.label} · {fmt_size(item.size)}"
            if item.note:
                label += f" · {item.note}"
            menu.add(rumps.MenuItem(label))
        if items:
            menu.add(None)
            menu.add(rumps.MenuItem("Remove in Xcode → Settings → Components (open Xcode)…",
                                    callback=self._open_xcode))
            menu.add(rumps.MenuItem("Ones Xcode doesn't list: macOS removes them when space runs low"))
        menu.hidden = not other

    def _open_xcode(self, _):
        subprocess.run(['open', '-a', 'Xcode'])

    def _open_software_update(self, _):
        subprocess.run(['open', 'x-apple.systempreferences:com.apple.Software-Update-Settings.extension'])

    def _open_trash(self, _):
        subprocess.run(['open', os.path.expanduser('~/.Trash')])

    # --- select, then act ---

    def _row_for(self, sender):
        tag = sender.tag()
        return self._row_controls[tag] if 0 <= tag < len(self._row_controls) else (None, None)

    def _on_toggle(self, sender):
        attr, item = self._row_for(sender)
        if item is None:
            return
        chosen = self._selected.setdefault(attr, {})
        if sender.state():
            chosen[item.path] = item
        else:
            chosen.pop(item.path, None)
        self._refresh_selected_item(attr)

    def _on_reveal(self, sender):
        _, item = self._row_for(sender)
        if item is not None:
            subprocess.run(['open', '-R', item.path])

    def _refresh_selected_item(self, attr):
        sel_item = self._selected_items.get(attr)
        if sel_item is None:
            return
        chosen = list(self._selected.get(attr, {}).values())
        _, verb = group_info(attr)
        if attr == 'simulators':
            verb = "Delete or erase"
        sel_item.set_callback(self._on_selected)
        if chosen:
            sel_item.title = f"{verb} {len(chosen)} selected ({fmt_size(sum(i.size for i in chosen))})…"
        else:
            sel_item.title = f"Tick items above to {verb.lower()} them"
        sel_item._menuitem.setEnabled_(bool(chosen))

    def _on_selected(self, sender):
        attr = sender.section_attr
        items = list(self._selected.get(attr, {}).values())
        if items and self._confirm_and_remove(attr, items):
            self._selected[attr] = {}

    def _on_section(self, sender):
        attr = sender.section_attr
        self._confirm_and_remove(attr, [i for i in getattr(self._report, attr) if i.flagged])

    def _confirm_and_remove(self, attr, items):
        """Confirm, then clean up `items`. Returns True if the user went ahead."""
        title, verb = group_info(attr)
        listing = "\n".join(f"• {i.label} ({fmt_size(i.size)})" for i in items[:15])
        if len(items) > 15:
            listing += f"\n…and {len(items) - 15} more"
        dirty = [i for i in items if i.extra.get('dirty')]
        if dirty:
            listing += (f"\n\n{len(dirty)} worktree(s) have uncommitted changes; they go to the "
                        "Trash with the folder.")
        local = [i for i in items if i.extra.get('local_only') or i.extra.get('unpushed')]
        if local:
            listing += (f"\n\n{len(local)} worktree(s) have commits that aren't on GitHub. The "
                        "branch stays in the repo, but it exists only on this Mac.")
        if attr in PERMANENT:
            listing += "\n\n" + PERMANENT[attr]
        total = fmt_size(sum(i.size for i in items))
        other = "Erase instead" if attr == 'simulators' else None
        choice = rumps.alert(title=f"{verb} {len(items)} items ({total})?", message=listing,
                             ok=verb, cancel="Cancel", other=other)
        if choice == 1:
            action = remove_item
        elif choice == -1 and other:
            action = erase_simulator
        else:
            return False
        failures = []
        for item in items:
            ok, err = action(item)
            if not ok:
                failures.append(f"{item.label}: {err or 'unknown error'}")
        if failures:
            rumps.alert(title=f"Some {title.lower()} couldn't be cleaned up", message="\n".join(failures))
        self._start_scan()
        return True

    def _on_delete_unavailable(self, _):
        """Simulators whose runtime is gone can never boot again; simctl removes them all at once."""
        items = [i for i in self._report.simulators if i.extra.get('unavailable')]
        listing = "\n".join(f"• {i.label} ({fmt_size(i.size)})" for i in items[:15])
        if len(items) > 15:
            listing += f"\n…and {len(items) - 15} more"
        total = fmt_size(sum(i.size for i in items))
        if rumps.alert(title=f"Delete {len(items)} unavailable simulators ({total})?",
                       message=listing + "\n\nRuns `xcrun simctl delete unavailable`.",
                       ok="Delete", cancel="Cancel") != 1:
            return
        r = subprocess.run(['xcrun', 'simctl', 'delete', 'unavailable'], capture_output=True, text=True)
        if r.returncode != 0:
            rumps.alert(title="Couldn't delete unavailable simulators",
                        message=r.stderr.strip() or "Unknown error")
        self._start_scan()

    def _set_icon_direct(self, nsimage):
        """Set icon directly on the status item, bypassing rumps' 20x20 resize."""
        try:
            self._nsapp.nsstatusitem.button().setImage_(nsimage)
        except AttributeError:
            pass

    @rumps.timer(1)
    def first_run(self, sender):
        info = get_disk_info()
        if info:
            _, _, _, available = info
            symbol_name, color = status_config(available)
            icon = create_tinted_icon(symbol_name, color)
            if icon:
                self._set_icon_direct(icon)
        self._menu_delegate = _MenuDelegate.alloc().init()
        self._menu._menu.setDelegate_(self._menu_delegate)
        self._start_scan()
        sender.stop()

    def _update_menu_items(self, total, used, unallocated, available):
        pct_used = used / total * 100
        self._total_item.title = f"Total:        {total:.0f} GB"
        self._used_item.title = f"Used:         {used:.0f} GB  ({pct_used:.0f}%)"
        self._available_item.title = f"Available:    {available:.0f} GB  (incl. purgeable)"
        self._unallocated_item.title = f"Unallocated:  {unallocated:.0f} GB"

    @rumps.timer(60)
    def refresh(self, _):
        info = get_disk_info()
        self._available = info[3] if info else None
        self.title = self._compose_title()
        if info:
            total, used, unallocated, available = info
            symbol_name, color = status_config(available)
            icon = create_tinted_icon(symbol_name, color)
            if icon:
                self._set_icon_direct(icon)
            self._update_menu_items(total, used, unallocated, available)
        self._update_cleanup_header()


if __name__ == '__main__':
    DiskSpaceApp().run()
