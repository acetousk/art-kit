#!/usr/bin/env python3
"""Root-owned SSH/rsync backup runner for Art Kit (alternative to Tresorit).

Configured via root-only /etc/art-kit/backup.conf (mode 600). Does nothing when absent.
Syncs /home/$KID (excluding Library and caches) plus non-secret kiosk /etc configs, and
updates /run/art-kit/backup-state ("ok|sync|fail <ISO-time> [reason]") for the dock.
"""
import datetime, os, subprocess, sys, tarfile, tempfile, time

CONF_PATH = os.environ.get('ART_KIT_BACKUP_CONF', '/etc/art-kit/backup.conf')
STATE_PATH = os.environ.get('ART_KIT_BACKUP_STATE', '/run/art-kit/backup-state')

ETC_PATHS = [
    '/etc/gdm/custom.conf',
    '/etc/systemd/user',
    '/etc/dconf/db/local.d',
    '/etc/dconf/profile/user',
    '/etc/sysctl.d/90-kiosk.conf',
    '/etc/systemd/logind.conf.d/kiosk.conf',
    '/etc/modprobe.d/kiosk-usb.conf',
    '/etc/rpm/macros.kiosk',
    '/etc/xdg/kritarc',
    '/etc/nftables/kiosk.nft',
    '/etc/sysconfig/nftables.conf',
    '/etc/dnf/automatic.conf',
    '/etc/polkit-1/rules.d/90-artkit-power.rules',
    '/etc/polkit-1/rules.d/90-artkit-wifi.rules',
    '/usr/local/share/gnome-kiosk/window-config.ini',
]

try:
    sys.path.insert(0, '/opt/art-kit/dock')
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dock'))
    import telemetry as _telemetry
except ImportError:
    _telemetry = None


def load_conf(path=CONF_PATH):
    cfg = {}
    if not os.path.isfile(path):
        return cfg
    with open(path, encoding='utf-8') as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def write_state(word, reason='', state_path=STATE_PATH):
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    ts = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec='seconds')
    line = ('%s %s %s\n' % (word, ts, reason.strip())) if reason.strip() else ('%s %s\n' % (word, ts))
    tmp = state_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(line)
    os.chmod(tmp, 0o644)
    os.replace(tmp, state_path)


def build_ssh_cmd(cfg):
    parts = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-o', 'StrictHostKeyChecking=accept-new']
    key = cfg.get('BACKUP_SSH_KEY', '').strip()
    if key:
        parts += ['-i', key]
    return ' '.join(parts)


def make_etc_archive(dst_tar, paths=ETC_PATHS):
    with tarfile.open(dst_tar, 'w:gz') as tf:
        for p in paths:
            if os.path.exists(p):
                tf.add(p, arcname=p.lstrip('/'))


def _emit(ok, duration_ms, reason=''):
    if _telemetry is not None:
        _telemetry.emit('backup', 'run', severity='INFO' if ok else 'WARN',
                        attrs={'ok': ok, 'reason': reason[:120]},
                        duration_ms=duration_ms, code='A04' if ok else 'E03')


def _default_runner(argv, timeout=300):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def run_backup(conf_path=CONF_PATH, state_path=STATE_PATH, runner=_default_runner):
    cfg = load_conf(conf_path)
    dest = cfg.get('BACKUP_DEST', '').strip().rstrip('/')
    if not dest:
        return 0
    kid = cfg.get('BACKUP_KID', '').strip() or os.environ.get('ART_KIT_KID', '').strip()
    home_src = cfg.get('BACKUP_SRC', '').strip() or (('/home/' + kid) if kid else '')
    if not home_src or not os.path.isdir(home_src):
        write_state('fail', 'missing source dir', state_path=state_path)
        return 1
    ssh_cmd = build_ssh_cmd(cfg)
    t0 = time.monotonic()
    write_state('sync', state_path=state_path)
    try:
        # 1. Sync kid home (excluding Library symlink/dir and transient caches).
        r = runner([
            'rsync', '-a', '--delete', '--timeout=30',
            '--exclude=Library', '--exclude=.cache/', '--exclude=.local/share/Trash/',
            '-e', ssh_cmd,
            home_src.rstrip('/') + '/', dest + '/home/',
        ])
        if r.returncode != 0:
            err = (r.stderr or r.stdout or 'rsync failed').strip().splitlines()[-1][:120]
            write_state('fail', err, state_path=state_path)
            _emit(False, (time.monotonic() - t0) * 1000, err)
            return 1
        # 2. Sync non-secret kiosk /etc archive.
        with tempfile.TemporaryDirectory() as td:
            arc = os.path.join(td, 'etc.tar.gz')
            make_etc_archive(arc)
            r2 = runner(['rsync', '-a', '--timeout=30', '-e', ssh_cmd, arc, dest + '/etc.tar.gz'])
            if r2.returncode != 0:
                err = (r2.stderr or r2.stdout or 'etc sync failed').strip().splitlines()[-1][:120]
                write_state('fail', err, state_path=state_path)
                _emit(False, (time.monotonic() - t0) * 1000, err)
                return 1
        # 3. Optional From Family sync (safe file types only, read-only for kid).
        ff_src = cfg.get('BACKUP_FROM_FAMILY_SRC', '').strip()
        if ff_src and kid:
            ff_dst = '/var/lib/art-kit/Library/From Family'
            os.makedirs(ff_dst, exist_ok=True)
            runner([
                'rsync', '-rt', '--delete', '--delete-excluded', '--prune-empty-dirs', '--timeout=30',
                '--exclude=.*', '--include=*/',
                '--include=*.[pP][nN][gG]', '--include=*.[jJ][pP][gG]', '--include=*.[jJ][pP][eE][gG]',
                '--include=*.[pP][dD][fF]', '--include=*.[tT][xX][tT]', '--exclude=*',
                '-e', ssh_cmd, ff_src.rstrip('/') + '/', ff_dst + '/',
            ])
        write_state('ok', state_path=state_path)
        _emit(True, (time.monotonic() - t0) * 1000)
        return 0
    except (OSError, subprocess.SubprocessError) as exc:
        err = str(exc)[:120]
        write_state('fail', err, state_path=state_path)
        _emit(False, (time.monotonic() - t0) * 1000, err)
        return 1


if __name__ == '__main__':
    sys.exit(run_backup())
