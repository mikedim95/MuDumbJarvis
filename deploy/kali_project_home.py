"""Manage project directories on the standalone Kali sandbox's Docker volume."""
import fcntl
import os
from pathlib import Path
import shutil
import sys
import unicodedata
from uuid import UUID


VOLUME = 'kali-cli-sandbox-home'
REGISTRY = '.jarvis-projects'


def project_key(company, mission):
    return f'{UUID(company)}.{UUID(mission)}'


def folder_name(title):
    title = unicodedata.normalize('NFC', title)
    title = ''.join('-' if c in '/\\' or unicodedata.category(c).startswith('C') else c for c in title)
    title = ' '.join(title.split()).strip(' .')
    return title.encode()[:180].decode(errors='ignore').rstrip(' .') or 'Project'


def manage(home, action, company, mission, title='', identifier=''):
    key = project_key(company, mission)
    registry = home / REGISTRY
    if action == 'remove' and not registry.exists():
        return
    registry.mkdir(mode=0o700, exist_ok=True)
    if registry.is_symlink() or not registry.is_dir():
        raise ValueError('Invalid Kali project directory registry.')
    record = registry / key
    with (registry / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not os.path.lexists(record):
            if action == 'remove':
                return
            base = folder_name(title)
            suffix = folder_name(identifier).encode()[:34].decode(errors='ignore') if identifier else mission[:8]
            name = base
            # A prior creation may have reserved its name just before a restart.
            reserved = {os.readlink(p) for p in registry.iterdir() if p.is_symlink()}
            counter = 0
            while os.path.lexists(home / name) or '../' + name in reserved:
                counter += 1
                extra = '' if counter == 1 else '-' + str(counter)
                name = f'{base} ({suffix}{extra})'
            record.symlink_to('../' + name)
        target = os.readlink(record)
        name = target.removeprefix('../')
        if target != '../' + name or not name or '/' in name or name.startswith('.'):
            raise ValueError('Invalid Kali project directory reference.')
        directory = home / name
        if directory.is_symlink():
            raise ValueError('A different link occupies the Kali project directory.')
        if action == 'remove':
            if directory.exists():
                shutil.rmtree(directory)
            record.unlink()
        else:
            directory.mkdir(mode=0o700, exist_ok=True)
            os.chown(directory, 1000, 1000, follow_symlinks=False)
        return name


if __name__ == '__main__':
    action, company, mission, *details = sys.argv[1:]
    if action not in ('create', 'remove'):
        raise SystemExit('Unknown project folder operation.')
    print(manage(Path('/home/kali'), action, company, mission, *details) or '')
