"""Updates from GitHub. Every push to main is a release: this copy has an update when
origin/main has commits that HEAD doesn't contain.

check() only reads (ls-remote, plus a fetch of main when its commit isn't here yet).
apply() fast-forwards main, refreshes dependencies and restarts the service. It refuses
on any other branch or with local changes, so a developer checkout is never rewritten.
"""

import os
import subprocess

REPO = os.path.dirname(os.path.abspath(__file__))
BRANCH = 'main'


def _git(*args, timeout=60):
    return subprocess.run(['git', '-C', REPO, *args], capture_output=True, text=True,
                          timeout=timeout)


def check():
    """{'available', 'behind', 'commits', 'can_apply', 'why_not'}, or None if GitHub
    couldn't be reached."""
    try:
        r = _git('ls-remote', 'origin', f'refs/heads/{BRANCH}', timeout=30)
        remote = r.stdout.split()[0] if r.returncode == 0 and r.stdout.strip() else ''
        if not remote:
            return None
        if _git('cat-file', '-e', f'{remote}^{{commit}}').returncode != 0:
            if _git('fetch', '-q', 'origin', BRANCH, timeout=120).returncode != 0:
                return None
        available = _git('merge-base', '--is-ancestor', remote, 'HEAD').returncode != 0
        commits = _git('log', '--format=%s', f'HEAD..{remote}').stdout.splitlines()
        branch = _git('rev-parse', '--abbrev-ref', 'HEAD').stdout.strip()
        dirty = bool(_git('status', '--porcelain', '--untracked-files=no').stdout.strip())
        why_not = ''
        if branch != BRANCH:
            why_not = f"This copy is on branch '{branch}', not {BRANCH}; update it with git."
        elif dirty:
            why_not = "This copy has local changes; commit or stash them, then update."
        return {'available': available, 'behind': len(commits), 'commits': commits,
                'remote': remote, 'can_apply': not why_not, 'why_not': why_not}
    except Exception:
        return None


def apply():
    """Fast-forward to origin/main, refresh dependencies, then restart in the background.
    Returns (ok, message)."""
    before = _git('rev-parse', 'HEAD').stdout.strip()
    r = _git('pull', '--ff-only', 'origin', BRANCH, timeout=180)
    if r.returncode != 0:
        return False, f"git pull failed: {r.stderr.strip()}"
    venv = os.path.join(REPO, 'venv')
    pip = os.path.join(venv, 'bin', 'pip')
    # A Homebrew Python upgrade leaves the venv pointing at a Python that's gone: rebuild it
    if os.path.isdir(venv) and subprocess.run([os.path.join(venv, 'bin', 'python3'), '-c', ''],
                                              capture_output=True).returncode != 0:
        r = subprocess.run(['python3', '-m', 'venv', '--clear', venv], capture_output=True, text=True)
        if r.returncode != 0:
            return False, f"rebuilding the Python environment failed: {r.stderr.strip()}"
    if os.path.exists(pip):
        r = subprocess.run([pip, 'install', '-q', '-r', os.path.join(REPO, 'requirements.txt')],
                           capture_output=True, text=True)
        if r.returncode != 0:
            return False, f"pip install failed: {r.stderr.strip()}"
    # A changed launcher means the .app must be rebuilt (install.sh also restarts)
    changed = _git('diff', '--name-only', before, 'HEAD').stdout.splitlines()
    rebuild = any(p.startswith('launcher/') or p in ('install.sh', 'com.diskspace.menubar.plist')
                  for p in changed)
    script = 'install.sh' if rebuild else 'restart_service.sh'
    subprocess.Popen(f"sleep 1 && '{os.path.join(REPO, script)}' >/dev/null 2>&1",
                     shell=True, start_new_session=True)
    note = " The app was rebuilt, so macOS may ask for its permissions again." if rebuild else ""
    return True, f"Updated; restarting now.{note}"


if __name__ == '__main__':
    print(check())
