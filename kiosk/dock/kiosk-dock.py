#!/usr/bin/env python3
"""Art Kit dock and tool dialogs (labwc / Wayland layer-shell with gnome-kiosk fallback).

Dock bar: Krita, 3D Home, Blender, Library, Files, Split, compact status, and ☰ Menu dropdown.
Dialogs run under org.artkit.Dialog so they open as normal floating windows with large touch targets:
  --menu     Unified dropdown menu (Wi-Fi, Backup, Open Apps & Memory, Report, Power)
  --wifi     Touch/stylus Wi-Fi scanner and connector (NetworkManager via polkit)
  --files    My Art file manager scoped strictly to ~/Art (open in Krita / 3D Home / Blender)
  --report   Problem reporter with automatic AppReportV1 event trail + repro bundle
  --memory   Memory guard dialog when RAM is too low to open another app safely
"""
import ctypes, datetime, json, os, re, shutil, subprocess, sys, threading, time

# Preload libgtk4-layer-shell before GTK so layer-shell exclusive zone works under labwc.
try:
    ctypes.CDLL('libgtk4-layer-shell.so.0')
except OSError:
    pass

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk

try:
    gi.require_version('Gtk4LayerShell', '1.0')
    from gi.repository import Gtk4LayerShell as LayerShell
except (ValueError, ImportError):
    LayerShell = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import telemetry

HEIGHT = 96  # logical pixels; matches set-height in window-config.ini
TITLE_H = 62  # fallback titlebar height when run under a stacking WM
STATE = '/run/art-kit/backup-state'
# Label, systemd user unit, X11 window class (regex for xdotool), start command (None = unit file), min free RAM MB.
APPS = [
    ('Krita', 'krita-kiosk.service', '^krita$', None, 450),
    ('3D Home', 'art-sweethome3d.service', 'sweethome3d', ['flatpak', 'run', 'com.sweethome3d.Sweethome3d'], 650),
    ('Blender', 'art-blender.service', '^blender$', ['/opt/art-kit/dock/blender-open'], 850),
    ('Library', 'art-library.service', '^library-app', None, 300),
    ('Scratch', 'art-scratch.service', 'turbowarp', ['/opt/art-kit/dock/scratch-open'], 600),
]
HEAVY = {'krita-kiosk.service', 'art-sweethome3d.service', 'art-blender.service', 'art-scratch.service'}
LIB_APP = APPS[3]
SPLIT_RATIO = 0.36  # left 36% = Library guide, right 64% = active art app
REPORT_CATEGORIES = ['Pen / Touch', 'Window / Bar', 'App stuck', 'Saving / Files', 'Wi-Fi', 'Other']
ART_SUBDIRS = ('Drawing', 'Painting', 'Nature and Landscapes', 'Anime and Storybook',
               'Revoy', 'Design', 'Lettering', 'Interior Design', '3D Home', 'Blender', 'Scratch', 'Notes', 'Inspire')

CSS = b"""
window, .dock { background: #1e1e20; border-top: 1px solid #2e2e34; }
.dock button { min-height: 76px; min-width: 104px; margin: 10px 5px; padding: 0 12px; font-size: 21px; font-weight: 600;
               color: #b4b4bc; background: #26262b; border: none; border-radius: 14px; box-shadow: none; }
.dock button:active { background: #3e3e46; }
.dock button.running { color: #f0f0f4; background-image: linear-gradient(#d9a441, #d9a441);
                       background-size: 40px 5px; background-position: 50% 90%; background-repeat: no-repeat; }
.dock button.front { color: #ffffff; background-color: #383842; }
@keyframes pulse { from { opacity: 1; } to { opacity: 0.4; } }
.dock button.opening { color: #ffffff; animation: pulse 0.7s ease-in-out infinite alternate; }
.dock button.menu-btn { min-width: 112px; background: #2f3542; color: #ffffff; }
.dock label.status { color: #9a9aa4; font-size: 19px; font-weight: 600; margin: 0 10px; }
.kiosk-dialog { background: #202024; color: #f0f0f4; padding: 24px 28px 124px 28px; }
.kiosk-dialog label.heading { font-size: 28px; font-weight: 700; color: #ffffff; }
.kiosk-dialog label.section { font-size: 17px; font-weight: 700; color: #d9a441; margin-top: 8px; }
.kiosk-dialog label.muted { font-size: 19px; color: #b4b4bc; }
.kiosk-dialog button { min-height: 76px; min-width: 0; margin: 7px; padding: 12px 26px; font-size: 23px; font-weight: 600;
                       color: #f0f0f4; background: #2e2e36; border: none; border-radius: 14px; }
.kiosk-dialog button:active { background: #444450; }
.kiosk-dialog button.primary { background: #2f7d6d; color: #ffffff; }
.kiosk-dialog button.danger { background: #6b2626; color: #ffd4d0; }
.kiosk-dialog button.chip-on { background: #d9a441; color: #1a1a1c; }
.kiosk-dialog entry, .kiosk-dialog textview { min-height: 68px; font-size: 22px; color: #ffffff; background: #141418;
                                              border: 1px solid #44444e; border-radius: 12px; padding: 14px; }
"""
NARROW = b".dock button { min-width: 0; padding: 0 14px; font-size: 18px; } .dock label.status { font-size: 16px; margin: 0 6px; }"


def is_labwc():
    return 'labwc' in os.environ.get('XDG_CURRENT_DESKTOP', '').lower()


def mem_status():
    """Read live RAM and swap stats in MiB from /proc/meminfo."""
    info = {}
    try:
        with open('/proc/meminfo', encoding='utf-8') as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2:
                    info[parts[0].rstrip(':')] = int(parts[1]) // 1024
    except OSError:
        return {'total': 4096, 'avail': 2048, 'swap_total': 0, 'swap_used': 0}
    total = info.get('MemTotal', 4096)
    avail = info.get('MemAvailable', info.get('MemFree', total // 2))
    swap_total = info.get('SwapTotal', 0)
    swap_used = max(0, swap_total - info.get('SwapFree', 0))
    return {'total': total, 'avail': avail, 'swap_total': swap_total, 'swap_used': swap_used}


def mem_total_mb():
    return mem_status()['total']


def can_launch_app(app_need_mb, other_running_count, ms=None):
    """Return (allowed, reason) using live MemAvailable and swap pressure.

    Never blocks launching the very first app (other_running_count == 0).
    """
    if other_running_count <= 0:
        return True, ''
    ms = ms or mem_status()
    if ms['avail'] < app_need_mb:
        return False, 'Only %d MB free (needs ~%d MB)' % (ms['avail'], app_need_mb)
    if ms['swap_total'] > 0 and (ms['swap_used'] / ms['swap_total']) > 0.65:
        return False, 'Memory swap is %d%% full' % round(100 * ms['swap_used'] / ms['swap_total'])
    return True, ''


def unit_rss_mb(unit):
    """Return current RSS in MiB for a systemd user unit, or 0."""
    try:
        out = subprocess.run(['systemctl', '--user', 'show', '-p', 'MemoryCurrent', '--value', unit],
                             capture_output=True, text=True, timeout=2).stdout.strip()
        if out.isdigit():
            return max(1, int(out) // (1024 * 1024))
    except (OSError, subprocess.SubprocessError):
        pass
    return 0


LOW_RAM = mem_total_mb() < 2800
LOGICAL_H = [0]


def dock_px(sh):
    """True dock height in X11 physical pixels (e.g. 152px on a 2x HiDPI Surface, 76px on 1x displays)."""
    if LOGICAL_H[0] > 0:
        return max(HEIGHT, round(HEIGHT * sh / LOGICAL_H[0]))
    return HEIGHT


def xdo(*args):
    return subprocess.run(['xdotool'] + list(args), capture_output=True, text=True).stdout.split()


def is_dialog(win):
    out = subprocess.run(['xprop', '-id', win, 'WM_TRANSIENT_FOR', '_NET_WM_WINDOW_TYPE'],
                         capture_output=True, text=True).stdout
    return ('window id' in out
            or '_NET_WM_WINDOW_TYPE_DIALOG' in out
            or '_NET_WM_WINDOW_TYPE_UTILITY' in out
            or '_NET_WM_WINDOW_TYPE_SPLASH' in out)


def geom(win):
    try:
        g = dict(l.split('=', 1) for l in subprocess.run(['xdotool', 'getwindowgeometry', '--shell', win],
                 capture_output=True, text=True).stdout.split())
        return tuple(int(g[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT'))
    except (ValueError, KeyError):
        return None


unframed = set()  # windows whose titlebar we already asked to remove


def fit(win, rect=None):
    """Size a main app window to rect=(x, y, w, h), or maximize above the dock.

    Under labwc, windows keep real titlebars (Minimize/Maximize/Close) and exclusive-zone bounds.
    """
    try:
        sw, sh = map(int, xdo('getdisplaygeometry'))
    except ValueError:
        return
    g = geom(win)
    if not g:
        return
    x, y, w, h = g
    tx, ty, tw, th = rect if rect else (0, 0, sw, sh - dock_px(sh))
    top = 0
    if not is_labwc():
        hints = subprocess.run(['xprop', '-id', win, '_MOTIF_WM_HINTS', '_NET_FRAME_EXTENTS'],
                               capture_output=True, text=True).stdout
        if not re.search(r'(?:0x)?2,\s*(?:0x)?0,\s*(?:0x)?0\b', hints):
            if win in unframed:  # Scratch puts its titlebar back: keep it, and fit the window under it
                m = re.search(r'EXTENTS\(CARDINAL\) = \d+, \d+, (\d+)', hints)
                top = int(m.group(1)) if m else 0
            else:
                unframed.add(win)
                subprocess.run(['xprop', '-id', win, '-f', '_MOTIF_WM_HINTS', '32c', '-set', '_MOTIF_WM_HINTS', '2, 0, 0, 0, 0'])
                x = -10
    th -= top
    if abs(x - tx) > 2 or abs(y - ty - top) > 2 or abs(w - tw) > 2 or abs(h - th) > 2:
        xdo('windowstate', '--remove', 'FULLSCREEN', win)
        xdo('windowstate', '--remove', 'MAXIMIZED_VERT', win)
        xdo('windowstate', '--remove', 'MAXIMIZED_HORZ', win)
        xdo('windowmove', win, str(tx), str(ty))
        xdo('windowsize', win, str(tw), str(th))
        _emit_rate_limited('fit', {'from': '%dx%d+%d+%d' % (w, h, x, y), 'to': '%dx%d+%d+%d' % (tw, th, tx, ty)})


def split_rects():
    """(left_guide_rect, right_app_rect) in X11 pixels above the dock, keeping labwc titlebars visible."""
    sw, sh = map(int, xdo('getdisplaygeometry'))
    uh = sh - dock_px(sh)
    lw = round(sw * SPLIT_RATIO)
    if is_labwc():
        top = TITLE_H
        h = max(200, uh - top)
        return (0, top, lw, h), (lw, top, sw - lw, h)
    return (0, 0, lw, uh), (lw, 0, sw - lw, uh)


def clamp_dialog(win):
    """Keep modal/tool dialogs (Create New, Save, Recover, Preferences) centered and completely above the dock."""
    try:
        sw, sh = map(int, xdo('getdisplaygeometry'))
    except ValueError:
        return
    g = geom(win)
    if not g:
        return
    x, y, w, h = g
    usable_h = sh - dock_px(sh) - 48
    usable_w = sw - 64
    new_w = min(w, usable_w)
    new_h = min(h, usable_h)
    new_x = max(32, min(x, sw - new_w - 32))
    new_y = max(24, min(y, usable_h - new_h + 24))
    if abs(new_x - x) > 2 or abs(new_y - y) > 2 or abs(new_w - w) > 2 or abs(new_h - h) > 2:
        xdo('windowstate', '--remove', 'FULLSCREEN', win)
        xdo('windowstate', '--remove', 'MAXIMIZED_VERT', win)
        xdo('windowstate', '--remove', 'MAXIMIZED_HORZ', win)
        xdo('windowsize', win, str(new_w), str(new_h))
        xdo('windowmove', win, str(new_x), str(new_y))
        _emit_rate_limited('dialog_clamp', {'from': '%dx%d+%d+%d' % (w, h, x, y),
                                            'to': '%dx%d+%d+%d' % (new_w, new_h, new_x, new_y)})


def windows(wmclass):
    """The visible top-level windows of the app, biggest first."""
    out = []
    managed = {str(int(l.split()[0], 16)) for l in subprocess.run(['wmctrl', '-l'], capture_output=True,
               text=True).stdout.splitlines() if l.strip()}
    for win in xdo('search', '--onlyvisible', '--class', wmclass):
        if win not in managed:
            continue
        g = geom(win)
        if g:
            out.append((g[2] * g[3], win))
    return [w for _, w in sorted(out, reverse=True)]


def rect_for(wmclass):
    if not split_on[0]:
        return None
    try:
        left, right = split_rects()
    except ValueError:
        return None
    return left if wmclass == LIB_APP[2] else right


def split_app_windows(wins):
    """Partition an app's windows into (mains, dialogs). Secondary windows are treated as dialogs."""
    if not wins:
        return [], []
    mains, dlgs = [], []
    for i, w in enumerate(wins):
        if is_dialog(w) or (i > 0 and mains):
            dlgs.append(w)
        else:
            mains.append(w)
    return mains, dlgs


def raise_app(wmclass, maximize_new=False):
    wins = windows(wmclass)
    if not wins:
        return None
    mains, dlgs = split_app_windows(wins)
    rect = rect_for(wmclass)
    for w in mains:
        if rect is not None:
            fit(w, rect)
        elif not is_labwc():
            fit(w, None)
        elif maximize_new:
            subprocess.run(['wmctrl', '-ir', hex(int(w)), '-b', 'add,maximized_vert,maximized_horz'])
        xdo('windowactivate', w)
    for w in dlgs:
        if not is_labwc():
            clamp_dialog(w)
        xdo('windowactivate', w)
    return (dlgs or mains)[0]


def app_is_open(app):
    """True if app's systemd unit is active or it has any visible managed window."""
    return running(app[1]) or bool(windows(app[2]))


def resolve_split_art_app():
    """Pick the currently active/open art app for Split View instead of launching a closed one.

    Priority:
      1. Art app currently focused (front_class()).
      2. current_art[0] if it is actually open.
      3. Any other art app that is currently open (Krita, 3D Home, Blender).
      4. Fallback to Krita (APPS[0]) only if no art app is open at all.
    """
    art_apps = [a for a in APPS if a[1] in HEAVY]
    front = front_class()
    if front:
        for a in art_apps:
            if re.search(a[2], front):
                return a
    cur = current_art[0]
    if cur in art_apps and app_is_open(cur):
        return cur
    for a in art_apps:
        if app_is_open(a):
            return a
    return APPS[0]


def apply_split():
    """Place Library on the left 36% and the currently open art app on the right 64%."""
    if not split_on[0]:
        return
    art = resolve_split_art_app()
    current_art[0] = art
    if not app_is_open(LIB_APP):
        start(LIB_APP)
    else:
        raise_app(LIB_APP[2])
    if not app_is_open(art):
        start(art)
    else:
        raise_app(art[2])


def state(unit):
    return subprocess.run(['systemctl', '--user', 'is-active', unit], capture_output=True, text=True).stdout.strip()


def running(unit):
    return state(unit) not in ('inactive', 'failed', '')


def polite_close_app(app):
    """Politely ask an app's windows to close (allows unsaved-work prompt); stop unit if headless."""
    wins = windows(app[2])
    telemetry.emit('dock', 'app_close', attrs={'app': app[0], 'windows': len(wins)}, code='A16')
    for win in wins:
        subprocess.run(['wmctrl', '-ic', hex(int(win))])
    if not wins:
        subprocess.run(['systemctl', '--user', 'stop', app[1]])


def start(app):
    label, unit, wmclass, cmd = app[:4]
    if cmd:
        subprocess.Popen(['systemd-run', '--user', '--quiet', '--collect', '--unit=' + unit] + cmd)
    else:
        subprocess.Popen(['systemctl', '--user', 'start', unit])
    opening[0] = app
    t0 = time.monotonic()
    last_start[0] = GLib.get_monotonic_time()
    deadline[0] = GLib.get_monotonic_time() + 120_000_000
    telemetry.emit('dock', 'app_start_begin', attrs={'app': label}, code='A14')

    def wait():
        if opening[0] is not app:
            return False
        raised = raise_app(wmclass, maximize_new=not split_on[0])
        timed_out = GLib.get_monotonic_time() > deadline[0]
        if raised or timed_out:
            opening[0] = None
            dur_ms = (time.monotonic() - t0) * 1000
            telemetry.emit('dock', 'app_start_done',
                           severity='ERROR' if timed_out and not raised else 'INFO',
                           attrs={'app': label, 'timed_out': bool(timed_out and not raised)},
                           duration_ms=dur_ms,
                           code='E04' if timed_out and not raised else None)
            return False
        return True
    GLib.timeout_add(400, wait)


def launch_dialog(flag, *extra):
    """Launch a floating org.artkit.Dialog helper window (never squashed by dock rules)."""
    subprocess.Popen([sys.executable, os.path.abspath(__file__), flag] + list(extra))


def show(button, app):
    """Switch to the tapped app, checking live memory before starting a new app."""
    t0 = time.monotonic()
    prev = current_art[0][0]
    if app is LIB_APP and button is not None:
        split_on[0] = False
    if app is not APPS[0]:
        drop(KRITA_FILE)
    switching[0] = None
    if app_is_open(app):
        if app[1] in HEAVY:
            current_art[0] = app
        opening[0] = None
        if split_on[0] and app[1] in HEAVY:
            apply_split()
        else:
            raise_app(app[2])
        telemetry.emit('dock', 'switch', attrs={'from': prev, 'to': app[0], 'running': True, 'split': split_on[0]},
                       duration_ms=(time.monotonic() - t0) * 1000, code='A01' if button is not None else None)
        return
    others_running = [a for a in APPS if a is not app and app_is_open(a)]
    ms = mem_status()
    ok, reason = can_launch_app(app[4], len(others_running), ms=ms)
    if not ok and button is not None:
        telemetry.emit('dock', 'mem_limit_blocked', severity='WARN',
                       attrs={'target': app[0], 'avail_mb': ms['avail'], 'swap_used_mb': ms['swap_used'],
                              'reason': reason}, code='E04')
        launch_dialog('--memory', app[0])
        return
    if app[1] in HEAVY:
        current_art[0] = app
    telemetry.emit('dock', 'switch', attrs={'from': prev, 'to': app[0], 'running': False, 'split': split_on[0]},
                   duration_ms=(time.monotonic() - t0) * 1000, code='A01' if button is not None else None)
    start(app)


def toggle_split(button=None):
    """Show or hide the Library guide side-by-side with whichever art app is currently open."""
    if not split_on[0]:
        current_art[0] = resolve_split_art_app()
    split_on[0] = not split_on[0]
    telemetry.emit('dock', 'split_toggle', attrs={'split': split_on[0], 'art_app': current_art[0][0]}, code='A12')
    if split_on[0]:
        apply_split()
    else:
        raise_app(current_art[0][2], maximize_new=True)


def drop(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def request_open_file(path, app_name='Krita'):
    """Write an atomic open-file request for the dock (used by Library and File Manager)."""
    os.makedirs(RUNDIR, exist_ok=True)
    tmp = REQUEST + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump({'app': app_name, 'file': path}, fh)
    os.replace(tmp, REQUEST)


def on_request(monitor, f, other, event):
    """Library or File Manager asks to open a saved file in Krita, 3D Home, or Blender."""
    if event not in (Gio.FileMonitorEvent.CREATED, Gio.FileMonitorEvent.CHANGES_DONE_HINT,
                     Gio.FileMonitorEvent.MOVED_IN, Gio.FileMonitorEvent.RENAMED) or not os.path.exists(REQUEST):
        return
    try:
        os.replace(REQUEST, REQUEST + '.taken')
        with open(REQUEST + '.taken', encoding='utf-8') as fh:
            req = json.load(fh)
    except (OSError, ValueError):
        return
    fpath = req.get('file', '')
    app_name = req.get('app', 'Krita')
    telemetry.emit('dock', 'open_file_request', attrs={'app': app_name, 'ext': os.path.splitext(fpath)[1].lower()}, code='A11')
    if app_name == '3D Home' and fpath:
        current_art[0] = APPS[1]
        if running(APPS[1][1]):
            subprocess.Popen(['flatpak', 'run', 'com.sweethome3d.Sweethome3d', fpath])
            raise_app(APPS[1][2])
        else:
            subprocess.Popen(['systemd-run', '--user', '--quiet', '--collect', '--unit=' + APPS[1][1],
                              'flatpak', 'run', 'com.sweethome3d.Sweethome3d', fpath])
    elif app_name == 'Blender' and fpath:
        current_art[0] = APPS[2]
        if running(APPS[2][1]):
            subprocess.Popen(['flatpak', 'run', 'org.blender.Blender', fpath])
            raise_app(APPS[2][2])
        else:
            subprocess.Popen(['systemd-run', '--user', '--quiet', '--collect', '--unit=' + APPS[2][1],
                              'flatpak', 'run', 'org.blender.Blender', fpath])
    elif app_name == 'Scratch' and fpath:
        scratch = APPS[4]
        current_art[0] = scratch
        if running(scratch[1]):
            subprocess.Popen(['/opt/art-kit/dock/scratch-open', fpath])
            raise_app(scratch[2])
        else:
            subprocess.Popen(['systemd-run', '--user', '--quiet', '--collect', '--unit=' + scratch[1],
                              '/opt/art-kit/dock/scratch-open', fpath])
    else:
        krita = APPS[0]
        current_art[0] = krita
        if state(krita[1]) == 'active':
            subprocess.Popen(['/opt/art-kit/dock/krita-open', fpath], env=dict(os.environ, QT_QPA_PLATFORM='xcb'))
            raise_app(krita[2])
        else:
            with open(KRITA_FILE, 'w', encoding='utf-8') as fh:
                fh.write(fpath)
            show(None, krita)
    drop(REQUEST + '.taken')


RUNDIR = os.path.join(GLib.get_user_runtime_dir(), 'art-kit')
REQUEST = os.path.join(RUNDIR, 'request.json')
KRITA_FILE = os.path.join(RUNDIR, 'krita-file')
switching = [None]
opening = [None]
last_start = [0]
deadline = [0]
split_on = [False]
current_art = [APPS[0]]
split_btn_ref = [None]
_last_emit = {}


def _emit_rate_limited(event, attrs, min_interval_s=5.0):
    now = time.monotonic()
    if now - _last_emit.get(event, 0.0) >= min_interval_s:
        _last_emit[event] = now
        telemetry.emit('dock', event, attrs=attrs)


def dock_state_snapshot():
    ms = mem_status()
    return {
        'wm': 'labwc' if is_labwc() else 'gnome-kiosk',
        'active_art_app': current_art[0][0],
        'split_on': split_on[0],
        'opening': opening[0][0] if opening[0] else '',
        'logical_h': LOGICAL_H[0],
        'mem_avail_mb': ms['avail'],
        'swap_used_mb': ms['swap_used'],
        'front_class': front_class(),
    }


def front_class():
    active = (xdo('getactivewindow') or [None])[0]
    if not active:
        return ''
    out = subprocess.run(['xprop', '-id', active, 'WM_CLASS'], capture_output=True, text=True).stdout
    m = re.findall(r'"([^"]+)"', out)
    return (m[-1] if m else '').lower()


def mark(buttons):
    """Update dock running/front indicators. Under labwc, never fight user window drags or titlebars."""
    front = front_class()
    active = (xdo('getactivewindow') or [None])[0]
    if front:
        for a in APPS:
            if a[1] in HEAVY and re.search(a[2], front):
                current_art[0] = a
                break
    for b, app in buttons:
        label, unit, wmclass = app[:3]
        if not is_labwc():
            if split_on[0] and (wmclass == LIB_APP[2] or wmclass == current_art[0][2]):
                mains, dlgs = split_app_windows(windows(wmclass))
                for w in mains:
                    fit(w, rect_for(wmclass))
                for w in dlgs:
                    clamp_dialog(w)
            elif active and re.search(wmclass, front):
                mains, dlgs = split_app_windows(windows(wmclass))
                for w in mains:
                    fit(w)
                for w in dlgs:
                    clamp_dialog(w)
        on = subprocess.run(['systemctl', '--user', '-q', 'is-active', unit]).returncode == 0
        (b.add_css_class if on else b.remove_css_class)('running')
        is_front = on and (re.search(wmclass, front) or (split_on[0] and wmclass in (LIB_APP[2], current_art[0][2])))
        (b.add_css_class if is_front else b.remove_css_class)('front')
        b.set_label('Opening…' if opening[0] and opening[0][0] == label else label)
        (b.add_css_class if opening[0] and opening[0][0] == label else b.remove_css_class)('opening')
    if split_btn_ref[0] is not None:
        (split_btn_ref[0].add_css_class if split_on[0] else split_btn_ref[0].remove_css_class)('front')
        split_btn_ref[0].set_label('Exit Split' if split_on[0] else '◫ Split')
    return True


def wire_tap(btn, fn, *args, control_key=None):
    """Respond to mouse, finger touch, AND Surface Pen / Wacom stylus taps on GTK4 Wayland."""
    last = [0]
    def fire(*_):
        now = GLib.get_monotonic_time()
        if now - last[0] < 350_000:
            return
        last[0] = now
        if control_key:
            rage = telemetry.RAGE.record(control_key)
            if rage:
                telemetry.emit('dock', 'rage_tap', severity='WARN',
                               attrs={'control': control_key, 'taps': rage}, code='E04')
        fn(btn, *args)
    btn.connect('clicked', fire)
    if hasattr(Gtk, 'GestureStylus'):
        gs = Gtk.GestureStylus.new()
        gs.connect('down', lambda *_: fire())
        btn.add_controller(gs)


def ago(t):
    m = int((datetime.datetime.now(datetime.timezone.utc) - t).total_seconds() // 60)
    return 'just now' if m < 1 else '%d min ago' % m if m < 60 else '%d h ago' % (m // 60) if m < 2880 else '%d days ago' % (m // 1440)


def backup_text(compact=False):
    try:
        word, when = open(STATE, encoding='utf-8').read().split()[:2]
        if word == 'ok':
            return '✓' if compact else '✓ Backed up ' + ago(datetime.datetime.fromisoformat(when))
        if word == 'sync':
            return '↻' if compact else '↻ Syncing backup…'
    except (OSError, ValueError):
        pass
    return '✗' if compact else '✗ Not backed up'


def battery_text(upower):
    if upower is None:
        return ''
    pct = upower.get_cached_property('Percentage')
    present = upower.get_cached_property('IsPresent')
    if pct is None or present is None or not present.unpack():
        return ''
    return '%d%%' % pct.unpack()


def wifi_connected_ssid():
    try:
        out = subprocess.run(['nmcli', '-t', '-f', 'TYPE,STATE,CONNECTION', 'dev', 'status'],
                             capture_output=True, text=True, timeout=2).stdout
        for line in out.splitlines():
            parts = line.split(':', 2)
            if len(parts) == 3 and parts[0] == 'wifi' and parts[1] == 'connected' and parts[2]:
                return parts[2]
    except (OSError, subprocess.SubprocessError):
        pass
    return ''


# ---------- My Art File Manager helpers (scoped strictly to ~/Art) ----------

def art_root():
    return os.path.realpath(os.path.expanduser(os.environ.get('ART_KIT_ART_DIR', '~/Art')))


def ensure_art_folders(base=None):
    root = os.path.realpath(base) if base else art_root()
    os.makedirs(root, exist_ok=True)
    for sub in ART_SUBDIRS:
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    return root


def safe_art_path(rel='', base=None):
    """Resolve `rel` inside `~/Art`. Raises ValueError on any traversal outside."""
    root = os.path.realpath(base) if base else art_root()
    cand = os.path.realpath(os.path.join(root, rel or ''))
    if cand != root and not cand.startswith(root + os.sep):
        raise ValueError('Path outside Art folder')
    return cand


def file_app_for(filename):
    ext = os.path.splitext(filename)[1].lower()
    if ext in ('.kra', '.png', '.jpg', '.jpeg', '.webp', '.ora', '.psd'):
        return 'Krita'
    if ext == '.sh3d':
        return '3D Home'
    if ext == '.blend':
        return 'Blender'
    if ext in ('.sb3', '.sb2', '.sb'):
        return 'Scratch'
    if ext in ('.txt', '.md'):
        return 'Note'
    return ''


def list_art_entries(rel='', base=None):
    """List non-hidden folders and files inside ~/Art/<rel>, folders first then newest files."""
    folder = safe_art_path(rel, base=base)
    root = os.path.realpath(base) if base else art_root()
    dirs, files = [], []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for name in names:
        if name.startswith('.'):
            continue
        full = os.path.join(folder, name)
        try:
            st = os.stat(full)
        except OSError:
            continue
        rel_path = os.path.relpath(full, root)
        item = {
            'name': name,
            'rel': rel_path,
            'path': full,
            'is_dir': os.path.isdir(full),
            'size': st.st_size,
            'mtime': st.st_mtime,
            'app': 'Folder' if os.path.isdir(full) else (file_app_for(name) or 'File'),
        }
        (dirs if item['is_dir'] else files).append(item)
    dirs.sort(key=lambda x: x['name'].lower())
    files.sort(key=lambda x: x['mtime'], reverse=True)
    return dirs + files


def trash_art_file(rel, base=None):
    """Move a file/folder inside ~/Art into ~/Art/.Trash so accidental deletes can be recovered."""
    root = os.path.realpath(base) if base else art_root()
    src = safe_art_path(rel, base=root)
    if src == root:
        raise ValueError('Cannot delete root Art folder')
    trash = os.path.join(root, '.Trash')
    os.makedirs(trash, exist_ok=True)
    dst = os.path.join(trash, '%d-%s' % (int(time.time()), os.path.basename(src)))
    shutil.move(src, dst)
    return dst


def list_file_history(rel, base=None):
    """Return previous saved snapshots for ~/Art/<rel> from ~/Art/.History/<rel>/, newest first."""
    root = os.path.realpath(base) if base else art_root()
    safe_art_path(rel, base=root)
    bucket = os.path.realpath(os.path.join(root, '.History', rel))
    hist_root = os.path.realpath(os.path.join(root, '.History'))
    if not bucket.startswith(hist_root + os.sep) or not os.path.isdir(bucket):
        return []
    out = []
    for name in os.listdir(bucket):
        if name.endswith('.snap.tmp'):
            continue
        p = os.path.join(bucket, name)
        if not os.path.isfile(p):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append({'name': name, 'path': p, 'size': st.st_size, 'mtime': st.st_mtime})
    out.sort(key=lambda x: x['mtime'], reverse=True)
    return out


def restore_history_version(snap_path, rel, base=None):
    """Copy a previous version snapshot into a new timestamped file next to ~/Art/<rel> (non-destructive)."""
    root = os.path.realpath(base) if base else art_root()
    hist_root = os.path.realpath(os.path.join(root, '.History'))
    real_snap = os.path.realpath(snap_path)
    if not real_snap.startswith(hist_root + os.sep) or not os.path.isfile(real_snap):
        raise ValueError('Invalid history snapshot')
    parent_rel = os.path.dirname(rel)
    parent_dir = safe_art_path(parent_rel, base=root)
    os.makedirs(parent_dir, exist_ok=True)
    ext = os.path.splitext(rel)[1] or os.path.splitext(real_snap)[1]
    stamp = datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    dst = os.path.join(parent_dir, '%s-restored%s' % (stamp, ext))
    idx = 1
    while os.path.exists(dst):
        dst = os.path.join(parent_dir, '%s-restored-%d%s' % (stamp, idx, ext))
        idx += 1
    shutil.copyfile(real_snap, dst)
    os.chmod(dst, 0o644)
    return dst


def create_timestamped_art(folder_rel='Drawing', base=None, templates=None):
    """Create a fresh timestamped .kra or .blend file with zero filename prompt. Returns (path, app_name)."""
    root = ensure_art_folders(base=base)
    top = (folder_rel or 'Drawing').split(os.sep)[0]
    if top == 'Blender':
        ext, app_name = '.blend', 'Blender'
        tpls = templates or ('/opt/art-kit/dock/blank.blend',)
    else:
        ext, app_name = '.kra', 'Krita'
        folder_rel = folder_rel if top in ('Drawing', 'Inspire') else 'Drawing'
        tpls = templates or ('/opt/art-kit/dock/blank.kra',
                             '/usr/share/krita/templates/texture/.source/Texture2048x20488bitsrgb.kra')
    tpl = next((t for t in tpls if os.path.isfile(t)), None)
    if not tpl:
        raise FileNotFoundError('Template not found for ' + app_name)
    target_dir = safe_art_path(folder_rel, base=root)
    os.makedirs(target_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    dst = os.path.join(target_dir, stamp + ext)
    idx = 1
    while os.path.exists(dst):
        dst = os.path.join(target_dir, '%s-%d%s' % (stamp, idx, ext))
        idx += 1
    tmp = dst + '.tmp'
    shutil.copyfile(tpl, tmp)
    os.chmod(tmp, 0o644)
    os.replace(tmp, dst)
    return dst, app_name


def _fmt_size(n):
    if n < 1024:
        return '%d B' % n
    if n < 1024 * 1024:
        return '%.0f KB' % (n / 1024)
    return '%.1f MB' % (n / (1024 * 1024))


# ---------- Floating Tool Dialogs (run under org.artkit.Dialog) ----------

def _dialog_win(app, title, w=680, h=580):
    win = Gtk.Window(application=app, title=title, decorated=is_labwc())
    win.set_default_size(w, h)
    return win


def open_menu_dialog(app):
    """Unified dropdown menu: Wi-Fi, Backup, Open Apps & Memory, Report, Power."""
    telemetry.emit('dock', 'menu_open', code='A03')
    win = _dialog_win(app, 'Art Kit Menu', 640, 620)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=['kiosk-dialog'])
    hdr = Gtk.Box(spacing=10)
    hdr.append(Gtk.Label(label='Art Kit Menu', xalign=0, hexpand=True, css_classes=['heading']))
    close_btn = Gtk.Button(label='Close')
    wire_tap(close_btn, lambda *_: win.destroy())
    hdr.append(close_btn)
    root.append(hdr)

    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_child(body)
    root.append(scroll)

    # Wi-Fi & Backup status cards
    ssid = wifi_connected_ssid()
    wifi_btn = Gtk.Button(label='Wi-Fi: %s  →  Change network' % (ssid if ssid else 'Not connected'),
                          css_classes=['primary'] if ssid else [])
    wire_tap(wifi_btn, lambda *_: (launch_dialog('--wifi'), win.destroy()))
    body.append(wifi_btn)

    body.append(Gtk.Label(label='Backup: ' + backup_text(compact=False), xalign=0, css_classes=['muted']))

    # Open Apps & Memory
    ms = mem_status()
    body.append(Gtk.Label(label='OPEN APPS & MEMORY  (%d MB free of %d MB)' % (ms['avail'], ms['total']),
                          xalign=0, css_classes=['section']))
    apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    body.append(apps_box)

    def render_running():
        c = apps_box.get_first_child()
        while c:
            nxt = c.get_next_sibling()
            apps_box.remove(c)
            c = nxt
        any_on = False
        for a in APPS:
            if running(a[1]):
                any_on = True
                rss = unit_rss_mb(a[1])
                row = Gtk.Box(spacing=8)
                lbl_txt = '%s  (%d MB)' % (a[0], rss) if rss else a[0]
                row.append(Gtk.Label(label=lbl_txt, xalign=0, hexpand=True))
                cb = Gtk.Button(label='Close ' + a[0])
                wire_tap(cb, lambda _, target=a: (polite_close_app(target), GLib.timeout_add(900, lambda: (render_running(), False)[1])))
                row.append(cb)
                apps_box.append(row)
        if not any_on:
            apps_box.append(Gtk.Label(label='No apps open right now.', xalign=0, css_classes=['muted']))
    render_running()

    # Tools
    body.append(Gtk.Label(label='TOOLS', xalign=0, css_classes=['section']))
    tools_row = Gtk.Box(spacing=8, homogeneous=True)
    files_btn = Gtk.Button(label='My Files')
    rep_btn = Gtk.Button(label='Report a problem')
    wire_tap(files_btn, lambda *_: (launch_dialog('--files'), win.destroy()))
    wire_tap(rep_btn, lambda *_: (launch_dialog('--report'), win.destroy()))
    tools_row.append(files_btn)
    tools_row.append(rep_btn)
    body.append(tools_row)

    # Power (2-tap confirm on Shut down)
    body.append(Gtk.Label(label='POWER', xalign=0, css_classes=['section']))
    pwr_row = Gtk.Box(spacing=8, homogeneous=True)
    armed = [False]
    shut_btn = Gtk.Button(label='Shut down', css_classes=['danger'])

    def do_power(_, action):
        telemetry.emit('dock', 'power_action', attrs={'action': action}, code='A11')
        win.destroy()
        subprocess.Popen(['systemctl', action, '-i', '--no-ask-password'])

    def tap_shutdown(*_):
        if not armed[0]:
            armed[0] = True
            shut_btn.set_label('Tap again to Shut down')
            return
        do_power(None, 'poweroff')

    sleep_btn = Gtk.Button(label='Sleep')
    restart_btn = Gtk.Button(label='Restart')
    wire_tap(sleep_btn, do_power, 'suspend')
    wire_tap(restart_btn, do_power, 'reboot')
    wire_tap(shut_btn, tap_shutdown)
    pwr_row.append(sleep_btn)
    pwr_row.append(restart_btn)
    pwr_row.append(shut_btn)
    body.append(pwr_row)

    win.set_child(root)
    win.present()


def open_memory_dialog(app, target_name):
    """Friendly memory guard dialog: let the kid close an open app before starting another."""
    ms = mem_status()
    win = _dialog_win(app, 'Memory is almost full', 620, 480)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, css_classes=['kiosk-dialog'])
    root.append(Gtk.Label(label='Close an app first', xalign=0, css_classes=['heading']))
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_child(body)
    root.append(scroll)
    body.append(Gtk.Label(
        label='Only %d MB of memory is free. Close one of these apps so %s runs smoothly (unsaved work will ask to save):'
              % (ms['avail'], target_name or 'the app'),
        xalign=0, wrap=True, css_classes=['muted']))
    for a in APPS:
        if running(a[1]):
            rss = unit_rss_mb(a[1])
            lbl = 'Close %s (%d MB)' % (a[0], rss) if rss else ('Close ' + a[0])
            btn = Gtk.Button(label=lbl, css_classes=['primary'])
            wire_tap(btn, lambda _, target=a: (polite_close_app(target), win.destroy()))
            body.append(btn)
    cancel = Gtk.Button(label='Cancel')
    wire_tap(cancel, lambda *_: win.destroy())
    body.append(cancel)
    win.set_child(root)
    win.present()


def open_wifi_dialog(app, on_status_change):
    """Touch- and pen-friendly Wi-Fi picker."""
    telemetry.emit('dock', 'wifi_open', code='A03')
    win = _dialog_win(app, 'Wi-Fi', 680, 600)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, css_classes=['kiosk-dialog'])
    hdr = Gtk.Box(spacing=10)
    hdr.append(Gtk.Label(label='Wi-Fi', xalign=0, hexpand=True, css_classes=['heading']))
    scan_btn = Gtk.Button(label='Refresh')
    close_btn = Gtk.Button(label='Close')
    hdr.append(scan_btn)
    hdr.append(close_btn)
    root.append(hdr)

    status = Gtk.Label(label='Scanning for networks…', xalign=0, wrap=True, css_classes=['muted'])
    root.append(status)

    pw_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, visible=False)
    pw_label = Gtk.Label(label='', xalign=0)
    pw_entry = Gtk.PasswordEntry(hexpand=True, show_peek_icon=True)
    pw_connect = Gtk.Button(label='Connect', css_classes=['primary'])
    pw_cancel = Gtk.Button(label='Cancel')
    pw_box.append(pw_label)
    pw_box.append(pw_entry)
    pw_box.append(pw_connect)
    pw_box.append(pw_cancel)
    root.append(pw_box)

    list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    scroll.set_child(list_box)
    root.append(scroll)

    selected_ssid = ['']
    scanning = [False]
    alive = [True]

    def close_dialog(*_):
        alive[0] = False
        telemetry.emit('dock', 'wifi_close', code='A16')
        win.destroy()

    def connect_to(ssid, password=None):
        pw_box.set_visible(False)
        status.set_text('Connecting to %s…' % ssid)
        t0 = time.monotonic()

        def worker():
            cmd = ['nmcli', 'dev', 'wifi', 'connect', ssid]
            if password:
                cmd += ['password', password]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
                ok = (r.returncode == 0)
                err = (r.stderr or r.stdout or '').strip().splitlines()[-1] if not ok else ''
            except (OSError, subprocess.SubprocessError) as exc:
                ok, err = False, str(exc)
            dur_ms = (time.monotonic() - t0) * 1000
            telemetry.emit('dock', 'wifi_connect', severity='INFO' if ok else 'WARN',
                           attrs={'ok': ok, 'secured': bool(password)}, duration_ms=dur_ms,
                           code='A13' if ok else 'E03')

            def done():
                if not alive[0]:
                    return False
                if ok:
                    status.set_text('Connected to %s ✓' % ssid)
                    on_status_change()
                    refresh(rescan=False)
                else:
                    status.set_text('Could not connect: %s' % (err or 'check password and try again'))
                return False
            GLib.idle_add(done)
        threading.Thread(target=worker, daemon=True).start()

    def populate(nets):
        child = list_box.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            list_box.remove(child)
            child = nxt
        if not nets:
            status.set_text('No Wi-Fi networks found. Tap Refresh to try again.')
            return
        conn = next((n['ssid'] for n in nets if n['connected']), '')
        status.set_text(('Connected to %s ✓' % conn) if conn else 'Tap a Wi-Fi network to connect:')
        for net in nets[:20]:
            bars = '▂▄▆█' if net['signal'] >= 75 else '▂▄▆' if net['signal'] >= 50 else '▂▄' if net['signal'] >= 25 else '▂'
            lock = ' 🔒' if net['secured'] else ''
            mark_txt = '  ✓ Connected' if net['connected'] else ''
            row_btn = Gtk.Button(label='%s%s   %s%s' % (net['ssid'], lock, bars, mark_txt))
            if net['connected']:
                row_btn.add_css_class('primary')

            def pick(_, item=net):
                if item['connected']:
                    status.set_text('Already connected to %s ✓' % item['ssid'])
                    return
                if not item['secured']:
                    connect_to(item['ssid'])
                    return
                selected_ssid[0] = item['ssid']
                pw_label.set_text(item['ssid'] + ':')
                pw_entry.set_text('')
                pw_box.set_visible(True)
                pw_entry.grab_focus()
            wire_tap(row_btn, pick)
            list_box.append(row_btn)

    def refresh(_=None, rescan=True):
        if scanning[0]:
            return
        scanning[0] = True
        pw_box.set_visible(False)
        status.set_text('Scanning for Wi-Fi networks…')
        t0 = time.monotonic()

        def worker():
            cmd = ['nmcli', '-t', '-f', 'IN-USE,SIGNAL,SECURITY,SSID', 'dev', 'wifi', 'list']
            if rescan:
                cmd += ['--rescan', 'yes']
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
                nets = telemetry.parse_nmcli_wifi(out)
            except (OSError, subprocess.SubprocessError):
                nets = []
            telemetry.emit('dock', 'wifi_scan', attrs={'count': len(nets), 'rescan': rescan},
                           duration_ms=(time.monotonic() - t0) * 1000, code='A08' if rescan else None)

            def done():
                scanning[0] = False
                if alive[0]:
                    populate(nets)
                return False
            GLib.idle_add(done)
        threading.Thread(target=worker, daemon=True).start()

    def submit_pw(*_):
        ssid = selected_ssid[0]
        pw = pw_entry.get_text()
        pw_entry.set_text('')
        if ssid:
            connect_to(ssid, pw)

    wire_tap(pw_connect, submit_pw)
    pw_entry.connect('activate', submit_pw)
    wire_tap(pw_cancel, lambda *_: (pw_box.set_visible(False), telemetry.emit('dock', 'wifi_cancel', code='A15')))
    wire_tap(scan_btn, lambda *_: refresh(rescan=True))
    wire_tap(close_btn, close_dialog)
    win.connect('close-request', lambda *_: (alive.__setitem__(0, False), False)[1])
    win.set_child(root)
    win.present()
    refresh(rescan=True)


def open_files_dialog(app):
    """Kid-safe My Art file manager scoped strictly to ~/Art."""
    ensure_art_folders()
    telemetry.emit('dock', 'files_open', code='A14')
    win = _dialog_win(app, 'My Art Files', 780, 620)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=['kiosk-dialog'])
    hdr = Gtk.Box(spacing=8)
    title_lbl = Gtk.Label(label='My Art', xalign=0, hexpand=True, css_classes=['heading'])
    up_btn = Gtk.Button(label='↑ Up')
    new_art_btn = Gtk.Button(label='＋ New', css_classes=['primary'])
    new_dir_btn = Gtk.Button(label='+ Folder')
    close_btn = Gtk.Button(label='Close')
    hdr.append(title_lbl)
    hdr.append(up_btn)
    hdr.append(new_art_btn)
    hdr.append(new_dir_btn)
    hdr.append(close_btn)
    root.append(hdr)

    status = Gtk.Label(label='Tap a folder to open it, or tap an artwork to open it in its app.', xalign=0, wrap=True, css_classes=['muted'])
    root.append(status)

    input_box = Gtk.Box(spacing=8, visible=False)
    input_entry = Gtk.Entry(hexpand=True)
    input_ok = Gtk.Button(label='Save', css_classes=['primary'])
    input_cancel = Gtk.Button(label='Cancel')
    input_box.append(input_entry)
    input_box.append(input_ok)
    input_box.append(input_cancel)
    root.append(input_box)

    list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    scroll.set_child(list_box)
    root.append(scroll)

    cur_rel = ['']
    pending_action = [None]

    def render():
        input_box.set_visible(False)
        rel = cur_rel[0]
        title_lbl.set_text('My Art' + (' / ' + rel if rel else ''))
        up_btn.set_sensitive(bool(rel))
        c = list_box.get_first_child()
        while c:
            nxt = c.get_next_sibling()
            list_box.remove(c)
            c = nxt
        entries = list_art_entries(rel)
        if not entries:
            list_box.append(Gtk.Label(label='This folder is empty. Save work from Krita, 3D Home, or Blender into ~/Art.',
                                      xalign=0, wrap=True, css_classes=['muted']))
            return
        for item in entries:
            row = Gtk.Box(spacing=6)
            when = datetime.datetime.fromtimestamp(item['mtime']).strftime('%b %d %H:%M')
            icon = '📁 ' if item['is_dir'] else '🎨 ' if item['app'] == 'Krita' else '🏠 ' if item['app'] == '3D Home' else '🧊 ' if item['app'] == 'Blender' else '🧩 ' if item['app'] == 'Scratch' else '📝 '
            meta = '' if item['is_dir'] else ('   (%s · %s · %s)' % (item['app'], _fmt_size(item['size']), when))
            open_btn = Gtk.Button(label=icon + item['name'] + meta, hexpand=True)

            def on_open(_, it=item):
                if it['is_dir']:
                    cur_rel[0] = it['rel']
                    render()
                    return
                target = file_app_for(it['name'])
                if target in ('Krita', '3D Home', 'Blender', 'Scratch'):
                    request_open_file(it['path'], target)
                    status.set_text('Opening in %s…' % target)
                    GLib.timeout_add(600, lambda: (win.destroy(), False)[1])
                elif target == 'Note':
                    try:
                        txt = open(it['path'], encoding='utf-8', errors='replace').read(4000)
                        status.set_text(txt or '(empty note)')
                    except OSError as exc:
                        status.set_text('Could not read file: %s' % exc)
                else:
                    status.set_text('Saved file: %s' % it['name'])

            ren_btn = Gtk.Button(label='Rename')
            del_btn = Gtk.Button(label='Delete', css_classes=['danger'])

            def ask_rename(_, it=item):
                pending_action[0] = ('rename', it)
                input_entry.set_text(it['name'])
                input_box.set_visible(True)
                input_entry.grab_focus()

            def do_delete(_, it=item):
                try:
                    trash_art_file(it['rel'])
                    telemetry.emit('dock', 'files_trash', attrs={'is_dir': it['is_dir']}, code='A11')
                    status.set_text('Moved "%s" to Trash.' % it['name'])
                    render()
                except (OSError, ValueError) as exc:
                    status.set_text('Could not delete: %s' % exc)

            wire_tap(open_btn, on_open)
            wire_tap(ren_btn, ask_rename)
            wire_tap(del_btn, do_delete)
            row.append(open_btn)
            if not item['is_dir']:
                snaps = list_file_history(item['rel'])
                if snaps:
                    hist_btn = Gtk.Button(label='History (%d)' % len(snaps))

                    def show_history(_, it=item, versions=snaps):
                        c2 = list_box.get_first_child()
                        while c2:
                            n2 = c2.get_next_sibling()
                            list_box.remove(c2)
                            c2 = n2
                        title_lbl.set_text('Previous versions: ' + it['name'])
                        status.set_text('Tap any earlier version to open a copy (your latest file stays safe).')
                        back_btn = Gtk.Button(label='← Back to folder')
                        wire_tap(back_btn, lambda *_: render())
                        list_box.append(back_btn)
                        for v in versions:
                            vwhen = datetime.datetime.fromtimestamp(v['mtime']).strftime('%b %d %H:%M:%S')
                            vb = Gtk.Button(label='↺  %s   (%s)' % (vwhen, _fmt_size(v['size'])), css_classes=['primary'])

                            def do_restore(_, snap=v, orig=it):
                                try:
                                    restored = restore_history_version(snap['path'], orig['rel'])
                                    target = file_app_for(restored)
                                    if target in ('Krita', '3D Home', 'Blender', 'Scratch'):
                                        request_open_file(restored, target)
                                        status.set_text('Opened earlier version in %s…' % target)
                                        GLib.timeout_add(600, lambda: (win.destroy(), False)[1])
                                    else:
                                        status.set_text('Restored copy: %s' % os.path.basename(restored))
                                        render()
                                except (OSError, ValueError) as exc:
                                    status.set_text('Could not restore: %s' % exc)
                            wire_tap(vb, do_restore)
                            list_box.append(vb)
                    wire_tap(hist_btn, show_history)
                    row.append(hist_btn)
            row.append(ren_btn)
            row.append(del_btn)
            list_box.append(row)

    def submit_input(*_):
        act = pending_action[0]
        name = input_entry.get_text().strip().replace('/', '_')
        if not act or not name or name.startswith('.'):
            status.set_text('Enter a valid name.')
            return
        try:
            if act[0] == 'newdir':
                dst = safe_art_path(os.path.join(cur_rel[0], name))
                os.makedirs(dst, exist_ok=False)
                status.set_text('Created folder "%s".' % name)
            elif act[0] == 'rename':
                it = act[1]
                parent = os.path.dirname(it['rel'])
                dst = safe_art_path(os.path.join(parent, name))
                os.rename(it['path'], dst)
                status.set_text('Renamed to "%s".' % name)
            render()
        except (OSError, ValueError) as exc:
            status.set_text('Error: %s' % exc)

    def on_new_art(*_):
        try:
            dst, target = create_timestamped_art(cur_rel[0] or 'Drawing')
            request_open_file(dst, target)
            status.set_text('Created %s in %s…' % (os.path.basename(dst), target))
            GLib.timeout_add(600, lambda: (win.destroy(), False)[1])
        except (OSError, ValueError) as exc:
            status.set_text('Could not create file: %s' % exc)

    wire_tap(up_btn, lambda *_: (cur_rel.__setitem__(0, os.path.dirname(cur_rel[0])), render()))
    wire_tap(new_art_btn, on_new_art)
    wire_tap(new_dir_btn, lambda *_: (pending_action.__setitem__(0, ('newdir', None)), input_entry.set_text(''), input_box.set_visible(True), input_entry.grab_focus()))
    wire_tap(input_ok, submit_input)
    input_entry.connect('activate', submit_input)
    wire_tap(input_cancel, lambda *_: input_box.set_visible(False))
    wire_tap(close_btn, lambda *_: win.destroy())
    win.set_child(root)
    win.present()
    render()


def open_report_dialog(app):
    """Simple problem report dialog that saves a reproducible report to the spool."""
    telemetry.emit('dock', 'report_open', code='A03')
    win = _dialog_win(app, 'Report a problem', 700, 700)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=['kiosk-dialog'])
    hdr = Gtk.Box(spacing=10)
    hdr.append(Gtk.Label(label='Report a problem', xalign=0, hexpand=True, css_classes=['heading']))
    send_btn = Gtk.Button(label='Send report', css_classes=['primary'])
    cancel_btn = Gtk.Button(label='Cancel')
    hdr.append(cancel_btn)
    hdr.append(send_btn)
    root.append(hdr)

    root.append(Gtk.Label(label='What kind of problem?', xalign=0, css_classes=['muted']))
    chosen = [REPORT_CATEGORIES[0]]
    cat_box = Gtk.FlowBox(max_children_per_line=3, selection_mode=Gtk.SelectionMode.NONE)
    cat_buttons = []

    def select_cat(_, name):
        chosen[0] = name
        for b, n in cat_buttons:
            (b.add_css_class if n == name else b.remove_css_class)('chip-on')

    for name in REPORT_CATEGORIES:
        cb = Gtk.Button(label=name)
        if name == chosen[0]:
            cb.add_css_class('chip-on')
        wire_tap(cb, select_cat, name)
        cat_box.append(cb)
        cat_buttons.append((cb, name))
    root.append(cat_box)

    root.append(Gtk.Label(label='Tell us what happened (app info and recent events attach automatically):',
                          xalign=0, wrap=True, css_classes=['muted']))
    tv = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, vexpand=True, hexpand=True)
    scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True, min_content_height=200)
    scroll.set_child(tv)
    root.append(scroll)

    status = Gtk.Label(label='', xalign=0, wrap=True, css_classes=['muted'])
    root.append(status)

    def do_send(*_):
        buf = tv.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
        if not text:
            status.set_text('Please type a short note about what went wrong.')
            return
        send_btn.set_sensitive(False)
        status.set_text('Saving report…')
        snap = dock_state_snapshot()

        def worker():
            try:
                telemetry.write_report(chosen[0], text, state=snap)
                ok, err = True, ''
            except OSError as exc:
                ok, err = False, str(exc)

            def done():
                if ok:
                    status.set_text('Saved ✓ — will send automatically when online.')
                    GLib.timeout_add_seconds(2, lambda: (win.destroy(), False)[1])
                else:
                    send_btn.set_sensitive(True)
                    status.set_text('Could not save report: %s' % err)
                return False
            GLib.idle_add(done)
        threading.Thread(target=worker, daemon=True).start()

    wire_tap(send_btn, do_send)
    wire_tap(cancel_btn, lambda *_: (telemetry.emit('dock', 'report_cancel', code='A15'), win.destroy()))
    win.set_child(root)
    win.present()
    tv.grab_focus()


# ---------- Dock Bar Activation ----------

def on_activate(app):
    if app.get_active_window():
        return
    ensure_art_folders()
    provider = Gtk.CssProvider()
    mon = Gdk.Display.get_default().get_monitors().get_item(0)
    if mon:
        LOGICAL_H[0] = mon.get_geometry().height
    telemetry.emit('dock', 'start', attrs={'logical_h': LOGICAL_H[0], 'low_ram': LOW_RAM, 'wm': 'labwc' if is_labwc() else 'gnome-kiosk'})
    provider.load_from_data(CSS + (NARROW if mon and mon.get_geometry().width < 1100 else b''))
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                              Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    box = Gtk.Box(spacing=0)
    box.add_css_class('dock')
    buttons = []
    for a in APPS:
        b = Gtk.Button(label=a[0])
        def on_app_tap(btn, target):
            show(btn, target)
            GLib.timeout_add(300, lambda: mark(buttons) and False)
        wire_tap(b, on_app_tap, a, control_key='app:' + a[0])
        box.append(b)
        buttons.append((b, a))

    files_btn = Gtk.Button(label='Files')
    wire_tap(files_btn, lambda *_: launch_dialog('--files'), control_key='files')
    box.append(files_btn)

    split_btn = Gtk.Button(label='◫ Split')
    split_btn_ref[0] = split_btn
    def on_split_tap(btn):
        toggle_split(btn)
        GLib.timeout_add(300, lambda: mark(buttons) and False)
    wire_tap(split_btn, on_split_tap, control_key='guide')
    box.append(split_btn)

    box.append(Gtk.Box(hexpand=True))

    battery = Gtk.Label(css_classes=['status'])
    backup = Gtk.Label(css_classes=['status'])
    box.append(battery)
    box.append(backup)

    menu_btn = Gtk.Button(label='☰ Menu', css_classes=['menu-btn'])
    wire_tap(menu_btn, lambda *_: launch_dialog('--menu'), control_key='menu')
    box.append(menu_btn)

    try:
        upower = Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SYSTEM, Gio.DBusProxyFlags.NONE, None, 'org.freedesktop.UPower',
            '/org/freedesktop/UPower/devices/DisplayDevice', 'org.freedesktop.UPower.Device', None)
        upower.connect('g-properties-changed', lambda *a: battery.set_text(battery_text(upower)))
    except GLib.Error:
        upower = None

    def update():
        battery.set_text(battery_text(upower))
        backup.set_text(backup_text(compact=True))
        ms = mem_status()
        if ms['avail'] < 350:
            _emit_rate_limited('mem_pressure', {'avail_mb': ms['avail'], 'swap_used_mb': ms['swap_used']}, min_interval_s=60.0)
        return True
    update()
    GLib.timeout_add_seconds(30, update)
    GLib.timeout_add_seconds(1, mark, buttons)

    os.makedirs(RUNDIR, exist_ok=True)
    monitor = Gio.File.new_for_path(RUNDIR).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
    monitor.connect('changed', on_request)
    app.monitor = monitor

    win = Gtk.ApplicationWindow(application=app, title='Dock', decorated=False, resizable=False)
    if LayerShell is not None and LayerShell.is_supported():
        LayerShell.init_for_window(win)
        LayerShell.set_layer(win, LayerShell.Layer.TOP)
        LayerShell.set_anchor(win, LayerShell.Edge.BOTTOM, True)
        LayerShell.set_anchor(win, LayerShell.Edge.LEFT, True)
        LayerShell.set_anchor(win, LayerShell.Edge.RIGHT, True)
        LayerShell.auto_exclusive_zone_enable(win)
        LayerShell.set_namespace(win, 'art-kit-dock')
    win.set_default_size(mon.get_geometry().width if mon else 1280, HEIGHT)
    win.set_child(box)
    win.present()
    show(None, APPS[0])  # start with Krita
    if not os.path.exists(REQUEST) and os.path.exists(REQUEST + '.taken'):
        os.replace(REQUEST + '.taken', REQUEST)
    on_request(None, None, None, Gio.FileMonitorEvent.CREATED)


def run_dialog_mode(mode, extra=None):
    """Run Menu, Wi-Fi, Files, Report, or Memory dialog under org.artkit.Dialog (NON_UNIQUE avoids Menu->Wi-Fi race)."""
    dapp = Gtk.Application(application_id='org.artkit.Dialog', flags=Gio.ApplicationFlags.NON_UNIQUE)

    def on_dialog_activate(a):
        provider = Gtk.CssProvider()
        mon = Gdk.Display.get_default().get_monitors().get_item(0)
        if mon:
            LOGICAL_H[0] = mon.get_geometry().height
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        if mode == '--wifi':
            open_wifi_dialog(a, lambda: None)
        elif mode == '--files':
            open_files_dialog(a)
        elif mode == '--report':
            open_report_dialog(a)
        elif mode == '--memory':
            open_memory_dialog(a, extra or '')
        else:
            open_menu_dialog(a)

    dapp.connect('activate', on_dialog_activate)
    dapp.run([])


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] in ('--menu', '--wifi', '--files', '--report', '--memory'):
        run_dialog_mode(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    else:
        app = Gtk.Application(application_id='org.artkit.Dock')
        app.connect('activate', on_activate)
        app.run([])
