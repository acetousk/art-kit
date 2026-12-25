#!/usr/bin/env python3
"""Root-owned OTLP/HTTP JSON telemetry shipper for Art Kit.

Reads local JSONL events from /var/spool/art-kit/telemetry.jsonl, appends a system health
snapshot, and exports OTLP/HTTP JSON to the configured endpoint in /etc/art-kit/telemetry.conf.
Does nothing when /etc/art-kit/telemetry.conf is absent or OTEL_LOGS_URL is empty.
"""
import hashlib, json, os, socket, subprocess, sys, time, urllib.error, urllib.request

CONF_PATH = os.environ.get('ART_KIT_TELEMETRY_CONF', '/etc/art-kit/telemetry.conf')
SPOOL_FILE = os.environ.get('ART_KIT_SPOOL_FILE', '/var/spool/art-kit/telemetry.jsonl')
CURSOR_FILE = os.environ.get('ART_KIT_CURSOR_FILE', '/var/lib/art-kit/telemetry.cursor')
REPORTS_DIR = os.environ.get('ART_KIT_REPORTS_DIR', '/var/spool/art-kit/reports')
BATCH_LIMIT = 200

SEVERITY_NUM = {'DEBUG': 5, 'INFO': 9, 'WARN': 13, 'WARNING': 13, 'ERROR': 17, 'FATAL': 21}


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


def _otlp_attr(k, v):
    if isinstance(v, bool):
        return {'key': str(k), 'value': {'boolValue': v}}
    if isinstance(v, int):
        return {'key': str(k), 'value': {'intValue': str(v)}}
    if isinstance(v, float):
        return {'key': str(k), 'value': {'doubleValue': v}}
    return {'key': str(k), 'value': {'stringValue': str(v)}}


def _run(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def collect_health_event():
    """Compact system health telemetry event (memory, swap, iptsd, Wi-Fi, pending reports)."""
    mem_used_mb = mem_total_mb = swap_used_mb = 0
    try:
        info = {}
        for line in open('/proc/meminfo', encoding='utf-8'):
            parts = line.split()
            if len(parts) >= 2:
                info[parts[0].rstrip(':')] = int(parts[1]) // 1024
        mem_total_mb = info.get('MemTotal', 0)
        mem_used_mb = max(0, mem_total_mb - info.get('MemAvailable', 0))
        swap_used_mb = max(0, info.get('SwapTotal', 0) - info.get('SwapFree', 0))
    except OSError:
        pass
    wifi_connected = ':connected:' in _run(['nmcli', '-t', '-f', 'TYPE,STATE,CONNECTION', 'dev', 'status'])
    iptsd_state = _run(['systemctl', 'is-active', 'iptsd@*']) or 'inactive'
    pending_reports = 0
    try:
        pending_reports = sum(1 for f in os.listdir(REPORTS_DIR) if f.endswith('.json') and not f.startswith('.'))
    except OSError:
        pass
    return {
        'ts_ns': time.time_ns(),
        'component': 'system',
        'event': 'sys.health',
        'severity': 'INFO',
        'attrs': {
            'mem_used_mb': mem_used_mb,
            'mem_total_mb': mem_total_mb,
            'swap_used_mb': swap_used_mb,
            'wifi_connected': wifi_connected,
            'iptsd_state': iptsd_state,
            'pending_reports': pending_reports,
        },
    }


def read_spool_batch(spool_file=SPOOL_FILE, cursor_file=CURSOR_FILE, limit=BATCH_LIMIT):
    """Read up to `limit` new JSONL records from `spool_file` using inode+offset cursor."""
    if not os.path.isfile(spool_file):
        return [], None
    st = os.stat(spool_file)
    cur_inode, cur_off = 0, 0
    try:
        with open(cursor_file, encoding='utf-8') as cf:
            saved = json.load(cf)
        cur_inode = int(saved.get('inode', 0))
        cur_off = int(saved.get('offset', 0))
    except (OSError, ValueError, TypeError):
        pass
    if cur_inode != st.st_ino or cur_off > st.st_size:
        cur_off = 0
    records = []
    with open(spool_file, 'rb') as fh:
        fh.seek(cur_off)
        while len(records) < limit:
            line = fh.readline()
            if not line:
                break
            if not line.endswith(b'\n'):
                # Partial line still being written; rewind and read next run.
                fh.seek(-len(line), os.SEEK_CUR)
                break
            try:
                records.append(json.loads(line.decode('utf-8')))
            except ValueError:
                continue
        new_off = fh.tell()
    return records, {'inode': st.st_ino, 'offset': new_off}


def save_cursor(cursor, cursor_file=CURSOR_FILE):
    if cursor is None:
        return
    os.makedirs(os.path.dirname(cursor_file), exist_ok=True)
    tmp = cursor_file + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(cursor, fh)
    os.replace(tmp, cursor_file)


def build_otlp_logs(records, service_name='art-kit', host=None):
    host = host or socket.gethostname()
    log_records = []
    for r in records:
        sev = str(r.get('severity', 'INFO')).upper()
        attrs = dict(r.get('attrs') or {})
        attrs['component'] = r.get('component', 'unknown')
        attrs['event.name'] = r.get('event', 'unknown')
        if 'duration_ms' in r:
            attrs['duration_ms'] = r['duration_ms']
        if 'code' in r:
            attrs['event.code'] = r['code']
        log_records.append({
            'timeUnixNano': str(int(r.get('ts_ns') or time.time_ns())),
            'severityNumber': SEVERITY_NUM.get(sev, 9),
            'severityText': sev,
            'body': {'stringValue': '%s.%s' % (r.get('component', 'kiosk'), r.get('event', 'event'))},
            'attributes': [_otlp_attr(k, v) for k, v in sorted(attrs.items())],
        })
    return {
        'resourceLogs': [{
            'resource': {'attributes': [
                _otlp_attr('service.name', service_name),
                _otlp_attr('host.name', host),
            ]},
            'scopeLogs': [{'scope': {'name': 'art-kit'}, 'logRecords': log_records}],
        }]
    }


def build_otlp_traces(records, service_name='art-kit', host=None):
    """Build OTLP spans for events that carry a duration_ms measurement."""
    host = host or socket.gethostname()
    spans = []
    for r in records:
        if 'duration_ms' not in r:
            continue
        end_ns = int(r.get('ts_ns') or time.time_ns())
        dur_ns = max(0, int(float(r['duration_ms']) * 1_000_000))
        start_ns = max(0, end_ns - dur_ns)
        seed = ('%s:%s:%s' % (end_ns, r.get('component'), r.get('event'))).encode()
        digest = hashlib.sha256(seed).hexdigest()
        attrs = dict(r.get('attrs') or {})
        attrs['component'] = r.get('component', 'unknown')
        if 'code' in r:
            attrs['event.code'] = r['code']
        status_code = 2 if str(r.get('severity', '')).upper() in ('ERROR', 'FATAL') else 1
        spans.append({
            'traceId': digest[:32],
            'spanId': digest[32:48],
            'name': '%s.%s' % (r.get('component', 'kiosk'), r.get('event', 'op')),
            'kind': 1,
            'startTimeUnixNano': str(start_ns),
            'endTimeUnixNano': str(end_ns),
            'attributes': [_otlp_attr(k, v) for k, v in sorted(attrs.items())],
            'status': {'code': status_code},
        })
    if not spans:
        return None
    return {
        'resourceSpans': [{
            'resource': {'attributes': [
                _otlp_attr('service.name', service_name),
                _otlp_attr('host.name', host),
            ]},
            'scopeSpans': [{'scope': {'name': 'art-kit'}, 'spans': spans}],
        }]
    }


def post_json(url, payload, headers=None, timeout=12):
    body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    hdrs = {'Content-Type': 'application/json'}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=body, headers=hdrs, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status


def ship_once(conf_path=CONF_PATH, spool_file=SPOOL_FILE, cursor_file=CURSOR_FILE,
              include_health=True, sender=post_json):
    cfg = load_conf(conf_path)
    logs_url = cfg.get('OTEL_LOGS_URL', '').strip()
    traces_url = cfg.get('OTEL_TRACES_URL', '').strip()
    if not logs_url and not traces_url:
        return 0
    headers = {}
    auth_val = cfg.get('OTEL_AUTH_HEADER', '').strip()
    if auth_val:
        headers['Authorization'] = auth_val
    service_name = cfg.get('OTEL_SERVICE_NAME', 'art-kit').strip() or 'art-kit'
    records, cursor = read_spool_batch(spool_file, cursor_file)
    batch = list(records)
    if include_health:
        batch.append(collect_health_event())
    if not batch:
        return 0
    if logs_url:
        status = sender(logs_url, build_otlp_logs(batch, service_name=service_name), headers=headers)
        if not (200 <= status < 300):
            raise RuntimeError('OTLP logs HTTP %d' % status)
    if traces_url:
        trace_payload = build_otlp_traces(batch, service_name=service_name)
        if trace_payload:
            status = sender(traces_url, trace_payload, headers=headers)
            if not (200 <= status < 300):
                raise RuntimeError('OTLP traces HTTP %d' % status)
    save_cursor(cursor, cursor_file)
    return len(batch)


def main():
    try:
        n = ship_once()
        if n:
            print('shipped %d telemetry events' % n)
    except (urllib.error.URLError, OSError, RuntimeError) as exc:
        print('telemetry ship deferred: %s' % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
