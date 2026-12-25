"""Automated tests for Art Kit kiosk good flows, bad flows, telemetry, Wi-Fi parser, and problem reporter."""
import importlib.util, json, os, sys, tempfile, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'kiosk', 'dock'))
sys.path.insert(0, os.path.join(ROOT, 'kiosk'))

import telemetry


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


shipper = _load_module('art_kit_telemetry', os.path.join(ROOT, 'kiosk', 'art-kit-telemetry.py'))
reporter = _load_module('art_kit_reporter', os.path.join(ROOT, 'kiosk', 'art-kit-reporter.py'))
backup_rsync = _load_module('art_kit_backup_rsync', os.path.join(ROOT, 'kiosk', 'art-kit-backup-rsync.py'))


def _load_dock_headless():
    """Import kiosk-dock.py with minimal gi stubs so geometry/logic tests run without GTK/X11."""
    fake_gi = types.ModuleType('gi')
    fake_gi.require_version = lambda *a, **kw: None
    fake_repo = types.ModuleType('gi.repository')
    fake_repo.GLib = types.SimpleNamespace(get_user_runtime_dir=lambda: '/tmp', get_monotonic_time=lambda: 0)
    fake_repo.Gio = types.SimpleNamespace()
    fake_repo.Gdk = types.SimpleNamespace()
    fake_repo.Gtk = types.SimpleNamespace()
    with mock.patch.dict(sys.modules, {'gi': fake_gi, 'gi.repository': fake_repo}):
        return _load_module('kiosk_dock_test', os.path.join(ROOT, 'kiosk', 'dock', 'kiosk-dock.py'))


dock = _load_dock_headless()


class TestGeometryFlows(unittest.TestCase):
    """GF-01, GF-03, BF-04: HiDPI dock height, split layout, and dialog clamping."""

    def test_dock_px_1x_and_2x_hidpi(self):
        dock.LOGICAL_H[0] = 912
        self.assertEqual(dock.dock_px(1824), 160)
        dock.LOGICAL_H[0] = 1080
        self.assertEqual(dock.dock_px(1080), 80)
        dock.LOGICAL_H[0] = 0
        self.assertEqual(dock.dock_px(1824), 80)

    def test_split_rects_leave_zero_overlap_with_dock(self):
        dock.LOGICAL_H[0] = 912
        with mock.patch.object(dock, 'xdo', return_value=['2736', '1824']):
            left, right = dock.split_rects()
        self.assertEqual(left[0], 0)
        self.assertEqual(left[1], 0)
        self.assertEqual(left[3], 1824 - 160)
        self.assertEqual(right[0], left[2])
        self.assertEqual(left[2] + right[2], 2736)
        self.assertEqual(right[3], 1824 - 160)

    def test_clamp_dialog_keeps_oversized_dialog_above_dock(self):
        dock.LOGICAL_H[0] = 912
        calls = []

        def fake_xdo(*args):
            calls.append(args)
            if args == ('getdisplaygeometry',):
                return ['2736', '1824']
            return []

        with mock.patch.object(dock, 'xdo', side_effect=fake_xdo), \
             mock.patch.object(dock, 'geom', return_value=(0, 100, 2736, 1824)), \
             mock.patch.object(dock, '_emit_rate_limited') as emit_mock:
            dock.clamp_dialog('12345')

        size_call = next(c for c in calls if c[0] == 'windowsize')
        move_call = next(c for c in calls if c[0] == 'windowmove')
        new_w, new_h = int(size_call[2]), int(size_call[3])
        new_x, new_y = int(move_call[2]), int(move_call[3])
        self.assertLessEqual(new_y + new_h, 1824 - 160)
        self.assertGreaterEqual(new_x, 16)
        self.assertGreaterEqual(new_y, 16)
        self.assertLessEqual(new_w, 2736 - 32)
        emit_mock.assert_called_once()


class TestWifiParserFlows(unittest.TestCase):
    """GF-06, BF-01: nmcli Wi-Fi scan parsing, escaping, deduplication, and sorting."""

    def test_parse_nmcli_wifi_dedup_sort_and_escape(self):
        sample = '\n'.join([
            ':42:WPA2:Cafe\\:Guest',
            '*:88:WPA2:HomeNet',
            ':65:WPA2:HomeNet',
            ':91:--:OpenLibrary',
            ':55:WPA2:',  # hidden SSID ignored
            'badline',
        ])
        nets = telemetry.parse_nmcli_wifi(sample)
        self.assertEqual([n['ssid'] for n in nets], ['HomeNet', 'OpenLibrary', 'Cafe:Guest'])
        self.assertTrue(nets[0]['connected'])
        self.assertTrue(nets[0]['secured'])
        self.assertFalse(nets[1]['secured'])
        self.assertEqual(nets[2]['signal'], 42)

    def test_parse_nmcli_empty_returns_empty(self):
        self.assertEqual(telemetry.parse_nmcli_wifi(''), [])


class TestTelemetryAndFrustrationFlows(unittest.TestCase):
    """GF-09, BF-03, BF-07, BF-08, BF-09: spooling, rage-taps, trail encoding, rotation, OTLP export."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env_patch = mock.patch.dict(os.environ, {'ART_KIT_SPOOL_DIR': self.tmp.name})
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_rage_detector_triggers_at_threshold_within_window(self):
        rd = telemetry.RageDetector(threshold=3, window_s=2.0)
        self.assertEqual(rd.record('app:Krita', now_s=10.0), 0)
        self.assertEqual(rd.record('app:Krita', now_s=10.5), 0)
        self.assertEqual(rd.record('app:Krita', now_s=11.0), 3)
        # After firing, counter resets; slow taps outside window do not trigger.
        self.assertEqual(rd.record('app:Krita', now_s=12.0), 0)
        self.assertEqual(rd.record('app:Krita', now_s=15.0), 0)
        self.assertEqual(rd.record('app:Krita', now_s=18.0), 0)

    def test_event_trail_format_and_bounds(self):
        trail = telemetry.EventTrail(maxlen=20)
        self.assertEqual(trail.header(), 'AppReportV1 none')
        trail.add('A14', now_ms=1000)
        trail.add('A01', now_ms=1450)
        trail.add('E03', now_ms=999999)  # clamped to 60000
        trail.add('E99', now_ms=1000050)  # invalid code ignored
        self.assertEqual(trail.header(), 'AppReportV1 A14.0,A01.450,E03.60000')

    def test_emit_strips_secret_attrs_and_survives_unwritable_path(self):
        rec = telemetry.emit('dock', 'wifi_connect', attrs={'ok': False, 'password': 'secret', 'api_token': 'xyz'},
                             duration_ms=123.45, code='E03')
        self.assertNotIn('password', rec['attrs'])
        self.assertNotIn('api_token', rec['attrs'])
        self.assertEqual(rec['attrs']['ok'], False)
        # BF-09: unwritable path must not raise.
        with mock.patch.dict(os.environ, {'ART_KIT_SPOOL_DIR': '/proc/nonexistent-art-kit-spool'}):
            telemetry.emit('dock', 'should_not_raise')

    def test_shipper_exports_otlp_logs_and_traces_and_handles_rotation(self):
        spool = os.path.join(self.tmp.name, 'telemetry.jsonl')
        cursor = os.path.join(self.tmp.name, 'cursor.json')
        conf = os.path.join(self.tmp.name, 'telemetry.conf')
        with open(conf, 'w', encoding='utf-8') as fh:
            fh.write('OTEL_LOGS_URL=https://otlp.example/v1/logs\n'
                     'OTEL_TRACES_URL=https://otlp.example/v1/traces\n'
                     'OTEL_AUTH_HEADER=Bearer test-token\n')
        telemetry.emit('dock', 'switch', attrs={'to': 'Library'}, duration_ms=42.5, code='A01')
        sent = []

        def fake_sender(url, payload, headers=None):
            sent.append((url, payload, headers))
            return 200

        count = shipper.ship_once(conf_path=conf, spool_file=spool, cursor_file=cursor,
                                  include_health=False, sender=fake_sender)
        self.assertEqual(count, 1)
        self.assertEqual(len(sent), 2)
        self.assertIn('resourceLogs', sent[0][1])
        self.assertIn('resourceSpans', sent[1][1])
        self.assertEqual(sent[0][2]['Authorization'], 'Bearer test-token')
        # Second run with no new lines ships 0.
        self.assertEqual(shipper.ship_once(conf_path=conf, spool_file=spool, cursor_file=cursor,
                                           include_health=False, sender=fake_sender), 0)
        # Rotate spool file (new inode) and emit new event: cursor resets cleanly.
        os.replace(spool, spool + '.1')
        telemetry.emit('dock', 'split_toggle', attrs={'split': True}, code='A12')
        self.assertEqual(shipper.ship_once(conf_path=conf, spool_file=spool, cursor_file=cursor,
                                           include_health=False, sender=fake_sender), 1)

    def test_shipper_noop_when_unconfigured(self):
        missing = os.path.join(self.tmp.name, 'missing.conf')
        self.assertEqual(shipper.ship_once(conf_path=missing, include_health=False), 0)


class TestProblemReporterFlows(unittest.TestCase):
    """GF-07, BF-02, BF-08: offline spooling, AppReportV1 body, delivery, and retry on error."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env_patch = mock.patch.dict(os.environ, {'ART_KIT_SPOOL_DIR': self.tmp.name})
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_write_report_and_deliver_with_retry_then_success(self):
        bundle = {
            'timestamp_utc': '2026-12-25T05:00:00+00:00',
            'kernel': '7.3.10-surface',
            'display': '2736 1824',
            'state': {'active_art_app': 'Krita', 'split_on': True},
            'units': {'art-dock.service': 'active'},
            'iptsd': 'active',
            'wifi': 'wlan0:wifi:connected',
            'memory': 'Mem: 4000 1200',
            'windows': '0x001 0 0 0 2736 1664 krita.krita',
            'recent_events': [],
            'journal_tail': '',
        }
        path, rec = telemetry.write_report('Pen / Touch', 'Pen tap missed the Library button', bundle=bundle)
        self.assertTrue(os.path.isfile(path))
        self.assertTrue(rec['body'].startswith('AppReportV1 '))
        self.assertIn('Pen tap missed the Library button', rec['body'])

        conf = os.path.join(self.tmp.name, 'reporter.conf')
        with open(conf, 'w', encoding='utf-8') as fh:
            fh.write('ISSUE_API_URL=https://issues.example/api/v1/repos/org/repo/issues\n'
                     'ISSUE_AUTH_HEADER=api_key\n'
                     'ISSUE_AUTH_PREFIX=\n'
                     'ISSUE_API_TOKEN=dev-secret\n'
                     'ISSUE_CONFIDENTIAL=true\n')

        reports_dir = os.path.join(self.tmp.name, 'reports')
        # BF-02: server 500 keeps report in spool for retry.
        sent, failed = reporter.process_spool(conf_path=conf, reports_dir=reports_dir,
                                              sender=lambda u, p, h: (500, 'err'))
        self.assertEqual((sent, failed), (0, 1))
        self.assertTrue(os.path.isfile(path))

        # GF-07: next tick returns 201, payload includes confidential + operationId, file moves to sent/.
        seen = []

        def ok_sender(url, payload, headers):
            seen.append((url, payload, headers))
            return 201, '{"issueNumber": 1}'

        sent, failed = reporter.process_spool(conf_path=conf, reports_dir=reports_dir, sender=ok_sender)
        self.assertEqual((sent, failed), (1, 0))
        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.isfile(os.path.join(reports_dir, 'sent', os.path.basename(path))))
        self.assertTrue(seen[0][1]['confidential'])
        self.assertEqual(seen[0][1]['operationId'], rec['id'])
        self.assertEqual(seen[0][2]['api_key'], 'dev-secret')

    def test_reporter_noop_when_unconfigured(self):
        sent, failed = reporter.process_spool(conf_path=os.path.join(self.tmp.name, 'nope.conf'),
                                              reports_dir=os.path.join(self.tmp.name, 'reports'))
        self.assertEqual((sent, failed), (0, 0))


class TestBackupRsyncFlows(unittest.TestCase):
    """GF-10, BF-08: SSH/rsync backup state transitions and safe no-op when unconfigured."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_backup_noop_when_unconfigured(self):
        rc = backup_rsync.run_backup(conf_path=os.path.join(self.tmp.name, 'missing.conf'),
                                     state_path=os.path.join(self.tmp.name, 'backup-state'))
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, 'backup-state')))

    def test_backup_updates_state_ok_and_fail(self):
        src = os.path.join(self.tmp.name, 'kidhome')
        os.makedirs(src)
        conf = os.path.join(self.tmp.name, 'backup.conf')
        state = os.path.join(self.tmp.name, 'backup-state')
        with open(conf, 'w', encoding='utf-8') as fh:
            fh.write('BACKUP_DEST=backup@host.example:/backups/kiosk\n'
                     'BACKUP_SRC=%s\n'
                     'BACKUP_SSH_KEY=/etc/art-kit/backup_id_ed25519\n' % src)
        calls = []

        def ok_runner(argv, timeout=300):
            calls.append(argv)
            return types.SimpleNamespace(returncode=0, stdout='', stderr='')

        rc = backup_rsync.run_backup(conf_path=conf, state_path=state, runner=ok_runner)
        self.assertEqual(rc, 0)
        self.assertTrue(open(state).read().startswith('ok '))
        self.assertIn('--exclude=Library', calls[0])
        self.assertIn('/etc/art-kit/backup_id_ed25519', ' '.join(calls[0]))

        def fail_runner(argv, timeout=300):
            return types.SimpleNamespace(returncode=255, stdout='', stderr='Connection refused')

        rc = backup_rsync.run_backup(conf_path=conf, state_path=state, runner=fail_runner)
        self.assertEqual(rc, 1)
        txt = open(state).read()
        self.assertTrue(txt.startswith('fail '))
        self.assertIn('Connection refused', txt)


if __name__ == '__main__':
    unittest.main()
