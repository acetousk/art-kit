#!/usr/bin/env python3
"""Recursive kernel-inotify watcher that runs art-kit-backup on file create/edit/move/delete.

Zero external packages, zero polling when idle (blocks in select() on the inotify fd).
"""
import argparse, ctypes, os, select, struct, subprocess, sys, time

IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ISDIR = 0x40000000
IN_CLOEXEC = 0x00080000
IN_NONBLOCK = 0x00000800

WATCH_MASK = (IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO |
              IN_CREATE | IN_DELETE | IN_DELETE_SELF | IN_MOVE_SELF)

SKIP_DIRS = {'.cache', '.tresorit', '.local', '.config', '.var', '.dbus', '.gnupg', '.pki', 'Library', '.History', '.Trash'}
EVENT_HDR = struct.Struct('iIII')


def is_temp_name(name):
    """Ignore editor/toolkit temporary files until the final save/rename lands."""
    if not name:
        return False
    return (name.startswith(('.goutputstream-', '.~lock.', '#')) or
            name.endswith(('.tmp', '.part', '.swp', '.swx', '~')))


class InotifyWatcher:
    def __init__(self, recursive_roots=(), shallow_roots=()):
        self.libc = ctypes.CDLL('libc.so.6', use_errno=True)
        self.fd = self.libc.inotify_init1(IN_CLOEXEC | IN_NONBLOCK)
        if self.fd < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        self.recursive_roots = [os.path.realpath(p) for p in recursive_roots]
        self.shallow_roots = [os.path.realpath(p) for p in shallow_roots]
        self.wd_to_path = {}
        self.path_to_wd = {}
        self.sync_watches()

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def _add_dir(self, path):
        path = os.path.realpath(path)
        if path in self.path_to_wd or not os.path.isdir(path) or os.path.islink(path):
            return
        wd = self.libc.inotify_add_watch(self.fd, os.fsencode(path), WATCH_MASK)
        if wd >= 0:
            self.wd_to_path[wd] = path
            self.path_to_wd[path] = wd

    def _add_tree(self, root):
        if not os.path.isdir(root):
            return
        for cur, dirs, _ in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(cur, d))]
            self._add_dir(cur)

    def sync_watches(self):
        for r in self.shallow_roots:
            self._add_dir(r)
        for r in self.recursive_roots:
            self._add_tree(r)

    def _is_under_recursive(self, path):
        return any(path == r or path.startswith(r + os.sep) for r in self.recursive_roots)

    def read_events(self):
        """Read all queued inotify events; return True if any non-temp file changed."""
        changed = False
        while True:
            try:
                buf = os.read(self.fd, 65536)
            except BlockingIOError:
                break
            if not buf:
                break
            off = 0
            while off + EVENT_HDR.size <= len(buf):
                wd, mask, _cookie, length = EVENT_HDR.unpack_from(buf, off)
                off += EVENT_HDR.size
                raw = buf[off:off + length].split(b'\x00', 1)[0]
                off += length
                name = os.fsdecode(raw)
                if mask & IN_Q_OVERFLOW:
                    self.sync_watches()
                    changed = True
                    continue
                if mask & IN_IGNORED:
                    old = self.wd_to_path.pop(wd, None)
                    if old:
                        self.path_to_wd.pop(old, None)
                    continue
                base = self.wd_to_path.get(wd)
                if not base:
                    continue
                if name in SKIP_DIRS or is_temp_name(name):
                    continue
                full = os.path.join(base, name) if name else base
                if (mask & IN_ISDIR) and (mask & (IN_CREATE | IN_MOVED_TO)):
                    if self._is_under_recursive(full):
                        self._add_tree(full)
                if mask & (IN_CLOSE_WRITE | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE | IN_DELETE_SELF | IN_MOVE_SELF):
                    changed = True
        return changed


def watch_loop(recursive_roots, shallow_roots, command, debounce=1.0, max_wait=5.0):
    watcher = InotifyWatcher(recursive_roots, shallow_roots)
    try:
        while True:
            select.select([watcher.fd], [], [])
            if not watcher.read_events():
                continue
            deadline = time.monotonic() + max_wait
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                r, _, _ = select.select([watcher.fd], [], [], min(debounce, rem))
                if not r:
                    break
                watcher.read_events()
            watcher.sync_watches()
            subprocess.run(command, check=False)
    finally:
        watcher.close()


def main():
    ap = argparse.ArgumentParser(description='Trigger backup immediately on file create/edit/move/delete.')
    ap.add_argument('--recursive', action='append', default=[], help='Directory to watch recursively')
    ap.add_argument('--shallow', action='append', default=[], help='Directory to watch top-level only')
    ap.add_argument('--debounce', type=float, default=1.0, help='Quiet period in seconds before running backup')
    ap.add_argument('command', nargs='+', help='Command to run on change')
    args = ap.parse_args()
    watch_loop(args.recursive, args.shallow, args.command, debounce=args.debounce)


if __name__ == '__main__':
    main()
