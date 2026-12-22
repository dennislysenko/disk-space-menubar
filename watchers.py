"""Watchers for disk space that builds up while agents work: stale Xcode
DerivedData, idle simulators, abandoned git worktrees, stray build folders,
and temp/swap growth that only a reboot clears.

Everything here is read-only. Each check returns plain dataclasses that the
menu bar app renders; deleting is left to explicit, confirmed menu actions.
"""

import calendar
import json
import os
import plistlib
import re
import subprocess
import time
from dataclasses import dataclass, field

import docker_engine

HOME = os.path.expanduser('~')
DERIVED_DATA_DIR = os.path.join(HOME, 'Library/Developer/Xcode/DerivedData')
ARCHIVES_DIR = os.path.join(HOME, 'Library/Developer/Xcode/Archives')
SIM_DEVICES_DIR = os.path.join(HOME, 'Library/Developer/CoreSimulator/Devices')
TRASH_DIR = os.path.join(HOME, '.Trash')
DOWNLOADS_DIR = os.path.join(HOME, 'Downloads')
# Where repos (and their worktrees / ad-hoc -derivedDataPath folders) live
SCAN_ROOTS = [os.path.join(HOME, 'dev')]
SCAN_MAX_DEPTH = 6
SCAN_PRUNE = {'node_modules', '.git', 'Pods', '.venv', 'venv', '__pycache__',
              'DerivedData', 'Mobile Documents', 'CloudStorage'}

# Caches aren't stale, just big: list any top-level cache folder over this size
CACHE_DIRS = [os.path.join(HOME, 'Library/Caches'), os.path.join(HOME, '.cache')]
CACHE_EXTRA = [os.path.join(HOME, '.npm'), os.path.join(HOME, 'Library/pnpm/store')]
MIN_CACHE_BYTES = 1_000_000_000
MODEL_CACHES = {'torch', 'whisper', 'huggingface'}

STALE_DERIVED_DATA_DAYS = 7
STALE_SIM_DAYS = 14
# Simulators someone named for a one-off QA pass ("iPhone 17 Pro (update-check)") are flagged sooner
STALE_QA_SIM_DAYS = 3
STALE_WORKTREE_DAYS = 7
STALE_BUILD_DIR_DAYS = 7
MIN_SIM_BYTES = 50_000_000
# Leftover export folders from Xcode archive uploads (Organizer / xcodebuild -exportArchive)
EXPORT_TEMP_PREFIX = 'XcodeDistPipeline.'
# Per app, the latest build of each of the newest N versions is kept; other archives are
# flagged (old ones only matter for symbolicating crashes from those exact builds)
KEEP_ARCHIVE_VERSIONS = 3
# Inside each simulator: app containers left behind by reinstalls (containermanagerd never
# reaps them) and the unified log store. Both are safe to drop while the device is shut down
SIM_JUNK_SUBPATHS = ['data/Library/Caches/com.apple.containermanagerd/Dead',
                     'data/var/db/diagnostics', 'data/var/db/uuidtext']
MIN_SIM_JUNK_BYTES = 500_000_000
# Downloads: list top-level entries at least this big (largest first, capped), and flag
# ones not opened in a while. Installers and archives are flagged sooner, and a zip whose
# contents were already unpacked next to it is flagged right away.
MIN_DOWNLOAD_BYTES = 20_000_000
MAX_DOWNLOAD_ITEMS = 30
STALE_DOWNLOAD_DAYS = 30
STALE_INSTALLER_DAYS = 7
INSTALLER_EXTS = {'.dmg', '.pkg', '.mpkg', '.xip', '.iso', '.zip', '.tar', '.gz', '.tgz',
                  '.bz2', '.xz', '.7z', '.rar'}
# Temp + swap (+ a staged macOS update) at or above this suggests a reboot
REBOOT_RECLAIM_BYTES = 15_000_000_000
# Downloaded system assets Xcode manages (docs, Metal toolchain, code completion model).
# System Integrity Protection blocks deleting them directly: Xcode → Settings → Components
# can delete the ones it lists, and macOS purges the rest when space runs low.
ASSETS_DIR = '/System/Library/AssetsV2'
XCODE_ASSETS = {'com_apple_MobileAsset_AppleDeveloperDocumentation': 'Developer docs',
                'com_apple_MobileAsset_MetalToolchain': 'Metal toolchain',
                'com_apple_MobileAsset_UAF_FM_CodeLM': 'Predictive code completion model'}
MIN_XCODE_ASSET_BYTES = 100_000_000
# A staged macOS update grows these volumes, which folder sizes (du) never see
SYSTEM_VOLUME_ROLES = ('System', 'Preboot', 'Recovery')
STATE_FILE = os.path.join(HOME, 'Library/Application Support/DiskSpaceMenubar/state.json')
UPDATE_CHECK_SECONDS = 6 * 3600

DAY = 86400


@dataclass
class Item:
    """A folder or simulator that looks reclaimable."""
    kind: str            # 'derived_data' | 'archive' | 'simulator' | 'runtime' | 'sim_junk' | 'worktree'
                         # | 'build_dir' | 'cache' | 'download' | 'export_temp' | 'xcode_asset' | 'docker_*'
    label: str
    path: str
    size: int
    idle_days: float
    note: str = ''
    removable: bool = True   # every listed item can be acted on; kept for callers that filter
    flagged: bool = True     # False = listed for context only (e.g. DerivedData in active use)
    extra: dict = field(default_factory=dict)


@dataclass
class TempStatus:
    tmp_bytes: int
    user_temp_bytes: int
    swap_bytes: int
    uptime_days: float

    @property
    def reclaimable(self):
        return self.tmp_bytes + self.user_temp_bytes + self.swap_bytes

    @property
    def reboot_due(self):
        return self.reclaimable >= REBOOT_RECLAIM_BYTES


@dataclass
class SystemStatus:
    """Space on the hidden system volumes, and whether a macOS update is staged there."""
    volume_bytes: int          # System + Preboot + Recovery
    baseline_bytes: int        # smallest seen with no update staged (0 = not known yet)
    update_staged: bool        # an os.update "prepare" snapshot exists
    update_title: str          # e.g. "macOS 27.3", '' if none pending

    @property
    def held_bytes(self):
        """Roughly what installing the staged update and restarting gives back."""
        if not self.update_staged or not self.baseline_bytes:
            return 0
        return max(0, self.volume_bytes - self.baseline_bytes)


@dataclass
class Report:
    derived_data: list
    archives: list
    simulators: list
    sim_junk: list
    runtimes: list       # Items of kind 'runtime' (never flagged; deleting one is a deliberate choice)
    worktrees: list
    build_dirs: list
    caches: list
    downloads: list
    export_temp: list
    xcode_assets: list   # Items of kind 'xcode_asset' (removed via Xcode, not by the app)
    docker: list         # Items of kind 'docker_*' (see docker_engine.py)
    temp: TempStatus
    system: SystemStatus
    trash_bytes: object  # int, or None when macOS denies access to ~/.Trash
    scanned_at: float

    @property
    def reboot_due(self):
        return self.temp.reclaimable + self.system.held_bytes >= REBOOT_RECLAIM_BYTES

    @property
    def cleanable_bytes(self):
        # Caches are excluded: they're in use and refill, so they shouldn't trigger the badge
        items = (self.derived_data + self.archives + self.simulators + self.sim_junk
                 + self.worktrees + self.build_dirs + self.downloads + self.export_temp)
        return sum(i.size for i in items if i.removable and i.flagged)


def du_bytes(path):
    """Allocated size of a path via `du`, ignoring unreadable subfolders."""
    result = subprocess.run(['du', '-sk', path], capture_output=True, text=True)
    try:
        return int(result.stdout.split()[0]) * 1024
    except (IndexError, ValueError):
        return 0


def mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return 0


def idle_days(ts, now):
    return (now - ts) / DAY if ts else float('inf')


def walk_projects(roots=SCAN_ROOTS, max_depth=SCAN_MAX_DEPTH):
    """One pass over the project tree. Returns (git repo dirs, build dirs).

    Build dirs are Xcode `-derivedDataPath` folders (e.g. run-on-device's
    build/device) and SwiftPM `.build` folders.
    """
    repos, build_dirs = [], []
    for root in roots:
        base_depth = root.rstrip(os.sep).count(os.sep)
        for dirpath, dirnames, _ in os.walk(root):
            if os.path.isdir(os.path.join(dirpath, '.git')):
                repos.append(dirpath)
            is_xcode_build = os.path.isdir(os.path.join(dirpath, 'Build', 'Intermediates.noindex'))
            if is_xcode_build or os.path.basename(dirpath) == '.build':
                build_dirs.append(dirpath)
                dirnames[:] = []
                continue
            if dirpath.count(os.sep) - base_depth >= max_depth:
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames
                           if d not in SCAN_PRUNE and not os.path.islink(os.path.join(dirpath, d))]
    return repos, build_dirs


def check_derived_data(now):
    """Every DerivedData folder, largest first. Stale or orphaned ones are flagged."""
    items = []
    try:
        entries = os.listdir(DERIVED_DATA_DIR)
    except OSError:
        return items
    for name in entries:
        path = os.path.join(DERIVED_DATA_DIR, name)
        if not os.path.isdir(path):
            continue
        if name.endswith('.noindex') or name == 'SDKExplicitPrecompiledModules':
            # Shared across projects; Xcode rebuilds them, but they're never "stale"
            items.append(Item('derived_data', f'Shared: {name}', path, du_bytes(path),
                              idle_days(mtime(path), now), 'module cache', flagged=False))
            continue
        workspace, last = '', 0
        try:
            with open(os.path.join(path, 'info.plist'), 'rb') as f:
                info = plistlib.load(f)
            accessed = info.get('LastAccessedDate')
            last = accessed.timestamp() if accessed else 0
            workspace = info.get('WorkspacePath', '')
        except Exception:
            pass  # some projects have no info.plist; fall back to build-log activity
        if not last:
            last = max(mtime(path), mtime(os.path.join(path, 'Logs', 'Build')),
                       mtime(os.path.join(path, 'Build')))
        orphaned = bool(workspace) and not os.path.exists(workspace)
        idle = idle_days(last, now)
        stale = orphaned or idle >= STALE_DERIVED_DATA_DAYS
        if orphaned:
            note = 'stale: project gone'
        elif stale:
            note = f'stale: unused {idle:.0f}d'
        else:
            note = 'used today' if idle < 1 else f'used {idle:.0f}d ago'
        items.append(Item('derived_data', name.rsplit('-', 1)[0], path, du_bytes(path), idle,
                          note, flagged=stale, extra={'workspace': workspace}))
    # Worktrees of one repo share a project name; tell them apart by checkout folder
    labels = [i.label for i in items]
    for i in items:
        if labels.count(i.label) > 1 and i.extra.get('workspace'):
            i.label += f" ({os.path.basename(os.path.dirname(i.extra['workspace']))})"
    return sorted(items, key=lambda i: -i.size)


def _device_type_names():
    """{deviceTypeIdentifier: default name}, to tell custom-named simulators from stock ones."""
    try:
        out = subprocess.run(['xcrun', 'simctl', 'list', 'devicetypes', '--json'],
                             capture_output=True, text=True, timeout=60).stdout
        return {t['identifier']: t['name'] for t in json.loads(out).get('devicetypes', [])}
    except Exception:
        return {}


def _device_models():
    """{'iPhone19,4': 'iPhone Duo', ...} from simctl's device types."""
    try:
        out = subprocess.run(['xcrun', 'simctl', 'list', 'devicetypes', '--json'],
                             capture_output=True, text=True, timeout=60).stdout
        return {t['modelIdentifier']: t['name'] for t in json.loads(out).get('devicetypes', [])
                if t.get('modelIdentifier')}
    except Exception:
        return {}


def check_simulators(now):
    """Every shut-down simulator over MIN_SIM_BYTES, plus runtimes.

    Flagged: unavailable ones, ones unused for STALE_SIM_DAYS, and custom-named ones
    (one-off QA devices) unused for STALE_QA_SIM_DAYS."""
    devices, runtimes = [], []
    try:
        out = subprocess.run(['xcrun', 'simctl', 'list', 'devices', '--json'],
                             capture_output=True, text=True, timeout=60).stdout
        by_runtime = json.loads(out).get('devices', {})
    except Exception:
        by_runtime = {}
    type_names = _device_type_names()
    models = _device_models()
    device_counts = {}
    for runtime_id, devs in by_runtime.items():
        version = runtime_id.rsplit('.', 1)[-1].replace('-', ' ', 1).replace('-', '.')
        device_counts[runtime_id] = len(devs)
        for d in devs:
            if d.get('state') == 'Booted':
                continue
            size = d.get('dataPathSize') or 0
            unavailable = not d.get('isAvailable', True)
            if size < MIN_SIM_BYTES and not unavailable:
                continue
            device_dir = os.path.dirname(d.get('dataPath', ''))
            # simctl's lastBootedAt is often empty; device.plist is rewritten on boot/shutdown
            idle = idle_days(mtime(os.path.join(device_dir, 'device.plist')), now)
            name = d.get('name', '')
            stock = type_names.get(d.get('deviceTypeIdentifier'))
            custom = bool(stock) and name != stock
            used = f'used {idle:.0f}d ago' if idle >= 1 else 'used today'
            if unavailable:
                note, flagged = 'unavailable: runtime missing', True
            elif custom:
                note, flagged = f'QA simulator · {used}', idle >= STALE_QA_SIM_DAYS
            else:
                note, flagged = used, idle >= STALE_SIM_DAYS
            devices.append(Item('simulator', f"{name} ({version})", device_dir, size, idle, note,
                                flagged=flagged,
                                extra={'udid': d.get('udid'), 'unavailable': unavailable,
                                       'custom': custom}))
    devices.sort(key=lambda i: (not i.flagged, -i.size))
    try:
        out = subprocess.run(['xcrun', 'simctl', 'runtime', 'list', '--json'],
                             capture_output=True, text=True, timeout=60).stdout
        seen_paths = set()
        for identifier, r in json.loads(out).items():
            # Interrupted deletes leave "Deleting" ghosts that point at the same disk image
            # as the live runtime; count each image once
            if r.get('state') == 'Deleting' or r.get('path') in seen_paths:
                continue
            seen_paths.add(r.get('path'))
            last_used = r.get('lastUsedAt')
            last_ts = calendar.timegm(time.strptime(last_used, '%Y-%m-%dT%H:%M:%SZ')) \
                if last_used else 0
            idle = idle_days(last_ts, now)
            count = device_counts.get(r.get('runtimeIdentifier'), 0)
            used = 'never used' if not last_ts else f'used {idle:.0f}d ago'
            label = f"Runtime iOS {r.get('version')} ({r.get('build', '?')})"
            # e.g. ...SimRuntime.iOS-27-2-iPhone19-4: a runtime that serves one device model only
            m = re.search(r'iOS-[\d-]+?-([A-Za-z]+\d+-\d+)$', r.get('runtimeIdentifier') or '')
            if m:
                model = m.group(1).replace('-', ',')
                label += f" · only for {models.get(model, model)}"
            runtimes.append(Item('runtime', label, r.get('path', ''),
                                 r.get('sizeBytes') or 0, idle, f'{count} devices · {used}',
                                 flagged=False, extra={'identifier': identifier}))
    except Exception:
        pass
    return devices, runtimes


def version_key(text):
    """'4.0.10' -> (4, 0, 10), so versions and build numbers compare numerically."""
    return tuple(int(n) for n in re.findall(r'\d+', text or '')) or (0,)


def check_archives(now):
    """Every Xcode archive, oldest first per app.

    Kept (not flagged): the latest build of each of the app's KEEP_ARCHIVE_VERSIONS newest
    versions, by version number (CFBundleShortVersionString), then build number
    (CFBundleVersion), then creation date for duplicates. Everything else is flagged.
    Dates come from the archive's Info.plist CreationDate, not the folder."""
    archives = []
    try:
        entries = os.listdir(ARCHIVES_DIR)
    except OSError:
        return []
    # Xcode files archives under a date folder; scripts sometimes drop them at the top level
    paths = []
    for name in entries:
        path = os.path.join(ARCHIVES_DIR, name)
        if name.endswith('.xcarchive'):
            paths.append(path)
        elif os.path.isdir(path):
            try:
                paths += [os.path.join(path, n) for n in os.listdir(path) if n.endswith('.xcarchive')]
            except OSError:
                pass
    for path in paths:
        try:
            with open(os.path.join(path, 'Info.plist'), 'rb') as f:
                info = plistlib.load(f)
        except Exception:
            info = {}
        props = info.get('ApplicationProperties', {})
        name = info.get('Name') or os.path.basename(path).removesuffix('.xcarchive')
        created = info.get('CreationDate')  # naive datetime in UTC
        ts = calendar.timegm(created.utctimetuple()) if created else mtime(path)
        version = props.get('CFBundleShortVersionString', '')
        build = props.get('CFBundleVersion', '')
        label = name + (f" {version}" if version else '') + (f" ({build})" if build else '')
        archives.append(Item('archive', label, path, du_bytes(path), idle_days(ts, now),
                             extra={'app': props.get('CFBundleIdentifier') or name, 'app_name': name,
                                    'created': ts, 'version': version, 'build': build}))
    items = []
    for app in sorted({a.extra['app'] for a in archives},
                      key=lambda x: next(a.extra['app_name'] for a in archives if a.extra['app'] == x).lower()):
        group = [a for a in archives if a.extra['app'] == app]
        newest_versions = sorted({a.extra['version'] for a in group}, key=version_key,
                                 reverse=True)[:KEEP_ARCHIVE_VERSIONS]
        keep = set()
        for v in newest_versions:
            same = [a for a in group if a.extra['version'] == v]
            keep.add(max(same, key=lambda a: (version_key(a.extra['build']), a.extra['created'])).path)
        for a in group:
            when = time.strftime('%b %-d, %-I:%M %p', time.localtime(a.extra['created']))
            if a.path in keep:
                a.flagged, a.note = False, f"{when} · kept (latest {a.extra['version'] or 'build'})"
            elif a.extra['version'] in newest_versions:
                a.note = f'{when} · older build'
            else:
                a.note = f'{when} · older version'
        items += sorted(group, key=lambda a: a.extra['created'])
    return items


def check_sim_junk(now):
    """Leftover app containers and logs inside shut-down simulators."""
    items = []
    try:
        udids = os.listdir(SIM_DEVICES_DIR)
    except OSError:
        return []
    for udid in udids:
        device_dir = os.path.join(SIM_DEVICES_DIR, udid)
        try:
            with open(os.path.join(device_dir, 'device.plist'), 'rb') as f:
                device = plistlib.load(f)
        except Exception:
            continue
        if device.get('state') == 3:  # booted
            continue
        paths = [os.path.join(device_dir, p) for p in SIM_JUNK_SUBPATHS]
        paths = [p for p in paths if os.path.isdir(p)]
        size = sum(du_bytes(p) for p in paths)
        if size < MIN_SIM_JUNK_BYTES:
            continue
        runtime = device.get('runtime', '').rsplit('.', 1)[-1].replace('-', ' ', 1).replace('-', '.')
        items.append(Item('sim_junk', f"{device.get('name', udid)} ({runtime})", device_dir, size,
                          idle_days(mtime(os.path.join(device_dir, 'device.plist')), now),
                          'old app copies + logs', extra={'paths': paths, 'udid': udid}))
    return sorted(items, key=lambda i: -i.size)


def _branch_push_state(wt_path):
    """(local_only, unpushed): whether HEAD's commits exist on no remote branch, and how many
    commits are ahead of the upstream. Trashing the worktree keeps the branch, but a branch
    that lives only on this Mac is lost with the Mac."""
    def git(*args):
        return subprocess.run(['git', '-C', wt_path, *args], capture_output=True, text=True)
    if not git('remote').stdout.strip():
        return True, 0
    if git('rev-parse', '--abbrev-ref', '@{u}').returncode == 0:
        ahead = git('rev-list', '--count', '@{u}..HEAD').stdout.strip()
        return False, int(ahead) if ahead.isdigit() else 0
    # No upstream: local only unless some remote branch already contains HEAD
    return not git('branch', '-r', '--contains', 'HEAD').stdout.strip(), 0


def check_worktrees(repos, now):
    items = []
    for repo in repos:
        wt_meta_root = os.path.join(repo, '.git', 'worktrees')
        try:
            names = os.listdir(wt_meta_root)
        except OSError:
            continue
        for name in names:
            meta = os.path.join(wt_meta_root, name)
            try:
                with open(os.path.join(meta, 'gitdir')) as f:
                    wt_path = os.path.dirname(f.read().strip())
            except OSError:
                continue
            repo_label = os.path.relpath(repo, HOME)
            if not os.path.isdir(wt_path):
                items.append(Item('worktree', f'{repo_label}: {name}', wt_path, 0, float('inf'),
                                  'folder gone (prunable)', extra={'repo': repo}))
                continue
            last = max(mtime(os.path.join(meta, 'logs', 'HEAD')), mtime(os.path.join(meta, 'HEAD')),
                       mtime(os.path.join(meta, 'index')))
            idle = idle_days(last, now)
            if idle < STALE_WORKTREE_DAYS:
                continue
            status = subprocess.run(['git', '-C', wt_path, 'status', '--porcelain'],
                                    capture_output=True, text=True).stdout
            dirty = bool(status.strip())
            local_only, unpushed = _branch_push_state(wt_path)
            note = f'idle {idle:.0f}d' + (', has uncommitted changes' if dirty else '')
            if local_only:
                note += ', branch only on this Mac'
            elif unpushed:
                note += f', {unpushed} commits not pushed'
            items.append(Item('worktree', f'{repo_label}: {name}', wt_path, du_bytes(wt_path),
                              idle, note, extra={'repo': repo, 'dirty': dirty,
                                                 'local_only': local_only, 'unpushed': unpushed}))
    # Longest unused first (folders already gone count as unused forever)
    return sorted(items, key=lambda i: -i.idle_days)


def check_build_dirs(build_dirs, now):
    items = []
    for path in build_dirs:
        try:
            children = [os.path.join(path, c) for c in os.listdir(path)]
        except OSError:
            continue
        last = max([mtime(path), mtime(os.path.join(path, 'Logs', 'Build'))] +
                   [mtime(c) for c in children])
        idle = idle_days(last, now)
        if idle < STALE_BUILD_DIR_DAYS:
            continue
        items.append(Item('build_dir', os.path.relpath(path, HOME), path, du_bytes(path),
                          idle, f'unused {idle:.0f}d'))
    return items


def check_caches(now):
    paths = list(CACHE_EXTRA)
    for root in CACHE_DIRS:
        try:
            paths += [os.path.join(root, name) for name in os.listdir(root)]
        except OSError:
            pass
    items = []
    for path in paths:
        if not os.path.isdir(path) or os.path.islink(path):
            continue
        size = du_bytes(path)
        if size < MIN_CACHE_BYTES:
            continue
        name = os.path.basename(path)
        note, extra = '', {}
        if name in MODEL_CACHES:
            note = 'downloaded models, re-download on next use'
        elif name.startswith('com.apple.') or name == 'CloudKit':
            note = 'managed by macOS, rebuilds itself'
        elif path.endswith('pnpm/store'):
            # Trashing the store breaks every pnpm project's hardlinks; prune drops only unused packages
            note, extra = 'runs `pnpm store prune`', {'command': ['pnpm', 'store', 'prune']}
        items.append(Item('cache', os.path.relpath(path, HOME), path, size,
                          idle_days(mtime(path), now), note, extra=extra))
    return sorted(items, key=lambda i: -i.size)


def _open_under(path):
    """True if any process has a file open under `path` (an export still running)."""
    r = subprocess.run(['lsof', '+D', path], capture_output=True, text=True)
    return bool(r.stdout.strip())


def check_export_temp(now):
    """XcodeDistPipeline.* folders in $TMPDIR: copies of the app Xcode makes while exporting
    an archive for upload, left behind afterwards. Skips any folder a process has open."""
    tmpdir = os.environ.get('TMPDIR', '')
    try:
        names = [n for n in os.listdir(tmpdir) if n.startswith(EXPORT_TEMP_PREFIX)]
    except OSError:
        return []
    items = []
    for name in names:
        path = os.path.join(tmpdir, name)
        if not os.path.isdir(path):
            continue
        idle = idle_days(mtime(path), now)
        if idle < 1 and _open_under(path):
            continue
        age = f'{idle:.0f}d old' if idle >= 1 else 'today'
        items.append(Item('export_temp', f'Xcode export {name[len(EXPORT_TEMP_PREFIX):].strip("~")}',
                          path, du_bytes(path), idle, f'archive upload leftovers · {age}'))
    return sorted(items, key=lambda i: -i.size)


def check_temp(now):
    tmpdir = os.environ.get('TMPDIR', '')
    # $TMPDIR is .../T/; its parent also holds C/ (caches) which survive reboots
    user_temp = du_bytes(tmpdir) if tmpdir else 0
    swap = 0
    out = subprocess.run(['sysctl', '-n', 'vm.swapusage'], capture_output=True, text=True).stdout
    # "total = 3072.00M  used = 1385.81M  free = 1686.19M  (encrypted)"
    parts = out.split()
    if 'used' in parts:
        value = parts[parts.index('used') + 2]
        units = {'K': 1e3, 'M': 1e6, 'G': 1e9}
        try:
            swap = int(float(value[:-1]) * units.get(value[-1], 1))
        except ValueError:
            pass
    boot = subprocess.run(['sysctl', '-n', 'kern.boottime'], capture_output=True, text=True).stdout
    # "{ sec = 1793204195, usec = 0 } ..."
    try:
        boot_ts = int(boot.split('sec =')[1].split(',')[0])
    except (IndexError, ValueError):
        boot_ts = now
    return TempStatus(du_bytes('/private/tmp'), user_temp, swap, (now - boot_ts) / DAY)


def check_trash():
    """Bytes waiting in the Trash, freed only when it's emptied. None if access is denied
    (reading ~/.Trash needs Full Disk Access for the process running the app)."""
    try:
        os.listdir(TRASH_DIR)
    except PermissionError:
        return None
    except OSError:
        return 0
    return du_bytes(TRASH_DIR)


def _last_used(paths):
    """{path: Finder's 'Last opened' time} from Spotlight, for paths that have one."""
    used = {}
    for start in range(0, len(paths), 200):
        chunk = paths[start:start + 200]
        r = subprocess.run(['mdls', '-raw', '-name', 'kMDItemLastUsedDate', *chunk],
                           capture_output=True, text=True)
        for path, value in zip(chunk, r.stdout.split('\0')):
            try:
                used[path] = calendar.timegm(time.strptime(value.strip()[:19], '%Y-%m-%d %H:%M:%S'))
            except ValueError:
                pass  # "(null)": never opened since it was downloaded
    return used


def check_downloads(now):
    """Top-level ~/Downloads entries, largest first. Old ones are flagged, installers and
    archives sooner. These can be the only copy of something, so nothing is assumed safe:
    the note says why an item is flagged and the user decides."""
    try:
        names = [n for n in os.listdir(DOWNLOADS_DIR) if not n.startswith('.')]
    except OSError:
        return []
    entries = []
    for name in names:
        path = os.path.join(DOWNLOADS_DIR, name)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        is_dir = os.path.isdir(path) and not name.endswith(('.app', '.xip'))
        size = du_bytes(path) if os.path.isdir(path) else st.st_blocks * 512
        if size >= MIN_DOWNLOAD_BYTES:
            entries.append((name, path, size, st.st_mtime, is_dir))
    entries.sort(key=lambda e: -e[2])
    entries = entries[:MAX_DOWNLOAD_ITEMS]
    used = _last_used([e[1] for e in entries])
    lower = {n.lower() for n in names}

    items = []
    for name, path, size, modified, is_dir in entries:
        last = max(modified, used.get(path, 0))
        idle = idle_days(last, now)
        stem, ext = os.path.splitext(name)
        ext = ext.lower()
        installer = ext in INSTALLER_EXTS or name.endswith('.app')
        unpacked = ext == '.zip' and stem.lower() in lower
        opened = 'opened' if path in used else 'added'
        age = f'{opened} {idle:.0f}d ago' if idle >= 1 else f'{opened} today'
        if unpacked:
            note, flagged = f'zip already unpacked next to it · {age}', True
        elif installer:
            note, flagged = f'installer/archive · {age}', idle >= STALE_INSTALLER_DAYS
        else:
            note, flagged = age, idle >= STALE_DOWNLOAD_DAYS
        items.append(Item('download', name, path, size, idle, note, flagged=flagged))
    return items


def _xcode_version():
    """('27.3', '27C47'): version and build of the selected Xcode, '' when unknown."""
    contents = os.path.dirname(subprocess.run(['xcode-select', '-p'], capture_output=True,
                                              text=True).stdout.strip())
    def read(name, key):
        try:
            with open(os.path.join(contents, name), 'rb') as f:
                return str(plistlib.load(f).get(key, ''))
        except (OSError, ValueError):
            return ''
    return read('Info.plist', 'CFBundleShortVersionString'), read('version.plist', 'ProductBuildVersion')


def check_xcode_assets(now):
    """Docs, Metal toolchains and the code completion model Xcode downloaded. Ones for
    another Xcode version are flagged. The app can't delete them (System Integrity
    Protection); the menu points to Xcode → Settings → Components."""
    current, current_build = _xcode_version()
    current_mm = '.'.join(current.split('.')[:2])
    items = []
    for folder, what in XCODE_ASSETS.items():
        try:
            assets = [a for a in os.listdir(os.path.join(ASSETS_DIR, folder)) if a.endswith('.asset')]
        except OSError:
            continue
        for asset in assets:
            path = os.path.join(ASSETS_DIR, folder, asset)
            size = du_bytes(path)
            if size < MIN_XCODE_ASSET_BYTES:
                continue
            try:
                with open(os.path.join(path, 'Info.plist'), 'rb') as f:
                    props = plistlib.load(f).get('MobileAssetProperties', {})
            except (OSError, ValueError):
                props = {}
            # Docs name their Xcode version; the Metal toolchain names the Xcode build
            version, build = str(props.get('XcodeVersion', '')), str(props.get('Build', ''))
            if version:
                other = bool(current_mm) and '.'.join(version.split('.')[:2]) != current_mm
                label = f'{what} for Xcode {version}'
            elif build and 'Metal' in what:
                other = bool(current_build) and build != current_build
                label = f'{what} (build {build})'
            else:
                other, label = False, what
            note = 'for another Xcode version' if other else ''
            items.append(Item('xcode_asset', label, path, size, idle_days(mtime(path), now), note,
                              flagged=other, extra={'xcode_version': version}))
    return sorted(items, key=lambda i: (not i.flagged, -i.size))


def check_docker(now):
    """Docker's reclaimable items if an engine is running, else the size of its data."""
    try:
        return [Item(**row) for row in docker_engine.check(now)]
    except Exception:
        return []


_update_cache = {'checked': 0.0, 'title': ''}


def _pending_update_title(now):
    """'macOS 27.3' if Software Update has one waiting. Asks Apple's servers, so it runs at
    most every UPDATE_CHECK_SECONDS."""
    if now - _update_cache['checked'] < UPDATE_CHECK_SECONDS:
        return _update_cache['title']
    try:
        out = subprocess.run(['softwareupdate', '--list'], capture_output=True, text=True,
                             timeout=120).stdout
        m = re.search(r'Title: (macOS[^,]*), Version: ([^,]+)', out)
        title = f'{m.group(1).strip()}' if m else ''
    except Exception:
        return _update_cache['title']
    _update_cache.update(checked=now, title=title)
    return title


def _load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(state):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, 'w') as f:
            json.dump(state, f)
    except OSError:
        pass


def check_system(now):
    """Size of the System, Preboot and Recovery volumes and whether an update is staged.
    The baseline is the smallest size seen with nothing staged, saved between runs."""
    total = 0
    try:
        info = plistlib.loads(subprocess.run(['diskutil', 'info', '-plist', '/'],
                                             capture_output=True).stdout)
        container = info.get('APFSContainerReference', '')
        lst = plistlib.loads(subprocess.run(['diskutil', 'apfs', 'list', '-plist', container],
                                            capture_output=True).stdout)
        for c in lst.get('Containers', []):
            for v in c.get('Volumes', []):
                if any(r in SYSTEM_VOLUME_ROLES for r in v.get('Roles', [])):
                    total += v.get('CapacityInUse', 0)
    except Exception:
        pass
    staged = False
    try:
        snaps = plistlib.loads(subprocess.run(['diskutil', 'apfs', 'listSnapshots', '-plist', '/'],
                                              capture_output=True).stdout)
        staged = any('MSUPrepareUpdate' in s.get('SnapshotName', '')
                     for s in snaps.get('Snapshots', []))
    except Exception:
        pass
    state = _load_state()
    baseline = state.get('system_baseline_bytes', 0)
    if total and not staged and (not baseline or total < baseline):
        baseline = total
        state['system_baseline_bytes'] = total
        _save_state(state)
    title = _pending_update_title(now) if staged else ''
    return SystemStatus(total, baseline, staged, title)


def scan():
    now = time.time()
    repos, build_dirs = walk_projects()
    devices, runtimes = check_simulators(now)
    return Report(
        derived_data=check_derived_data(now),
        archives=check_archives(now),
        simulators=devices,
        sim_junk=check_sim_junk(now),
        runtimes=runtimes,
        worktrees=check_worktrees(repos, now),
        build_dirs=check_build_dirs(build_dirs, now),
        caches=check_caches(now),
        downloads=check_downloads(now),
        export_temp=check_export_temp(now),
        xcode_assets=check_xcode_assets(now),
        docker=check_docker(now),
        temp=check_temp(now),
        system=check_system(now),
        trash_bytes=check_trash(),
        scanned_at=now,
    )


if __name__ == '__main__':
    t0 = time.time()
    report = scan()
    gb = lambda b: f'{b / 1e9:.1f} GB'
    for title, items in (('DerivedData', report.derived_data), ('Archives', report.archives),
                         ('Simulators', report.simulators), ('Simulator leftovers', report.sim_junk),
                         ('Worktrees', report.worktrees), ('Build folders', report.build_dirs),
                         ('Caches', report.caches), ('Downloads', report.downloads)):
        print(f'== {title}')
        for i in items:
            print(f'  {gb(i.size):>8}  {"*" if i.flagged else " "} {i.label}  ({i.note})')
    for title, items in (('Runtimes', report.runtimes), ('Xcode export leftovers', report.export_temp),
                         ('Xcode components', report.xcode_assets), ('Docker', report.docker)):
        print(f'== {title}')
        for i in items:
            print(f'  {gb(i.size):>8}  {"*" if i.flagged else " "} {i.label}  ({i.note})')
    t = report.temp
    print(f'== Temp: /private/tmp {gb(t.tmp_bytes)}, $TMPDIR {gb(t.user_temp_bytes)}, '
          f'swap {gb(t.swap_bytes)}, up {t.uptime_days:.1f}d, reboot due: {t.reboot_due}')
    s = report.system
    print(f'== System volumes {gb(s.volume_bytes)} (baseline {gb(s.baseline_bytes)}), '
          f'update staged: {s.update_staged} {s.update_title}, held {gb(s.held_bytes)}, '
          f'reboot due: {report.reboot_due}')
    print(f'== Trash: {"no access" if report.trash_bytes is None else gb(report.trash_bytes)}')
    print(f'cleanable {gb(report.cleanable_bytes)}, scan took {time.time() - t0:.1f}s')
