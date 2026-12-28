"""Automated tests for Art Kit kiosk good flows, bad flows, telemetry, Wi-Fi parser, and problem reporter."""
import importlib.machinery, importlib.util, json, os, sys, tempfile, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'kiosk', 'dock'))
sys.path.insert(0, os.path.join(ROOT, 'kiosk'))

import telemetry


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


shipper = _load_module('art_kit_telemetry', os.path.join(ROOT, 'kiosk', 'art-kit-telemetry.py'))
reporter = _load_module('art_kit_reporter', os.path.join(ROOT, 'kiosk', 'art-kit-reporter.py'))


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
        self.assertEqual(dock.dock_px(1824), 192)
        dock.LOGICAL_H[0] = 1080
        self.assertEqual(dock.dock_px(1080), 96)
        dock.LOGICAL_H[0] = 0
        self.assertEqual(dock.dock_px(1824), 96)

    def test_split_rects_leave_zero_overlap_with_dock(self):
        dock.LOGICAL_H[0] = 912
        with mock.patch.object(dock, 'xdo', return_value=['2736', '1824']):
            left, right = dock.split_rects()
        self.assertEqual(left[0], 0)
        self.assertEqual(left[1], 0)
        self.assertEqual(left[3], 1824 - 192)
        self.assertEqual(right[0], left[2])
        self.assertEqual(left[2] + right[2], 2736)
        self.assertEqual(right[3], 1824 - 192)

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
        self.assertLessEqual(new_y + new_h, 1824 - 192)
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

    def test_packet_inbox_format_refusal_and_retry(self):
        reports_dir = os.path.join(self.tmp.name, 'packet-reports')
        os.makedirs(reports_dir)
        rid = '00000000-0000-4000-8000-000000000001'
        path = os.path.join(reports_dir, '1-00000000.json')
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump({'id': rid, 'title': '[Other] Split\nView', 'trace': 'A12.0,A03.45',
                       'body': 'AppReportV1 A12.0,A03.45\n\n## Problem Report\n' + '\U0001f3a8' * 4000}, fh)
        conf = os.path.join(self.tmp.name, 'packet.conf')
        with open(conf, 'w', encoding='utf-8') as fh:
            fh.write('ISSUE_API_URL=https://issues.example/-/do/submitReport\n'
                     'ISSUE_FORMAT=packet\nISSUE_PROJECT=org/repo\nISSUE_API_TOKEN=unused\n')
        seen = []

        def reply(text):
            def send(url, payload, headers):
                seen.append((payload, headers))
                return 200, text
            return send

        other = '{"accepted":true,"operationId":"00000000-0000-4000-8000-000000000002"}'
        for bad in ('{"accepted":false}', '{"accepted":false,"busy":true}', other, '<html>', '[]'):
            self.assertEqual(reporter.process_spool(conf, reports_dir, reply(bad)), (0, 1))
            self.assertTrue(os.path.isfile(path))
        good = json.dumps({'accepted': True, 'operationId': rid})
        self.assertEqual(reporter.process_spool(conf, reports_dir, reply(good)), (1, 0))
        self.assertFalse(os.path.exists(path))

        self.assertTrue(all(s == seen[0] for s in seen))  # a retry is identical, so it is no duplicate
        payload, headers = seen[0]
        self.assertEqual(headers['X-App-Report'], '1')
        self.assertNotIn('Authorization', headers)
        self.assertEqual(list(payload), ['packet'])
        self.assertLessEqual(len(payload['packet']), 32768)
        packet = json.loads(payload['packet'])
        self.assertEqual(set(packet), {'format', 'project', 'title', 'body', 'operationId', 'confidential', 'trace'})
        self.assertEqual((packet['project'], packet['operationId'], packet['confidential']), ('org/repo', rid, True))
        self.assertEqual(packet['title'], '[Other] Split View')
        self.assertTrue(packet['body'].startswith('## Problem Report'))
        self.assertLessEqual(len(packet['body'].encode('utf-16-le')) // 2, 4000)

    def test_fit_ignores_2px_xwayland_jitter(self):
        dock.LOGICAL_H[0] = 912
        calls = []

        def fake_xdo(*args):
            calls.append(args)
            if args == ('getdisplaygeometry',):
                return ['2736', '1824']
            return []

        fake_xprop = types.SimpleNamespace(stdout='_MOTIF_WM_HINTS(MOTIF_WM_HINTS) = 2, 0, 0, 0, 0')
        with mock.patch.object(dock, 'xdo', side_effect=fake_xdo), \
             mock.patch.object(dock, 'geom', return_value=(-1, 0, 2736, 1632)), \
             mock.patch.object(dock.subprocess, 'run', return_value=fake_xprop):
            dock.fit('12345')
        self.assertFalse(any(c[0] in ('windowmove', 'windowsize') for c in calls))

    def test_window_config_separates_dock_and_dialog_classes(self):
        with open(os.path.join(ROOT, 'kiosk', 'dock', 'window-config.ini'), encoding='utf-8') as fh:
            ini = fh.read()
        self.assertIn('match-class=org.artkit.Dock', ini)
        self.assertIn('match-class=org.artkit.Dialog', ini)

    def test_memory_guard_allows_first_app_and_blocks_under_pressure(self):
        low = {'total': 3800, 'avail': 500, 'swap_total': 4000, 'swap_used': 500}
        # First app always allowed even when RAM is tight.
        self.assertTrue(dock.can_launch_app(850, 0, ms=low)[0])
        # Second heavy app blocked when avail < need_mb.
        ok, reason = dock.can_launch_app(850, 1, ms=low)
        self.assertFalse(ok)
        self.assertIn('500 MB', reason)
        # Swap pressure > 65% blocks launching additional apps.
        high_swap = {'total': 3800, 'avail': 1500, 'swap_total': 4000, 'swap_used': 3000}
        self.assertFalse(dock.can_launch_app(450, 1, ms=high_swap)[0])
        # Healthy headroom allows launch.
        healthy = {'total': 3800, 'avail': 1600, 'swap_total': 4000, 'swap_used': 400}
        self.assertTrue(dock.can_launch_app(850, 1, ms=healthy)[0])

    def test_file_manager_scoping_and_trash(self):
        root = dock.ensure_art_folders(self.tmp.name)
        sample = os.path.join(root, 'Drawing', 'cat.kra')
        with open(sample, 'wb') as fh:
            fh.write(b'test')
        entries = dock.list_art_entries('Drawing', base=root)
        self.assertEqual([e['name'] for e in entries], ['cat.kra'])
        self.assertEqual(entries[0]['app'], 'Krita')
        self.assertEqual(dock.file_app_for('room.sh3d'), '3D Home')
        self.assertEqual(dock.file_app_for('donut.blend'), 'Blender')
        # Traversal outside ~/Art is rejected.
        with self.assertRaises(ValueError):
            dock.safe_art_path('../../etc/passwd', base=root)
        # Delete moves to ~/Art/.Trash rather than permanent unlink.
        trashed = dock.trash_art_file('Drawing/cat.kra', base=root)
        self.assertFalse(os.path.exists(sample))
        self.assertTrue(os.path.isfile(trashed))
        self.assertIn('.Trash', trashed)

    def test_reporter_noop_when_unconfigured(self):
        sent, failed = reporter.process_spool(conf_path=os.path.join(self.tmp.name, 'nope.conf'),
                                              reports_dir=os.path.join(self.tmp.name, 'reports'))
        self.assertEqual((sent, failed), (0, 0))

    def test_inspiration_catalog_includes_sketches_storybook_and_3d_builds(self):
        insp = os.path.join(ROOT, 'library', 'inspiration.txt')
        with open(insp, encoding='utf-8') as fh:
            rows = [l.rstrip('\n').split('|') for l in fh if l.strip() and not l.startswith('#')]
        self.assertGreaterEqual(len(rows), 300)
        folders = {}
        seen = set()
        for r in rows:
            self.assertEqual(len(r), 4)
            self.assertTrue(r[2].startswith('https://'))
            self.assertNotIn('openmoji', r[2].lower())
            key = (r[0], r[1])
            self.assertNotIn(key, seen)
            seen.add(key)
            folders[r[0]] = folders.get(r[0], 0) + 1
        self.assertGreaterEqual(folders.get('00-3D-Build-Ideas', 0), 20)
        self.assertGreaterEqual(folders.get('00-Sketches-and-Ink', 0), 40)
        self.assertGreaterEqual(folders.get('00-Storybook-and-Cartoon', 0), 60)
        self.assertGreaterEqual(folders.get('00-Cartoon-Adventures', 0), 50)
        self.assertGreaterEqual(folders.get('00-Ghibli-Movies', 0), 60)

    def test_library_transparent_png_thumb_and_lucky(self):
        from PIL import Image
        sys.path.insert(0, os.path.join(ROOT, 'app'))
        import library as libmod
        insp = os.path.join(self.tmp.name, 'Library', 'Inspiration', '00-Simple-Cartoons')
        os.makedirs(insp, exist_ok=True)
        pic = os.path.join(insp, 'OpenMoji_Cat_1F431.png')
        im = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        im.putpixel((32, 32), (255, 0, 0, 255))
        im.save(pic, 'PNG')
        lib = libmod.Library(self.tmp.name)
        pick = lib.lucky()
        self.assertEqual(pick['coll'], '00-Simple-Cartoons')
        self.assertEqual(pick['file'], 'OpenMoji_Cat_1F431.png')
        thumb = lib.thumb(pick['rel'])
        with Image.open(thumb) as tim:
            # Transparent corner composites onto #efe8d8 cream mat, not black.
            r, g, b = tim.getpixel((0, 0))
            self.assertGreater(r, 220)
            self.assertGreater(g, 215)
            self.assertGreater(b, 200)

    def test_backup_watcher_detects_create_edit_and_nested_subdir(self):
        watch_mod = _load_module('backup_watch', os.path.join(ROOT, 'kiosk', 'backup-watch.py'))
        art = os.path.join(self.tmp.name, 'Art')
        os.makedirs(art, exist_ok=True)
        w = watch_mod.InotifyWatcher(recursive_roots=[art])
        try:
            # 1. File creation triggers change.
            p = os.path.join(art, 'sketch.kra')
            with open(p, 'wb') as fh:
                fh.write(b'v1')
            self.assertTrue(w.read_events())
            # 2. In-place edit of existing file triggers change.
            with open(p, 'r+b') as fh:
                fh.write(b'v2')
            self.assertTrue(w.read_events())
            # 3. Newly created nested subfolder is watched dynamically.
            nested = os.path.join(art, 'Drawing', 'Dragons')
            os.makedirs(nested, exist_ok=True)
            self.assertTrue(w.read_events())
            np = os.path.join(nested, 'fire.kra')
            with open(np, 'wb') as fh:
                fh.write(b'dragon')
            self.assertTrue(w.read_events())
            # 4. In-place edit inside nested subfolder triggers change.
            with open(np, 'r+b') as fh:
                fh.write(b'DRAGON')
            self.assertTrue(w.read_events())
            # 5. Temp files are ignored.
            tmpf = os.path.join(nested, 'fire.kra.tmp')
            with open(tmpf, 'wb') as fh:
                fh.write(b'partial')
            self.assertFalse(w.read_events())
        finally:
            w.close()

    def test_install_blocks_browser_escape_and_caps_memory(self):
        with open(os.path.join(ROOT, 'kiosk', 'install.sh'), encoding='utf-8') as fh:
            sh = fh.read()
        self.assertIn('artkit-noop.desktop', sh)
        self.assertIn('Storage=none', sh)
        self.assertIn('MemoryMax=2400M', sh)
        self.assertIn('TasksMax=256', sh)
        self.assertIn('memoryHardLimitPercent=35', sh)
        self.assertIn('AutoSaveInterval=60', sh)
        self.assertIn('CreateBackupFile=true', sh)

    def test_snapshot_history_and_timestamped_new_and_restore(self):
        snap_mod = _load_module('art_snapshot', os.path.join(ROOT, 'kiosk', 'art-kit-snapshot.py'))
        krita_open = _load_module('krita_open', os.path.join(ROOT, 'kiosk', 'dock', 'krita-open'))

        # 1. Auto-timestamped new drawing creation (zero naming dialog) + autosave crash recovery.
        tpl = os.path.join(self.tmp.name, 'blank.kra')
        with open(tpl, 'wb') as fh:
            fh.write(b'BLANK_KRA')
        art = dock.ensure_art_folders(os.path.join(self.tmp.name, 'kid_art'))
        created = krita_open.pick_or_create_drawing(art_dir=art, templates=(tpl,))
        self.assertTrue(os.path.isfile(created))
        self.assertTrue(created.endswith('.kra'))
        self.assertIn('/Drawing/', created)

        # If an unrecovered autosave exists, krita-open resumes its parent drawing instead of making a blank one.
        autosave = created + '-autosave.kra'
        with open(autosave, 'wb') as fh:
            fh.write(b'UNRECOVERED_WORK')
        resumed = krita_open.pick_or_create_drawing(art_dir=art, templates=(tpl,))
        self.assertEqual(resumed, created)
        os.remove(autosave)

        # 2. Version snapshot preserves previous state when a file is edited or deleted.
        prev_art = os.path.join(self.tmp.name, 'prev_art')
        os.makedirs(os.path.join(prev_art, 'Drawing'), exist_ok=True)
        rel = os.path.relpath(created, art)
        prev_copy = os.path.join(prev_art, rel)
        with open(prev_copy, 'wb') as fh:
            fh.write(b'STATE_V1')
        os.utime(prev_copy, (1700000000, 1700000000))
        with open(created, 'wb') as fh:
            fh.write(b'STATE_V2_LONGER')

        made = snap_mod.snapshot_changed(art, prev_art)
        self.assertEqual(made, 1)
        history = dock.list_file_history(rel, base=art)
        self.assertEqual(len(history), 1)

        # 3. Non-destructive restore opens a timestamped copy with exact V1 bytes while keeping V2 intact.
        restored = dock.restore_history_version(history[0]['path'], rel, base=art)
        self.assertTrue(os.path.isfile(restored))
        self.assertEqual(open(restored, 'rb').read(), b'STATE_V1')
        self.assertEqual(open(created, 'rb').read(), b'STATE_V2_LONGER')

        # 4. Dock create_timestamped_art creates a fresh timestamped file with zero naming prompt.
        new_path, app_name = dock.create_timestamped_art('Drawing', base=art, templates=(tpl,))
        self.assertEqual(app_name, 'Krita')
        self.assertTrue(os.path.isfile(new_path))
        self.assertNotEqual(new_path, created)

    def test_new_nature_and_anime_courses_and_lesson_start_api(self):
        import glob
        sys.path.insert(0, os.path.join(ROOT, 'app'))
        import library as libmod
        books_map = json.load(open(os.path.join(ROOT, 'app', 'books-map.json'), encoding='utf-8'))
        lessons_root = os.path.join(ROOT, 'lessons')
        nature = glob.glob(os.path.join(lessons_root, 'Nature and Landscapes', '[0-9][0-9][0-9] *', 'README.md'))
        anime = glob.glob(os.path.join(lessons_root, 'Anime and Storybook', '[0-9][0-9][0-9] *', 'README.md'))
        self.assertEqual(len(nature), 35)
        self.assertEqual(len(anime), 35)
        all_md = glob.glob(os.path.join(lessons_root, '*', '[0-9][0-9][0-9] *', 'README.md'))
        self.assertEqual(len(all_md), 375)
        for md in all_md:
            with open(md, encoding='utf-8') as fh:
                txt = fh.read()
            self.assertIn('You should see:', txt, f'missing checkpoint in {md}')
            for line in txt.splitlines():
                if line.startswith('**Read:**'):
                    for src, nums in libmod.parse_read(line):
                        if nums:
                            self.assertIn(src, books_map, f'unmapped book {src!r} in {md}')
        # Verify Library.start_lesson creates topic folder and launches Krita cleanly.
        launched = []
        lib = libmod.Library(self.tmp.name, launch=lambda argv: launched.append(argv))
        r = lib.start_lesson('Nature and Landscapes/001-test.kra')
        self.assertTrue(r['ok'])
        self.assertTrue(os.path.isdir(os.path.join(self.tmp.name, 'Art', 'Nature and Landscapes')))
        self.assertEqual(launched[0][0], 'krita')

    def test_split_view_uses_currently_open_app_not_stale_blender(self):
        # Even if current_art was previously Blender (now closed), Split View must pick the open app.
        dock.current_art[0] = dock.APPS[2]  # stale Blender
        dock.split_on[0] = False

        # 1. Focused Sweet Home 3D wins even with stale Blender in current_art.
        with mock.patch.object(dock, 'front_class', return_value='com-eteks-sweethome3d-sweethome3d'), \
             mock.patch.object(dock, 'app_is_open', side_effect=lambda a: a is dock.APPS[1]):
            self.assertIs(dock.resolve_split_art_app(), dock.APPS[1])

        # 2. Focused Library while Krita is open in background -> picks Krita, never Blender.
        with mock.patch.object(dock, 'front_class', return_value='library-app.py'), \
             mock.patch.object(dock, 'app_is_open', side_effect=lambda a: a in (dock.APPS[0], dock.LIB_APP)):
            self.assertIs(dock.resolve_split_art_app(), dock.APPS[0])

        # 3. Focused Library while Sweet Home 3D is open -> picks 3D Home, never Blender.
        with mock.patch.object(dock, 'front_class', return_value='library-app.py'), \
             mock.patch.object(dock, 'app_is_open', side_effect=lambda a: a in (dock.APPS[1], dock.LIB_APP)):
            self.assertIs(dock.resolve_split_art_app(), dock.APPS[1])

        # 4. If Blender actually IS focused/open -> Split View works for Blender too.
        with mock.patch.object(dock, 'front_class', return_value='blender'), \
             mock.patch.object(dock, 'app_is_open', side_effect=lambda a: a is dock.APPS[2]):
            self.assertIs(dock.resolve_split_art_app(), dock.APPS[2])

        # 5. Blocked memory launch of Blender does NOT corrupt current_art (stays Krita).
        dock.current_art[0] = dock.APPS[0]
        with mock.patch.object(dock, 'app_is_open', side_effect=lambda a: a is dock.APPS[0]), \
             mock.patch.object(dock, 'mem_status', return_value={'total': 3800, 'avail': 400, 'swap_total': 4000, 'swap_used': 500}), \
             mock.patch.object(dock, 'launch_dialog') as mock_dlg:
            dock.show(object(), dock.APPS[2])  # tap Blender while low RAM
        mock_dlg.assert_called_once_with('--memory', 'Blender')
        self.assertIs(dock.current_art[0], dock.APPS[0])

    def test_fit_removes_titlebar_when_decorations_are_on(self):
        dock.LOGICAL_H[0] = 912
        out = types.SimpleNamespace(stdout='_MOTIF_WM_HINTS(_MOTIF_WM_HINTS) = 0x2, 0x0, 0x1, 0x0, 0x0')
        with mock.patch.object(dock, 'xdo', side_effect=lambda *a: ['2736', '1824'] if a == ('getdisplaygeometry',) else []), \
             mock.patch.object(dock.subprocess, 'run', return_value=out) as run, \
             mock.patch.object(dock, 'geom', return_value=(0, 38, 2736, 1632)):
            dock.fit('77')
        self.assertTrue(any('-set' in c.args[0] for c in run.call_args_list))
        # The app puts the titlebar back: keep it and do not move the window in a loop.
        out.stdout += '\n_NET_FRAME_EXTENTS(CARDINAL) = 0, 0, 38, 0'
        with mock.patch.object(dock, 'xdo', side_effect=lambda *a: ['2736', '1824'] if a == ('getdisplaygeometry',) else []) as xdo, \
             mock.patch.object(dock.subprocess, 'run', return_value=out), \
             mock.patch.object(dock, 'geom', return_value=(0, 38, 2736, 1632 - 38)):
            dock.fit('77')
        self.assertEqual([c.args[0] for c in xdo.call_args_list], ['getdisplaygeometry'])

    def test_scratch_is_an_art_app(self):
        self.assertEqual(dock.APPS[4][0], 'Scratch')
        self.assertEqual(dock.LIB_APP[0], 'Library')
        self.assertIn(dock.APPS[4][1], dock.HEAVY)
        self.assertEqual(dock.file_app_for('Game.sb3'), 'Scratch')
        self.assertRegex('turbowarp-desktop', dock.APPS[4][2])


if __name__ == '__main__':
    unittest.main()
