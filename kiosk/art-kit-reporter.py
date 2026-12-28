#!/usr/bin/env python3
"""Root-owned problem report shipper for Art Kit.

Reads spooled JSON reports from /var/spool/art-kit/reports/ and submits each one to the
issue tracker endpoint configured in /etc/art-kit/reporter.conf (mode 600, root-only).
Supports standard Forgejo/GitHub REST issue endpoints as well as confidential issue fields.
ISSUE_FORMAT=packet posts to a keyless anonymous report inbox instead (one form field, `packet`).
Spooled reports stay queued on network errors and retry automatically on the next timer tick.
"""
import json, os, shutil, sys, urllib.error, urllib.parse, urllib.request

CONF_PATH = os.environ.get('ART_KIT_REPORTER_CONF', '/etc/art-kit/reporter.conf')
REPORTS_DIR = os.environ.get('ART_KIT_REPORTS_DIR', '/var/spool/art-kit/reports')
KEEP_SENT = 50
PACKET_TITLE_MAX = 200
PACKET_BODY_MAX = 4000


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


def build_issue_payload(report, cfg):
    payload = {
        'title': str(report.get('title') or 'Problem report')[:200],
        'body': str(report.get('body') or ''),
    }
    if str(cfg.get('ISSUE_CONFIDENTIAL', 'false')).lower() in ('1', 'true', 'yes'):
        payload['confidential'] = True
        payload['sourceFormat'] = 'markdown'
        if report.get('id'):
            payload['operationId'] = str(report['id'])
    labels_raw = cfg.get('ISSUE_LABELS', '').strip()
    if labels_raw:
        labels = [x.strip() for x in labels_raw.split(',') if x.strip()]
        if labels:
            payload['labels'] = labels
    return payload


def is_packet(cfg):
    return cfg.get('ISSUE_FORMAT', '').strip().lower() == 'packet'


def _cut(text, limit):
    """Cut to `limit` UTF-16 units, the way the inbox counts length."""
    return text.encode('utf-16-le', 'ignore')[:limit * 2].decode('utf-16-le', 'ignore')


def build_packet_payload(report, cfg):
    """Always confidential. The report id is the operation id, so a retry never files a duplicate."""
    body = str(report.get('body') or '')
    if body.startswith('AppReportV1 '):  # the inbox adds this line itself from `trace`
        body = body.partition('\n')[2]
    packet = {
        'format': 'local.issue.v1',
        'project': cfg.get('ISSUE_PROJECT', '').strip(),
        'title': _cut(' '.join(str(report.get('title') or 'Problem report').split()), PACKET_TITLE_MAX),
        'body': _cut(body.strip() or 'Problem report', PACKET_BODY_MAX),
        'operationId': str(report.get('id') or ''),
        'confidential': True,
    }
    if report.get('trace') and report['trace'] != 'none':
        packet['trace'] = str(report['trace'])
    return {'packet': json.dumps(packet, separators=(',', ':'))}


def packet_accepted(reply, report):
    """HTTP 200 alone is no receipt: the inbox must accept this very report."""
    try:
        data = json.loads(reply)
    except ValueError:
        return False
    return isinstance(data, dict) and data.get('accepted') is True and data.get('operationId') == report.get('id')


def build_auth_headers(cfg):
    if is_packet(cfg):
        return {'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json', 'X-App-Report': '1'}
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    token = cfg.get('ISSUE_API_TOKEN', '').strip()
    if token:
        header_name = cfg.get('ISSUE_AUTH_HEADER', 'Authorization').strip() or 'Authorization'
        prefix = cfg.get('ISSUE_AUTH_PREFIX', 'Bearer ')
        # Preserve trailing space if user configured e.g. ISSUE_AUTH_PREFIX="Bearer" or "token"
        if prefix and not prefix.endswith(' '):
            prefix += ' '
        headers[header_name] = prefix + token
    extra = cfg.get('ISSUE_EXTRA_HEADERS', '').strip()
    if extra:
        for item in extra.split(';'):
            if ':' in item:
                k, v = item.split(':', 1)
                if k.strip():
                    headers[k.strip()] = v.strip()
    return headers


def post_issue(url, payload, headers, timeout=15):
    if headers.get('Content-Type') == 'application/x-www-form-urlencoded':
        body = urllib.parse.urlencode(payload).encode('utf-8')
    else:
        body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers=headers, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read().decode('utf-8', errors='replace')


def _prune_sent(sent_dir, keep=KEEP_SENT):
    try:
        files = sorted(f for f in os.listdir(sent_dir) if f.endswith('.json'))
        for old in files[:-keep]:
            os.remove(os.path.join(sent_dir, old))
    except OSError:
        pass


def process_spool(conf_path=CONF_PATH, reports_dir=REPORTS_DIR, sender=post_issue):
    """Send all pending reports in `reports_dir`. Returns (sent_count, failed_count)."""
    cfg = load_conf(conf_path)
    api_url = cfg.get('ISSUE_API_URL', '').strip()
    if not api_url or not os.path.isdir(reports_dir):
        return 0, 0
    headers = build_auth_headers(cfg)
    sent_dir = os.path.join(reports_dir, 'sent')
    sent = failed = 0
    pending = sorted(f for f in os.listdir(reports_dir) if f.endswith('.json') and not f.startswith('.'))
    for fname in pending:
        fpath = os.path.join(reports_dir, fname)
        try:
            with open(fpath, encoding='utf-8') as fh:
                report = json.load(fh)
        except (OSError, ValueError):
            failed += 1
            continue
        payload = build_packet_payload(report, cfg) if is_packet(cfg) else build_issue_payload(report, cfg)
        try:
            status, reply = sender(api_url, payload, headers)
            if 200 <= status < 300 and (not is_packet(cfg) or packet_accepted(reply, report)):
                os.makedirs(sent_dir, exist_ok=True)
                shutil.move(fpath, os.path.join(sent_dir, fname))
                sent += 1
            else:
                print('report %s not accepted: HTTP %s' % (fname, status), file=sys.stderr)
                failed += 1
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            print('report %s deferred: %s' % (fname, exc), file=sys.stderr)
            failed += 1
    if sent:
        _prune_sent(sent_dir)
    return sent, failed


def main():
    sent, failed = process_spool()
    if sent:
        print('submitted %d report(s)' % sent)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
