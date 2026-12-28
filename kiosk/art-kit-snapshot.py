#!/usr/bin/env python3
"""Save previous versions of changed/deleted files under ~/Art into ~/Art/.History/.

Runs right before rsync mirrors /home/$KID into /home/$ADMIN/Backup so that:
  1. Every overwritten or deleted file's previous state is preserved locally in ~/Art/.History/
     (accessible in the kiosk's My Art -> History UI).
  2. The very next rsync immediately mirrors both the new file AND the .History/ snapshot into
     Tresorit Backup for cloud durability even if the laptop completely fails.
"""
import argparse, datetime, os, shutil, sys

SKIP_TOP = {'.History', '.Trash'}
MAX_PER_FILE = 15
MAX_TOTAL_BYTES = 500 * 1024 * 1024  # 500 MiB local history cap (Tresorit also keeps cloud history)


def _walk_files(root):
    out = {}
    if not os.path.isdir(root):
        return out
    for cur, dirs, files in os.walk(root, followlinks=False):
        rel_dir = os.path.relpath(cur, root)
        if rel_dir == '.':
            dirs[:] = [d for d in dirs if d not in SKIP_TOP and not os.path.islink(os.path.join(cur, d))]
        else:
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(cur, d))]
        for name in files:
            if name.endswith(('.tmp', '.part', '.swp', '.swx')) or name.startswith('.goutputstream-'):
                continue
            full = os.path.join(cur, name)
            if os.path.islink(full):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            if st.st_size == 0:
                continue
            rel = os.path.relpath(full, root)
            out[rel] = (full, st.st_size, int(st.st_mtime))
    return out


def _chown_tree(path, uid, gid):
    if uid is None or gid is None or os.geteuid() != 0:
        return
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass


def _makedirs_owned(path, stop_at, uid, gid):
    os.makedirs(path, exist_ok=True)
    cur = path
    while cur and cur != stop_at and cur.startswith(stop_at + os.sep):
        _chown_tree(cur, uid, gid)
        cur = os.path.dirname(cur)
    _chown_tree(stop_at, uid, gid)


def snapshot_changed(src_art, prev_art, uid=None, gid=None, max_per_file=MAX_PER_FILE, max_total_bytes=MAX_TOTAL_BYTES):
    """Copy previous versions of modified or deleted files from prev_art into src_art/.History/."""
    if not os.path.isdir(src_art) or not os.path.isdir(prev_art):
        return 0
    cur_files = _walk_files(src_art)
    prev_files = _walk_files(prev_art)
    hist_root = os.path.join(src_art, '.History')
    created = 0

    for rel, (prev_path, prev_sz, prev_mt) in prev_files.items():
        cur = cur_files.get(rel)
        # Snapshot only if the file was modified (size or mtime changed) or deleted.
        if cur is not None and cur[1] == prev_sz and cur[2] == prev_mt:
            continue
        bucket = os.path.join(hist_root, rel)
        _makedirs_owned(bucket, src_art, uid, gid)
        ext = os.path.splitext(rel)[1]
        stamp = datetime.datetime.fromtimestamp(prev_mt).strftime('%Y-%m-%d_%H-%M-%S')
        dst = os.path.join(bucket, stamp + ext)
        if not os.path.exists(dst):
            tmp = dst + '.snap.tmp'
            try:
                shutil.copy2(prev_path, tmp)
                os.chmod(tmp, 0o644)
                _chown_tree(tmp, uid, gid)
                os.replace(tmp, dst)
                created += 1
            except OSError:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                continue
        # Keep only the newest max_per_file versions for this file.
        try:
            snaps = sorted(
                (os.path.join(bucket, n) for n in os.listdir(bucket) if not n.endswith('.snap.tmp')),
                key=lambda p: os.path.getmtime(p),
                reverse=True,
            )
            for old in snaps[max_per_file:]:
                os.remove(old)
        except OSError:
            pass

    # Enforce overall size budget across .History/ (delete oldest snapshots first).
    if os.path.isdir(hist_root):
        all_snaps = []
        total = 0
        for r, _, fs in os.walk(hist_root):
            for n in fs:
                p = os.path.join(r, n)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                all_snaps.append((st.st_mtime, st.st_size, p))
                total += st.st_size
        if total > max_total_bytes:
            all_snaps.sort()  # oldest first
            for _, sz, p in all_snaps:
                if total <= max_total_bytes:
                    break
                try:
                    os.remove(p)
                    total -= sz
                except OSError:
                    pass
    return created


def main():
    ap = argparse.ArgumentParser(description='Snapshot previous versions of changed Art files into ~/Art/.History.')
    ap.add_argument('src_art', help='Live kid Art directory (e.g. /home/kid/Art)')
    ap.add_argument('prev_art', help='Previous mirrored Art directory (e.g. /home/admin/Backup/Art)')
    ap.add_argument('--uid', type=int, default=None)
    ap.add_argument('--gid', type=int, default=None)
    args = ap.parse_args()
    snapshot_changed(args.src_art, args.prev_art, uid=args.uid, gid=args.gid)


if __name__ == '__main__':
    main()
