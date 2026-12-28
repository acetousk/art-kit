#!/usr/bin/env python3
"""Local-only telemetry spool, frustration signals, Wi-Fi parser, and problem report bundler.

The kid account has no network (nftables). UI processes write structured JSONL events and
problem reports to /var/spool/art-kit; root-owned systemd jobs ship them when configured.
"""
from collections import deque
import datetime, json, os, re, subprocess, time, uuid

SPOOL_DIR = os.environ.get('ART_KIT_SPOOL_DIR', '/var/spool/art-kit')
MAX_SPOOL_BYTES = 2 * 1024 * 1024  # 2 MiB rotation cap
MAX_TRAIL = 20
MAX_DELTA_MS = 60000

# Compact zero-PII action/error event codes for machine-parseable report trails (AppReportV1).
VALID_CODES = frozenset({
    'A01', 'A02', 'A03', 'A04', 'A05', 'A06', 'A07', 'A08',
    'A09', 'A10', 'A11', 'A12', 'A13', 'A14', 'A15', 'A16',
    'E01', 'E02', 'E03', 'E04',
})


def spool_path(*parts):
    base = os.environ.get('ART_KIT_SPOOL_DIR', SPOOL_DIR)
    return os.path.join(base, *parts)


class EventTrail:
    """Bounded ring buffer of recent compact event codes with inter-event delta_ms."""
    def __init__(self, maxlen=MAX_TRAIL):
        self._items = deque(maxlen=maxlen)
        self._last_ms = None

    def add(self, code, now_ms=None):
        if code not in VALID_CODES:
            return
        now = int(time.monotonic() * 1000) if now_ms is None else int(now_ms)
        delta = 0 if self._last_ms is None else max(0, min(MAX_DELTA_MS, now - self._last_ms))
        self._last_ms = now
        self._items.append((code, delta))

    def format_trace(self):
        if not self._items:
            return 'none'
        return ','.join('%s.%d' % (c, d) for c, d in self._items)

    def header(self):
        return 'AppReportV1 ' + self.format_trace()


class RageDetector:
    """Detect repeated taps on the same control within a short window (frustration signal)."""
    def __init__(self, threshold=3, window_s=2.0):
        self.threshold = threshold
        self.window_s = window_s
        self._taps = {}

    def record(self, key, now_s=None):
        now = time.monotonic() if now_s is None else float(now_s)
        q = self._taps.setdefault(key, deque())
        q.append(now)
        cutoff = now - self.window_s
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= self.threshold:
            count = len(q)
            q.clear()
            return count
        return 0


TRAIL = EventTrail()
RAGE = RageDetector()


def emit(component, event, severity='INFO', attrs=None, duration_ms=None, code=None):
    """Append one structured telemetry event to the local spool. Never raises."""
    if code:
        TRAIL.add(code)
    rec = {
        'ts_ns': time.time_ns(),
        'component': component,
        'event': event,
        'severity': severity,
        'attrs': _clean_attrs(attrs or {}),
    }
    if duration_ms is not None:
        rec['duration_ms'] = round(float(duration_ms), 2)
    if code and code in VALID_CODES:
        rec['code'] = code
    path = spool_path('telemetry.jsonl')
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            if os.path.getsize(path) >= MAX_SPOOL_BYTES:
                os.replace(path, path + '.1')
        except OSError:
            pass
        with open(path, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(rec, separators=(',', ':')) + '\n')
    except OSError:
        pass
    return rec


def _clean_attrs(attrs):
    out = {}
    for k, v in attrs.items():
        if any(s in k.lower() for s in ('password', 'secret', 'token', 'passphrase', 'key')):
            continue
        if isinstance(v, (bool, int, float)):
            out[str(k)] = v
        elif v is not None:
            out[str(k)] = str(v)[:300]
    return out


def parse_nmcli_wifi(raw_text):
    """Parse `nmcli -t -f IN-USE,SIGNAL,SECURITY,SSID dev wifi list` output.

    Returns deduplicated networks sorted by (connected, signal) descending.
    """
    best = {}
    for line in (raw_text or '').splitlines():
        if not line.strip():
            continue
        # nmcli -t escapes literal colons inside fields as \:
        parts = re.split(r'(?<!\\):', line, maxsplit=3)
        if len(parts) < 4:
            continue
        in_use, sig_s, sec, ssid = (p.replace('\\:', ':').strip() for p in parts)
        if not ssid:
            continue
        try:
            signal = max(0, min(100, int(sig_s)))
        except ValueError:
            signal = 0
        connected = (in_use == '*')
        secured = bool(sec and sec != '--')
        cur = best.get(ssid)
        if cur is None or (connected, signal) > (cur['connected'], cur['signal']):
            best[ssid] = {'ssid': ssid, 'signal': signal, 'secured': secured, 'connected': connected}
    return sorted(best.values(), key=lambda n: (n['connected'], n['signal'], n['ssid'].lower()), reverse=True)


def _cmd(argv, timeout=3):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or '').strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def read_recent_events(limit=30):
    """Read the last `limit` telemetry events from the local spool."""
    path = spool_path('telemetry.jsonl')
    try:
        with open(path, encoding='utf-8') as fh:
            lines = deque(fh, maxlen=limit)
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def collect_repro_bundle(state=None):
    """Collect zero-PII diagnostic context so a problem report can be reproduced."""
    state = dict(state or {})
    units = ['art-dock.service', 'krita-kiosk.service', 'art-library.service',
             'art-sweethome3d.service', 'art-blender.service']
    unit_states = {u: _cmd(['systemctl', '--user', 'is-active', u]) or 'unknown' for u in units}
    display_geom = _cmd(['xdotool', 'getdisplaygeometry'])
    windows_raw = _cmd(['wmctrl', '-lGx'])
    # Redact window titles that might contain artwork filenames; keep window id, geometry, class.
    window_lines = []
    for line in windows_raw.splitlines()[:20]:
        cols = line.split(None, 8)
        if len(cols) >= 7:
            window_lines.append(' '.join(cols[:7]))
    journal = _cmd([
        'journalctl', '--user', '-n', '25', '--no-pager', '-o', 'short-iso',
        '-u', 'art-dock.service', '-u', 'krita-kiosk.service', '-u', 'art-library.service',
    ])
    return {
        'timestamp_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
        'kernel': _cmd(['uname', '-r']),
        'display': display_geom,
        'state': _clean_attrs(state),
        'units': unit_states,
        'iptsd': _cmd(['systemctl', 'is-active', 'iptsd@*']) or 'n/a',
        'wifi': _cmd(['nmcli', '-t', '-f', 'DEVICE,TYPE,STATE', 'dev', 'status']),
        'memory': _cmd(['free', '-m']),
        'windows': '\n'.join(window_lines),
        'recent_events': read_recent_events(25),
        'journal_tail': '\n'.join(journal.splitlines()[-25:]),
    }


def format_report_markdown(category, description, bundle, trail_header=None):
    """Build a structured, reproducible Markdown body starting with AppReportV1."""
    hdr = trail_header or TRAIL.header()
    desc = (description or '').strip()[:2500]
    cat = (category or 'Other').strip()[:60]
    events_lines = []
    for ev in bundle.get('recent_events', [])[-15:]:
        ts = datetime.datetime.fromtimestamp(ev.get('ts_ns', 0) / 1e9, tz=datetime.timezone.utc).strftime('%H:%M:%S')
        dur = ' (%sms)' % ev['duration_ms'] if 'duration_ms' in ev else ''
        attrs = json.dumps(ev.get('attrs', {}), separators=(',', ':')) if ev.get('attrs') else ''
        events_lines.append('- `%s` [%s] `%s.%s`%s %s' % (
            ts, ev.get('severity', 'INFO'), ev.get('component', '?'), ev.get('event', '?'), dur, attrs))
    units_md = '\n'.join('- `%s`: `%s`' % (k, v) for k, v in sorted((bundle.get('units') or {}).items()))
    state_md = '\n'.join('- `%s`: `%s`' % (k, v) for k, v in sorted((bundle.get('state') or {}).items()))
    parts = [
        hdr,
        '',
        '## Problem Report',
        '- **Category:** %s' % cat,
        '- **Time (UTC):** %s' % bundle.get('timestamp_utc', ''),
        '- **Kernel:** `%s`' % bundle.get('kernel', ''),
        '- **Display:** `%s`' % bundle.get('display', ''),
        '- **iptsd:** `%s`' % bundle.get('iptsd', ''),
        '',
        '### What happened',
        desc or '(no description entered)',
        '',
        '<details><summary>Reproduction context</summary>',
        '',
        '#### App state',
        state_md or '(none)',
        '',
        '#### Services',
        units_md or '(none)',
        '',
        '#### Window geometry (`wmctrl -lGx`, titles redacted)',
        '```',
        bundle.get('windows') or '(none)',
        '```',
        '',
        '#### Wi-Fi & Memory',
        '```',
        (bundle.get('wifi') or '(none)') + '\n\n' + (bundle.get('memory') or '(none)'),
        '```',
        '',
        '#### Recent telemetry events',
        '\n'.join(events_lines) or '(none)',
        '',
        '#### Recent user journal',
        '```',
        bundle.get('journal_tail') or '(none)',
        '```',
        '</details>',
    ]
    return '\n'.join(parts)


def build_spool_trail(events=None):
    """Build an AppReportV1 event trail from recent coded spool events (works across processes)."""
    items = read_recent_events(60) if events is None else events
    coded = [ev for ev in items if ev.get('code') in VALID_CODES][-MAX_TRAIL:]
    if not coded:
        return TRAIL.format_trace()
    parts = []
    prev_ms = None
    for ev in coded:
        ts_ms = int(ev.get('ts_ns', 0) // 1_000_000)
        delta = 0 if prev_ms is None else max(0, min(MAX_DELTA_MS, ts_ms - prev_ms))
        prev_ms = ts_ms
        parts.append('%s.%d' % (ev['code'], delta))
    return ','.join(parts)


def write_report(category, description, state=None, bundle=None):
    """Save a problem report atomically into /var/spool/art-kit/reports/ for root shipping."""
    report_id = str(uuid.uuid4())
    cat = (category or 'Other').strip()[:60]
    first_line = next((l.strip() for l in (description or '').splitlines() if l.strip()), 'Problem report')
    title = '[%s] %s' % (cat, first_line[:110])
    bundle = collect_repro_bundle(state) if bundle is None else bundle
    trace = build_spool_trail(bundle.get('recent_events'))
    body = format_report_markdown(cat, description, bundle, trail_header='AppReportV1 ' + trace)
    record = {
        'id': report_id,
        'created_at': bundle.get('timestamp_utc') or datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
        'category': cat,
        'title': title[:200],
        'body': body,
        'trace': trace,
    }
    reports_dir = spool_path('reports')
    os.makedirs(reports_dir, exist_ok=True)
    fname = '%d-%s.json' % (int(time.time()), report_id[:8])
    tmp = os.path.join(reports_dir, '.' + fname + '.tmp')
    dst = os.path.join(reports_dir, fname)
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(record, fh, indent=2)
    os.replace(tmp, dst)
    emit('dock', 'report_spooled', attrs={'category': cat, 'report_id': report_id[:8]}, code='A11')
    return dst, record
