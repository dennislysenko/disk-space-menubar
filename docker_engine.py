"""Docker: what the running engine could give back, and what Docker apps keep on disk.

Talks to the engine's own API over its local socket, so it works the same for OrbStack,
Docker Desktop, Colima and Rancher Desktop and doesn't need the `docker` command. Never starts
an engine: when none is running, only the size of its disk file is reported.

Nothing inside Docker can go to the Trash. Removals never use force, so Docker itself refuses
anything that came into use since the scan, and volumes are never removed along with a container.
"""

import calendar
import http.client
import json
import os
import re
import socket
import subprocess
import time
from urllib.parse import quote, urlencode

HOME = os.path.expanduser('~')
KINDS = ('docker_cache', 'docker_images', 'docker_image', 'docker_container', 'docker_volume')
# The newest API whose /system/df still lists every image, container, volume and cache record
MAX_API = (1, 51)
MIN_ROW_BYTES = 10_000_000   # cache, image and leftover rows smaller than this aren't worth showing
MAX_ROWS = 40                # per kind
DAY = 86400

# key, name, bundle id, app, engine socket, disk files. Only stat() the disk files: macOS blocks
# apps from listing other apps' folders, but reading a known file's size is allowed.
APPS = [
    ('orbstack', 'OrbStack', 'dev.orbstack.OrbStack', 'OrbStack.app', '.orbstack/run/docker.sock',
     ['Library/Group Containers/HUAQ24HBR6.dev.orbstack/data/data.img.raw']),
    ('desktop', 'Docker Desktop', 'com.docker.docker', 'Docker.app', '.docker/run/docker.sock',
     ['Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw']),
    ('colima', 'Colima', '', '', '.colima/default/docker.sock',
     ['.colima/_lima/_disks/colima/datadisk', '.colima/_lima/colima/diffdisk']),
    ('rancher', 'Rancher Desktop', 'io.rancherdesktop.app', 'Rancher Desktop.app', '.rd/docker.sock',
     ['Library/Application Support/rancher-desktop/lima/0/diffdisk']),
]
# Folders only Docker Desktop uses. ~/.docker itself stays: its settings are shared with other engines
DESKTOP_LEFTOVERS = ['Library/Containers/com.docker.docker', 'Library/Application Support/Docker Desktop',
                     'Library/Caches/com.docker.docker', 'Library/Logs/Docker Desktop', '.docker/scout']


class DockerError(Exception):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


class _Conn(http.client.HTTPConnection):
    def __init__(self, sock_path, timeout):
        super().__init__('localhost', timeout=timeout)
        self.sock_path = sock_path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.sock_path)


def _call(sock_path, method, path, timeout=60):
    conn = _Conn(sock_path, timeout)
    try:
        conn.request(method, path)
        r = conn.getresponse()
        body = r.read()
    except (OSError, http.client.HTTPException) as e:
        raise DockerError(f"Docker isn't answering ({e})")
    finally:
        conn.close()
    try:
        data = json.loads(body) if body.strip() else None
    except ValueError:
        data = None
    if r.status >= 400:
        message = data.get('message') if isinstance(data, dict) else None
        raise DockerError(message or f'Docker error {r.status}', r.status)
    return data


def _api(sock_path):
    """'/v1.51' style prefix this engine understands."""
    version = str(_call(sock_path, 'GET', '/version', timeout=5).get('ApiVersion', '1.44'))
    try:
        parts = tuple(int(x) for x in version.split('.')[:2])
    except ValueError:
        parts = (1, 44)
    return '/v%d.%d' % min(parts, MAX_API)


def engines():
    """[(app, socket)] for engines that are running now. Local sockets only, never a remote host."""
    found, seen = [], set()
    for app in APPS:
        path = os.path.join(HOME, app[4])
        real = os.path.realpath(path)
        if real in seen or not os.path.exists(path):
            continue
        try:
            _call(path, 'GET', '/_ping', timeout=3)
        except DockerError:
            continue
        seen.add(real)
        found.append((app, path))
    return found


def _allocated(path):
    """Space a (sparse) disk file really takes."""
    try:
        return os.stat(path).st_blocks * 512
    except OSError:
        return 0


def disk_bytes(app):
    return sum(_allocated(os.path.join(HOME, p)) for p in app[5])


def _installed(app):
    return any(os.path.isdir(os.path.join(root, app[3]))
               for root in ('/Applications', os.path.join(HOME, 'Applications')))


def _ts(s):
    """Docker's '2026-12-10T00:28:33.04Z' or '...-05:00' as a unix time (0 if it never happened)."""
    m = re.match(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?', s or '')
    if not m or m.group(1).startswith('0001'):
        return 0
    t = calendar.timegm(time.strptime(m.group(1), '%Y-%m-%dT%H:%M:%S'))
    zone = m.group(2)
    if zone and zone != 'Z':
        offset = int(zone[1:3]) * 3600 + int(zone[4:6]) * 60
        t += offset if zone[0] == '-' else -offset
    return t


def _ago(ts, now):
    days = (now - ts) / DAY
    return 'today' if days < 1 else f'{days:.0f}d ago'


def _tags(image):
    return [t for t in image.get('RepoTags') or [] if t != '<none>:<none>']


def _unused_images(df):
    used = {c.get('ImageID') for c in df.get('Containers') or []}
    return [i for i in df.get('Images') or [] if i['Id'] not in used and (i.get('Containers') or 0) <= 0]


def _own_size(image):
    """What removing just this image frees: layers shared with other images stay."""
    return max(0, (image.get('Size') or 0) - max(0, image.get('SharedSize') or 0))


def _replaceable(sock_path, image):
    """True if the image came from a registry, or is an untagged leftover of an older build.
    An image built on this Mac can't be downloaded again."""
    if not _tags(image):
        return True
    try:
        info = _call(sock_path, 'GET', f'/images/{quote(image["Id"])}/json', timeout=10)
    except DockerError:
        return False
    if info.get('Identity'):
        return bool(info['Identity'].get('Pull')) and not info['Identity'].get('Build')
    # Older engines: only images from a registry have digests, except with the containerd
    # store (which has a Descriptor and gives digests to every image)
    return bool(info.get('RepoDigests')) and not info.get('Descriptor')


def _row(kind, label, size, note, ident, extra, idle=0, flagged=False):
    return {'kind': kind, 'label': label, 'path': '', 'size': int(size), 'idle_days': idle,
            'note': note, 'flagged': flagged, 'extra': dict(extra, identifier=ident)}


def _engine_rows(app, sock_path, now, name_engine):
    api = _api(sock_path)
    df = _call(sock_path, 'GET', api + '/system/df', timeout=90)
    key, where = app[0], f' · {app[1]}' if name_engine else ''
    base = {'engine': key}
    rows = []

    cache = sum(c.get('Size') or 0 for c in df.get('BuildCache') or []
                if not c.get('InUse') and not c.get('Shared'))
    if cache >= MIN_ROW_BYTES:
        rows.append(_row('docker_cache', 'Build cache', cache, 'rebuilds on your next build' + where,
                         key, base, flagged=True))

    pulled, built = [], []
    for image in _unused_images(df):
        (pulled if _replaceable(sock_path, image) else built).append(image)
    size = sum(_own_size(i) for i in pulled)
    if size >= MIN_ROW_BYTES:
        pulled.sort(key=lambda i: (not _tags(i), -_own_size(i)))
        first = (_tags(pulled[0]) or [''])[0]
        n = len(pulled)
        if not first:
            label = f'{n} untagged image' + ('s' if n > 1 else '')
        elif n == 1:
            label = first
        else:
            label = f'{first} and {n - 1} more unused image' + ('s' if n > 2 else '')
        rows.append(_row('docker_images', label, size,
                         'no container uses ' + ('it' if n == 1 else 'them') + ' · downloads again when needed' + where,
                         key, dict(base, ids=[i['Id'] for i in pulled]), flagged=True))
    for image in sorted(built, key=lambda i: -_own_size(i))[:MAX_ROWS]:
        if _own_size(image) >= MIN_ROW_BYTES:
            rows.append(_row('docker_image', _tags(image)[0], _own_size(image),
                             'unused image built on this Mac · only a rebuild brings it back' + where,
                             f'{key}:{_tags(image)[0]}', dict(base, ids=[image['Id']])))

    stopped = [c for c in df.get('Containers') or [] if c.get('State') in ('exited', 'created', 'dead')]
    for c in sorted(stopped, key=lambda c: -(c.get('SizeRw') or 0))[:MAX_ROWS]:
        try:
            state = _call(sock_path, 'GET', f'{api}/containers/{c["Id"]}/json', timeout=10).get('State') or {}
        except DockerError:
            state = {}
        ended = _ts(state.get('FinishedAt'))
        when = f'stopped {_ago(ended, now)}' if ended else f'never started, created {_ago(c.get("Created") or now, now)}'
        name = ((c.get('Names') or [''])[0]).lstrip('/') or c['Id'][:12]
        rows.append(_row('docker_container', name, c.get('SizeRw') or 0,
                         f'container {when} · files saved inside it go too' + where, f'{key}:{c["Id"]}',
                         dict(base, id=c['Id']), idle=(now - (ended or c.get('Created') or now)) / DAY))

    loose = [v for v in df.get('Volumes') or [] if (v.get('UsageData') or {}).get('RefCount') == 0]
    for v in sorted(loose, key=lambda v: -v['UsageData'].get('Size', 0))[:MAX_ROWS]:
        name = v['Name']
        label = f'Unnamed volume {name[:8]}' if re.fullmatch(r'[0-9a-f]{64}', name) else name
        made = _ts(v.get('CreatedAt'))
        rows.append(_row('docker_volume', label, max(0, v['UsageData'].get('Size', 0)),
                         'volume, not in use · may hold a database'
                         + (f' · created {_ago(made, now)}' if made else '') + where,
                         f'{key}:{name}', dict(base, name=name)))
    return rows


def _du(path):
    r = subprocess.run(['du', '-sk', path], capture_output=True, text=True)
    try:
        return int(r.stdout.split()[0]) * 1024
    except (IndexError, ValueError):
        return 0


def check(now):
    """Rows for the Docker category, as plain dicts."""
    running = engines()
    rows = []
    for app, sock_path in running:
        try:
            rows += _engine_rows(app, sock_path, now, len(running) > 1)
        except Exception as e:  # one engine misbehaving shouldn't cost the whole scan
            rows.append(_row('docker_data', f'{app[1]} data', disk_bytes(app),
                             f"couldn't read what's inside: {e}", app[0], {'app': app[2]}))
    on = {app[0] for app, _ in running}
    for app in APPS:
        size = disk_bytes(app)
        if app[0] in on or size < MIN_ROW_BYTES or (app[3] and not _installed(app)):
            continue
        rows.append(_row('docker_data', f'{app[1]} data', size,
                         f"{app[1]} isn't running · start it to see what's inside", app[0], {'app': app[2]}))
    desktop = APPS[1]
    if not _installed(desktop) and 'desktop' not in on:
        paths = [p for p in (os.path.join(HOME, r) for r in DESKTOP_LEFTOVERS) if os.path.isdir(p)]
        size = sum(_du(p) for p in paths)
        if size >= MIN_ROW_BYTES:
            has_disk = disk_bytes(desktop) > 0
            row = _row('docker_leftover', 'Docker Desktop leftovers', size,
                       'the app is gone · ' + ('its disk may still hold containers and databases' if has_disk
                                               else 'logs, settings and caches it left behind'),
                       'desktop', {'paths': paths, 'has_disk': has_disk})
            row['path'] = paths[0]
            rows.append(row)
    return rows


# --- removal -----------------------------------------------------------------

def disk_total():
    """Space all engines' disk files take; the change across a cleanup is what the Mac got back."""
    return sum(disk_bytes(app) for app in APPS)


def remove(kind, extra):
    """Remove one row for good. Returns (ok, error)."""
    sock_path = next((s for app, s in engines() if app[0] == extra.get('engine')), None)
    if not sock_path:
        return False, "Docker isn't running."
    try:
        api = _api(sock_path)
        if kind == 'docker_cache':
            _call(sock_path, 'POST', api + '/build/prune?' + urlencode({'all': 'true'}), timeout=600)
        elif kind == 'docker_container':
            _call(sock_path, 'DELETE', f'{api}/containers/{quote(extra["id"])}', timeout=120)
        elif kind == 'docker_volume':
            _call(sock_path, 'DELETE', f'{api}/volumes/{quote(extra["name"], safe="")}', timeout=120)
        elif kind in ('docker_image', 'docker_images'):
            return _remove_images(sock_path, api, extra.get('ids') or [])
        else:
            return False, f'unknown Docker item {kind}'
    except DockerError as e:
        if e.status == 404:
            return True, ''  # already gone
        if e.status == 409:  # Docker's own wording is a wall of ids
            return False, {'docker_container': "it's running again, so it was kept",
                           'docker_volume': 'a container uses it, so it was kept'}.get(kind, str(e))
        return False, str(e)
    return True, ''


def _remove_images(sock_path, api, ids):
    # Look again: a container may have started from one of these since the scan
    df = _call(sock_path, 'GET', api + '/system/df', timeout=90)
    unused = {i['Id']: i for i in _unused_images(df)}
    present = {i['Id'] for i in df.get('Images') or []}
    failed, error = 0, ''
    for image_id in ids:
        if image_id not in present:
            continue
        if image_id not in unused:
            failed, error = failed + 1, 'a container uses it now'
            continue
        # By tag, since Docker won't delete an image with several tags by id without force
        for ref in _tags(unused[image_id]) or [image_id]:
            try:
                _call(sock_path, 'DELETE', f'{api}/images/{quote(ref, safe="")}', timeout=300)
            except DockerError as e:
                failed, error = failed + 1, str(e)
    if failed:
        return False, f'{failed} of {len(ids)} not removed: {error}' if len(ids) > 1 else error
    return True, ''
