"""JSON backend for the Disk Space app. Runs on the Python that ships with macOS
(standard library only), so there's no virtualenv to break.

    python3 backend.py scan [--skip-downloads] [--skip-trash]   -> report JSON on stdout
    python3 backend.py act < items.json                          -> results JSON
    python3 backend.py update-check                              -> update info JSON
    python3 backend.py update-apply                              -> {"ok", "message"}

The Swift app runs these as child processes, so macOS asks for (and remembers) privacy
permissions on behalf of Disk Space.app, not Python.
"""

import json
import math
import os
import shutil
import subprocess
import sys
import time

import docker_engine
import updater
import watchers

# Caches that are safe to clear and come back by themselves on next use
SAFE_CACHES = ('org.swift.swiftpm', 'Homebrew', 'pip', 'Yarn', 'CocoaPods', 'ms-playwright',
               '.npm', 'pnpm/store', 'go-build', 'uv')

CATEGORIES = [
    # (id, title, icon) in no particular order: the UI sorts by size
    ('derived_data', 'DerivedData', 'hammer'),
    ('simulators', 'Simulators & runtimes', 'smartphone'),
    ('xcode', 'Xcode components', 'package'),
    ('worktrees', 'Stale worktrees', 'git-branch'),
    ('caches', 'Big caches', 'database'),
    ('docker', 'Docker', 'container'),
    ('archives', 'Xcode archives', 'archive'),
    ('build_dirs', 'Stray build folders', 'folder'),
    ('downloads', 'Downloads', 'download'),
    ('temp', 'Xcode export leftovers', 'clock'),
]


def _recommended(item):
    """Items that are safe to remove without a second thought: they rebuild or re-download."""
    k = item.kind
    if k == 'archive':
        return False  # needed to symbolicate crash reports; always a judgment call
    if k in ('derived_data', 'build_dir'):
        return item.flagged
    if k in ('sim_junk', 'export_temp'):
        return True
    if k == 'simulator':
        return bool(item.extra.get('unavailable'))
    if k == 'runtime':
        return item.note.startswith('0 devices')
    if k == 'cache':
        return any(item.path.endswith(c) for c in SAFE_CACHES)
    if k in ('docker_cache', 'docker_images'):
        return True  # images from a registry only; ones built here, containers and volumes never are
    if k == 'download':
        return item.note.startswith('zip already unpacked')
    return False


def _warn(item):
    """Worth a second look before removing (shown in amber)."""
    e = item.extra
    if item.kind == 'worktree':
        return bool(e.get('dirty') or e.get('local_only') or e.get('unpushed'))
    if item.kind == 'xcode_asset':
        return item.flagged
    if item.kind == 'docker_volume':
        return True
    if item.kind == 'docker_leftover':
        return bool(e.get('has_disk'))
    if item.kind == 'cache':
        return 'playwright-mcp' in item.path or 'logins' in item.note
    return False


def _action(item):
    if item.kind in ('xcode_asset', 'docker_data'):
        return 'info'
    if item.kind in ('simulator', 'runtime') or item.kind in docker_engine.KINDS or item.extra.get('command'):
        return 'permanent'
    return 'trash'


def _item_json(item):
    idle = item.idle_days
    return {
        'id': f'{item.kind}:{item.extra.get("udid") or item.extra.get("identifier") or item.path}',
        'kind': item.kind, 'label': item.label, 'path': item.path, 'size': item.size,
        'idle_days': None if (idle is None or math.isinf(idle)) else round(idle, 1),
        'note': item.note, 'flagged': item.flagged, 'warn': _warn(item),
        'recommended': _recommended(item), 'action': _action(item), 'extra': item.extra,
    }


def scan(skip_downloads=False, skip_trash=False):
    if skip_downloads:
        watchers.check_downloads = lambda now: []
    if skip_trash:
        watchers.check_trash = lambda: None
    r = watchers.scan()
    groups = {
        'derived_data': r.derived_data,
        'simulators': r.simulators + r.runtimes + r.sim_junk,
        'xcode': r.xcode_assets,
        'worktrees': r.worktrees,
        'caches': r.caches,
        'archives': r.archives,
        'build_dirs': r.build_dirs,
        'downloads': r.downloads,
        'docker': r.docker,
        'temp': r.export_temp,
    }
    cats = []
    for cid, title, icon in CATEGORIES:
        items = [_item_json(i) for i in groups[cid]]
        if items:
            cats.append({'id': cid, 'title': title, 'icon': icon, 'items': items,
                         'info_only': cid == 'xcode'})
    t, s = r.temp, r.system
    du = shutil.disk_usage('/')
    return {
        'scanned_at': r.scanned_at,
        'disk': {'total': du.total, 'free': du.free},
        'categories': cats,
        'temp': {'tmp': t.tmp_bytes, 'user_temp': t.user_temp_bytes, 'swap': t.swap_bytes,
                 'uptime_days': round(t.uptime_days, 1)},
        'system': {'update_staged': s.update_staged, 'update_title': s.update_title,
                   'held': s.held_bytes, 'volumes': s.volume_bytes},
        'reboot_due': r.reboot_due,
        'trash': r.trash_bytes,
        'cleanable': sum(i['size'] for c in cats if not c['info_only'] for i in c['items'] if i['recommended']),
    }


# --- cleanup actions ---------------------------------------------------------

def _trash(path):
    """Move to the Trash (Put Back works), never a permanent delete."""
    if os.path.exists('/usr/bin/trash'):
        r = subprocess.run(['/usr/bin/trash', path], capture_output=True, text=True)
        return r.returncode == 0, r.stderr.strip()
    script = f'tell application "Finder" to delete POSIX file {json.dumps(path)}'
    r = subprocess.run(['osascript', '-e', script], capture_output=True, text=True)
    return r.returncode == 0, r.stderr.strip()


def _booted(udid):
    out = subprocess.run(['xcrun', 'simctl', 'list', 'devices'], capture_output=True, text=True).stdout
    return f'({udid}) (Booted)' in out


def act_one(it):
    kind, path, extra = it['kind'], it['path'], it.get('extra') or {}
    if kind == 'xcode_asset':
        return False, 'macOS protects these. Remove them in Xcode › Settings › Components.'
    if kind == 'docker_data':
        return False, 'Start Docker to see what can be removed.'
    if kind in docker_engine.KINDS:
        return docker_engine.remove(kind, extra)
    if kind == 'docker_leftover':
        for p in extra.get('paths', []):
            if os.path.lexists(p):
                ok, err = _trash(p)
                if not ok:
                    return False, err
        return True, ''
    if kind in ('simulator', 'sim_junk') and _booted(extra.get('udid', '')):
        return False, 'That simulator is running. Shut it down first.'
    if kind == 'simulator':
        verb = 'erase' if it.get('erase') else 'delete'
        r = subprocess.run(['xcrun', 'simctl', verb, extra['udid']], capture_output=True, text=True)
        return r.returncode == 0, r.stderr.strip()
    if kind == 'runtime':
        r = subprocess.run(['xcrun', 'simctl', 'runtime', 'delete', extra['identifier']],
                           capture_output=True, text=True)
        return r.returncode == 0, r.stderr.strip()
    if kind == 'sim_junk':
        for p in extra.get('paths', []):
            ok, err = _trash(p)
            if not ok:
                return False, err
            if p.endswith('/Dead'):
                os.makedirs(p, exist_ok=True)  # containermanagerd expects the folder
        return True, ''
    if kind == 'worktree':
        # Folder to the Trash, then git forgets it; the branch stays in the repo
        if os.path.isdir(path):
            ok, err = _trash(path)
            if not ok:
                return False, err
        r = subprocess.run(['git', '-C', extra['repo'], 'worktree', 'prune'],
                           capture_output=True, text=True)
        return r.returncode == 0, r.stderr.strip()
    if kind == 'export_temp' and watchers._open_under(path):
        return False, 'An export is still using it.'
    if extra.get('command'):
        r = subprocess.run(extra['command'], capture_output=True, text=True, cwd=watchers.HOME)
        return r.returncode == 0, (r.stderr or r.stdout).strip()[-300:]
    if not os.path.lexists(path):
        return True, ''
    return _trash(path)


def _docker_freed(before, removed):
    """What the Mac really got back. Docker shrinks its disk file on its own schedule: OrbStack
    took about 25 s in testing, so wait for that after a big removal but not after a small one."""
    freed, quiet = 0, 0
    for _ in range(35 if removed >= 50_000_000 else 3):
        time.sleep(1)
        now = max(0, before - docker_engine.disk_total())
        quiet = quiet + 1 if now == freed else 0
        freed = now
        if quiet >= 3 and freed >= removed / 2:
            break
    return freed


def act(items):
    results = []
    # Containers first: that's what lets go of the images and volumes picked with them
    items = sorted(items, key=lambda it: it['kind'] != 'docker_container')
    docker_before = docker_engine.disk_total() if any(it['kind'] in docker_engine.KINDS for it in items) else 0
    for it in items:
        try:
            ok, err = act_one(it)
        except Exception as e:  # report and keep going with the rest
            ok, err = False, str(e)
        results.append({'id': it.get('id'), 'label': it.get('label'), 'ok': ok, 'error': err,
                        'size': it.get('size', 0), 'trashed': ok and it.get('action') == 'trash'})
    done = [r for r, it in zip(results, items) if r['ok'] and it['kind'] in docker_engine.KINDS]
    if done:
        freed = _docker_freed(docker_before, sum(r['size'] or 0 for r in done))
        for i, r in enumerate(done):
            r.update(docker=True, freed=0 if i else freed)
    return {'results': results}


def main(argv):
    cmd = argv[1] if len(argv) > 1 else 'scan'
    if cmd == 'scan':
        out = scan('--skip-downloads' in argv, '--skip-trash' in argv)
    elif cmd == 'act':
        out = act(json.load(sys.stdin))
    elif cmd == 'update-check':
        out = updater.check() or {'available': False, 'unreachable': True}
    elif cmd == 'update-apply':
        ok, message = updater.apply()
        out = {'ok': ok, 'message': message}
    else:
        out = {'error': f'unknown command {cmd}'}
    json.dump(out, sys.stdout, default=str)


if __name__ == '__main__':
    main(sys.argv)
