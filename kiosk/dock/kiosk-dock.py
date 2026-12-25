#!/usr/bin/env python3
"""Art Kit dock: one bar at the bottom of the screen (GNOME Kiosk places it: window-config.ini).
Buttons: Krita, Sweet Home 3D, Blender, Library. Right side: battery, backup state, and 2-tap Power menu.
A tap starts the app if it is not running (as a systemd user unit: 70-daily.sh counts unit time), then raises it.
"""
import datetime, json, os, re, subprocess
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk

HEIGHT = 80  # logical pixels; matches set-height in window-config.ini
STATE = '/run/art-kit/backup-state'
# Label, systemd user unit, X11 window class (regex for xdotool), start command (None = service from install.sh).
# All four apps run on X11 (Xwayland): GNOME Kiosk raises an X11 window when xdotool asks (_NET_ACTIVE_WINDOW).
APPS = [
    ('Krita', 'krita-kiosk.service', '^krita$', None),
    ('Sweet Home 3D', 'art-sweethome3d.service', 'sweethome3d', ['flatpak', 'run', 'com.sweethome3d.Sweethome3d']),
    ('Blender', 'art-blender.service', '^blender$', ['flatpak', 'run', 'org.blender.Blender']),
    ('Library', 'art-library.service', '^library-app', None),
]
HEAVY = {'krita-kiosk.service', 'art-sweethome3d.service', 'art-blender.service'}
LIB_APP = APPS[3]
SPLIT_RATIO = 0.36  # left 36% = Library guide, right 64% = active art app
# Flat, quiet bar. Running apps get a short warm line under the name; the app in front gets a light pill.
CSS = b"""
window, .dock { background: #1e1e20; border-top: 1px solid #2c2c30; }
button { min-height: 56px; min-width: 150px; margin: 12px 4px; padding: 0 16px; font-size: 19px; font-weight: 600;
         color: #a8a8ae; background: none; border: none; border-radius: 12px; box-shadow: none; }
button:active { background: #3a3a40; }
button.running { color: #e8e8ec; background-image: linear-gradient(#d9a441, #d9a441);
                 background-size: 28px 4px; background-position: 50% 88%; background-repeat: no-repeat; }
button.front { color: #ffffff; background-color: #34343a; }
@keyframes pulse { from { opacity: 1; } to { opacity: 0.4; } }
button.opening { color: #ffffff; animation: pulse 0.7s ease-in-out infinite alternate; }
button.power { min-width: 56px; padding: 0 14px; font-size: 20px; }
button.danger { color: #ff8a80; }
label.status { color: #8e8e95; font-size: 16px; margin: 0 16px; }
"""
NARROW = b"button { min-width: 0; padding: 0 10px; margin: 12px 2px; } label.status { font-size: 14px; margin: 0 6px; }"


def mem_total_mb():
    try:
        for line in open('/proc/meminfo'):
            if line.startswith('MemTotal:'):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 4096


LOW_RAM = mem_total_mb() < 2800
LOGICAL_H = [0]


def dock_px(sh):
    """True dock height in X11 physical pixels (e.g. 160px on a 2x HiDPI Surface, 80px on 1x displays)."""
    if LOGICAL_H[0] > 0:
        return max(HEIGHT, round(HEIGHT * sh / LOGICAL_H[0]))
    return HEIGHT


def xdo(*args):
    return subprocess.run(['xdotool'] + list(args), capture_output=True, text=True).stdout.split()


def is_dialog(win):
    out = subprocess.run(['xprop', '-id', win, 'WM_TRANSIENT_FOR', '_NET_WM_WINDOW_TYPE'],
                         capture_output=True, text=True).stdout
    return 'window id' in out or '_NET_WM_WINDOW_TYPE_DIALOG' in out


def geom(win):
    try:
        g = dict(l.split('=', 1) for l in subprocess.run(['xdotool', 'getwindowgeometry', '--shell', win],
                 capture_output=True, text=True).stdout.split())
        return tuple(int(g[k]) for k in ('X', 'Y', 'WIDTH', 'HEIGHT'))
    except (ValueError, KeyError):
        return None


def fit(win, rect=None):
    """Size a main app window to rect=(x, y, w, h) or full screen above the dock."""
    try:
        sw, sh = map(int, xdo('getdisplaygeometry'))
    except ValueError:
        return
    g = geom(win)
    if not g:
        return
    x, y, w, h = g
    tx, ty, tw, th = rect if rect else (0, 0, sw, sh - dock_px(sh))
    hints = subprocess.run(['xprop', '-id', win, '_MOTIF_WM_HINTS'], capture_output=True, text=True).stdout
    if '0x2, 0x0, 0x0' not in hints:  # no title bar: no close or minimize buttons
        subprocess.run(['xprop', '-id', win, '-f', '_MOTIF_WM_HINTS', '32c', '-set', '_MOTIF_WM_HINTS', '2, 0, 0, 0, 0'])
        x = -1  # size it again: the frame changed
    if (x, y, w, h) != (tx, ty, tw, th):
        xdo('windowstate', '--remove', 'FULLSCREEN', win)
        xdo('windowstate', '--remove', 'MAXIMIZED_VERT', win)
        xdo('windowstate', '--remove', 'MAXIMIZED_HORZ', win)
        xdo('windowmove', win, str(tx), str(ty))
        xdo('windowsize', win, str(tw), str(th))


def split_rects():
    """(left_guide_rect, right_app_rect) in X11 pixels above the dock."""
    sw, sh = map(int, xdo('getdisplaygeometry'))
    uh = sh - dock_px(sh)
    lw = round(sw * SPLIT_RATIO)
    return (0, 0, lw, uh), (lw, 0, sw - lw, uh)


def clamp_dialog(win):
    """Keep modal/tool dialogs (Create New Document, Save, etc.) completely above the dock."""
    try:
        sw, sh = map(int, xdo('getdisplaygeometry'))
    except ValueError:
        return
    g = geom(win)
    if not g:
        return
    x, y, w, h = g
    usable_h = sh - dock_px(sh) - 16
    usable_w = sw - 32
    new_w = min(w, usable_w)
    new_h = min(h, usable_h)
    new_x = max(16, min(x, sw - new_w - 16))
    new_y = max(16, min(y, usable_h - new_h))
    if (new_x, new_y, new_w, new_h) != (x, y, w, h):
        xdo('windowstate', '--remove', 'FULLSCREEN', win)
        xdo('windowstate', '--remove', 'MAXIMIZED_VERT', win)
        xdo('windowstate', '--remove', 'MAXIMIZED_HORZ', win)
        xdo('windowsize', win, str(new_w), str(new_h))
        xdo('windowmove', win, str(new_x), str(new_y))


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


def raise_app(wmclass):
    wins = windows(wmclass)
    if not wins:
        return None
    mains = [w for w in wins if not is_dialog(w)]
    dlgs = [w for w in wins if is_dialog(w)]
    rect = rect_for(wmclass)
    for w in mains:
        fit(w, rect)
        xdo('windowactivate', w)
    for w in dlgs:
        clamp_dialog(w)
        xdo('windowactivate', w)
    return (dlgs or mains)[0]


def apply_split():
    """Place Library on the left 36% and the current art app on the right 64%."""
    if not split_on[0]:
        return
    art = current_art[0]
    if not running(LIB_APP[1]):
        start(LIB_APP)
    else:
        raise_app(LIB_APP[2])
    if not running(art[1]):
        start(art)
    else:
        raise_app(art[2])


def state(unit):
    return subprocess.run(['systemctl', '--user', 'is-active', unit], capture_output=True, text=True).stdout.strip()


def running(unit):
    return state(unit) not in ('inactive', 'failed', '')


def start(app):
    label, unit, wmclass, cmd = app
    if cmd:  # a transient unit, so 70-daily.sh can count the time
        subprocess.Popen(['systemd-run', '--user', '--quiet', '--collect', '--unit=' + unit] + cmd)
    else:
        subprocess.Popen(['systemctl', '--user', 'start', unit])
    opening[0] = app
    last_start[0] = GLib.get_monotonic_time()
    deadline[0] = GLib.get_monotonic_time() + 120_000_000

    def wait():
        if opening[0] is not app:
            return False
        if raise_app(wmclass) or GLib.get_monotonic_time() > deadline[0]:
            opening[0] = None
            return False
        return True
    GLib.timeout_add(400, wait)


def close_heavy(app):
    """On <= 2 GB devices, politely ask another heavy app to close."""
    wins = [w for w in windows(app[2]) if not is_dialog(w)]
    for win in wins:
        subprocess.run(['wmctrl', '-ic', hex(int(win))])
    if not wins:
        subprocess.run(['systemctl', '--user', 'stop', app[1]])


def show(button, app):
    """Switch to the tapped app immediately. Never closes Library or blocks behind a modal dialog."""
    if app is LIB_APP and button is not None:
        split_on[0] = False  # tapping Library directly shows it full-screen
    elif app[1] in HEAVY:
        current_art[0] = app
    if app is not APPS[0]:
        drop(KRITA_FILE)
    switching[0] = None
    if running(app[1]):
        opening[0] = None
        if split_on[0] and app[1] in HEAVY:
            apply_split()
        else:
            raise_app(app[2])
        return
    # Only close other heavy apps on very low RAM (< 2.8 GB), and never wait more than 3 seconds.
    if LOW_RAM and app[1] in HEAVY:
        others = [a for a in APPS if a is not app and a[1] in HEAVY and running(a[1])]
        for a in others:
            close_heavy(a)
        if others:
            switching[0] = app
            give_up[0] = GLib.get_monotonic_time() + 3_000_000
            def step():
                target = switching[0]
                if target is None:
                    return False
                if any(running(a[1]) for a in others) and GLib.get_monotonic_time() < give_up[0]:
                    return True
                switching[0] = None
                start(target)
                return False
            GLib.timeout_add(300, step)
            return
    start(app)


def toggle_split(button=None):
    """Show or hide the Library guide side-by-side with the active art app."""
    split_on[0] = not split_on[0]
    if split_on[0]:
        apply_split()
    else:
        raise_app(current_art[0][2])


give_up = [0]


def drop(path):
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def on_request(monitor, f, other, event):
    """The Library asks: open a file in Krita."""
    if event not in (Gio.FileMonitorEvent.CREATED, Gio.FileMonitorEvent.CHANGES_DONE_HINT,
                     Gio.FileMonitorEvent.MOVED_IN, Gio.FileMonitorEvent.RENAMED) or not os.path.exists(REQUEST):
        return
    try:
        os.replace(REQUEST, REQUEST + '.taken')
        req = json.load(open(REQUEST + '.taken'))
    except (OSError, ValueError):
        return
    krita = APPS[0]
    if state(krita[1]) == 'active':
        subprocess.Popen(['/opt/art-kit/dock/krita-open', req['file']], env=dict(os.environ, QT_QPA_PLATFORM='xcb'))
        raise_app(krita[2])
    else:
        with open(KRITA_FILE, 'w') as fh:
            fh.write(req['file'])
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


def front_class():
    r = subprocess.run(['xdotool', 'getactivewindow', 'getwindowclassname'], capture_output=True, text=True)
    return r.stdout.strip().lower()


def mark(buttons):
    """Show which apps run and which one is in front; keep main windows and dialogs above the dock."""
    if (not switching[0] and not opening[0] and GLib.get_monotonic_time() - last_start[0] > 10_000_000
            and not any(running(a[1]) for a in APPS)):
        show(None, APPS[0])  # she quit the last app: open Krita again
    front = front_class()
    active = (xdo('getactivewindow') or [None])[0]
    for b, (label, unit, wmclass, cmd) in buttons:
        if split_on[0] and (wmclass == LIB_APP[2] or wmclass == current_art[0][2]):
            for w in windows(wmclass):
                if is_dialog(w):
                    clamp_dialog(w)
                else:
                    fit(w, rect_for(wmclass))
        elif active and re.search(wmclass, front):
            if is_dialog(active):
                clamp_dialog(active)
            else:
                fit(active)
        on = subprocess.run(['systemctl', '--user', '-q', 'is-active', unit]).returncode == 0
        (b.add_css_class if on else b.remove_css_class)('running')
        is_front = on and (re.search(wmclass, front) or (split_on[0] and wmclass in (LIB_APP[2], current_art[0][2])))
        (b.add_css_class if is_front else b.remove_css_class)('front')
        b.set_label('Opening…' if opening[0] and opening[0][0] == label else label)
        (b.add_css_class if opening[0] and opening[0][0] == label else b.remove_css_class)('opening')
    if split_btn_ref[0] is not None:
        (split_btn_ref[0].add_css_class if split_on[0] else split_btn_ref[0].remove_css_class)('front')
        split_btn_ref[0].set_label('Hide Guide' if split_on[0] else '◫ Guide')
    return True


def wire_tap(btn, fn, *args):
    """Respond to mouse, finger touch, AND Surface Pen / Wacom stylus taps on GTK4 Wayland."""
    last = [0]
    def fire(*_):
        now = GLib.get_monotonic_time()
        if now - last[0] < 350_000:
            return
        last[0] = now
        fn(btn, *args)
    btn.connect('clicked', fire)
    if hasattr(Gtk, 'GestureStylus'):
        gs = Gtk.GestureStylus.new()
        gs.connect('down', lambda *_: fire())
        btn.add_controller(gs)


def ago(t):
    m = int((datetime.datetime.now(datetime.timezone.utc) - t).total_seconds() // 60)
    return 'just now' if m < 1 else '%d min ago' % m if m < 60 else '%d h ago' % (m // 60) if m < 2880 else '%d days ago' % (m // 1440)


def backup_text():
    try:
        word, when = open(STATE).read().split()[:2]
        if word == 'ok':
            return '✓ Backed up ' + ago(datetime.datetime.fromisoformat(when))
        if word == 'sync':
            return '↻ Syncing'
    except (OSError, ValueError):
        pass
    return '✗ Not backed up'


def battery_text(upower):
    if upower is None:
        return ''
    pct = upower.get_cached_property('Percentage')
    present = upower.get_cached_property('IsPresent')
    if pct is None or present is None or not present.unpack():
        return ''
    return 'Battery %d%%' % pct.unpack()


def on_activate(app):
    if app.get_active_window():
        return
    provider = Gtk.CssProvider()
    mon = Gdk.Display.get_default().get_monitors().get_item(0)
    if mon:
        LOGICAL_H[0] = mon.get_geometry().height
    provider.load_from_data(CSS + (NARROW if mon and mon.get_geometry().width < 1200 else b''))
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
        wire_tap(b, on_app_tap, a)
        box.append(b)
        buttons.append((b, a))
    split_btn = Gtk.Button(label='◫ Guide')
    split_btn_ref[0] = split_btn
    def on_split_tap(btn):
        toggle_split(btn)
        GLib.timeout_add(300, lambda: mark(buttons) and False)
    wire_tap(split_btn, on_split_tap)
    box.append(split_btn)
    box.append(Gtk.Box(hexpand=True))
    battery = Gtk.Label(css_classes=['status'])
    backup = Gtk.Label(css_classes=['status'])
    box.append(battery)
    box.append(backup)

    # 2-tap inline power bar (works in the 80px dock with no Wayland popover clipping).
    power_btn = Gtk.Button(label='⏻', css_classes=['power'])
    power_bar = Gtk.Box(spacing=0, visible=False)
    hide_id = [0]

    def close_power(*_):
        if hide_id[0]:
            GLib.source_remove(hide_id[0])
            hide_id[0] = 0
        power_bar.set_visible(False)
        power_btn.set_visible(True)
        battery.set_visible(True)
        backup.set_visible(True)
        return False

    def open_power(*_):
        power_btn.set_visible(False)
        battery.set_visible(False)
        backup.set_visible(False)
        power_bar.set_visible(True)
        if hide_id[0]:
            GLib.source_remove(hide_id[0])
        hide_id[0] = GLib.timeout_add_seconds(10, close_power)

    def do_power(_, action):
        close_power()
        subprocess.Popen(['systemctl', action, '-i', '--no-ask-password'])

    for lbl, act, cls in [('Sleep', 'suspend', ['power']), ('Restart', 'reboot', ['power']),
                          ('Shut down', 'poweroff', ['power', 'danger'])]:
        pb = Gtk.Button(label=lbl, css_classes=cls)
        wire_tap(pb, do_power, act)
        power_bar.append(pb)
    cancel_btn = Gtk.Button(label='✕', css_classes=['power'])
    wire_tap(cancel_btn, close_power)
    power_bar.append(cancel_btn)
    wire_tap(power_btn, open_power)
    box.append(power_bar)
    box.append(power_btn)

    try:
        upower = Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SYSTEM, Gio.DBusProxyFlags.NONE, None, 'org.freedesktop.UPower',
            '/org/freedesktop/UPower/devices/DisplayDevice', 'org.freedesktop.UPower.Device', None)
        upower.connect('g-properties-changed', lambda *a: battery.set_text(battery_text(upower)))
    except GLib.Error:
        upower = None

    def update():
        battery.set_text(battery_text(upower))
        backup.set_text(backup_text())
        return True
    update()
    GLib.timeout_add_seconds(60, update)
    GLib.timeout_add_seconds(1, mark, buttons)

    os.makedirs(RUNDIR, exist_ok=True)
    monitor = Gio.File.new_for_path(RUNDIR).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
    monitor.connect('changed', on_request)
    app.monitor = monitor

    win = Gtk.ApplicationWindow(application=app, title='Dock', decorated=False, resizable=False)
    win.set_default_size(mon.get_geometry().width if mon else 1280, HEIGHT)
    win.set_child(box)
    win.present()
    show(None, APPS[0])  # start with Krita in front
    if not os.path.exists(REQUEST) and os.path.exists(REQUEST + '.taken'):
        os.replace(REQUEST + '.taken', REQUEST)
    on_request(None, None, None, Gio.FileMonitorEvent.CREATED)


app = Gtk.Application(application_id='org.artkit.Dock')
app.connect('activate', on_activate)
app.run([])
