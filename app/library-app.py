#!/usr/bin/env python3
"""Library app: one full-screen WebKit window, offline only.
All content comes from library:// (see library.py). No web server, no ports.
Usage: library-app.py [--root DIR]   (DIR holds Library/ and Art/; default: your home)
"""
import argparse, json, os, sys, time
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('WebKit', '6.0')
gi.require_version('Soup', '3.0')
from gi.repository import Gio, GLib, Gtk, Soup, WebKit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from library import Library

try:
    for _p in ('/opt/art-kit/dock', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'kiosk', 'dock')):
        if os.path.isfile(os.path.join(_p, 'telemetry.py')):
            sys.path.insert(0, _p)
            break
    import telemetry as _telemetry
except ImportError:
    _telemetry = None


def _emit(event, severity='INFO', attrs=None, duration_ms=None, code=None):
    if _telemetry is not None:
        _telemetry.emit('library', event, severity=severity, attrs=attrs, duration_ms=duration_ms, code=code)

# Only library: content. Blocks http, https, file, data scripts, and so on.
CSP = ("default-src library:; style-src library: 'unsafe-inline'; img-src library: data:; "
       "form-action 'none'; frame-src 'none'; object-src 'none'")


def launch(argv):
    """Open in Krita: ask the dock (one app at a time). It closes the Library and opens the file in Krita."""
    if argv[0] == 'krita':
        _emit('open_in_krita', attrs={'ext': os.path.splitext(argv[1])[1].lower()}, code='A11')
        d = os.path.join(GLib.get_user_runtime_dir(), 'art-kit')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'request.tmp'), 'w', encoding='utf-8') as f:
            json.dump({'app': 'Krita', 'file': argv[1]}, f)
        os.replace(os.path.join(d, 'request.tmp'), os.path.join(d, 'request.json'))
        return
    Gio.Subprocess.new(argv, Gio.SubprocessFlags.NONE)


def on_request(req, lib):
    uri = req.get_uri()
    t0 = time.monotonic()
    status, mime, body = lib.handle(uri)
    if uri.startswith('library://api/'):
        route = uri.split('?', 1)[0][len('library://api/'):]
        code = 'A06' if route.startswith('search') else ('E01' if status >= 400 else None)
        _emit('api_request', severity='WARN' if status >= 400 else 'INFO',
              attrs={'route': route[:60], 'status': status},
              duration_ms=(time.monotonic() - t0) * 1000, code=code)
    resp = WebKit.URISchemeResponse.new(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(body)), len(body))
    resp.set_content_type(mime)
    resp.set_status(status, None)
    h = Soup.MessageHeaders.new(Soup.MessageHeadersType.RESPONSE)
    h.append('Content-Security-Policy', CSP)
    h.append('Cache-Control', 'no-store')
    # The UI (library://ui) fetches data from library://api: WebKit needs this header for that.
    h.append('Access-Control-Allow-Origin', '*')
    resp.set_http_headers(h)
    req.finish_with_response(resp)


def on_policy(view, decision, kind):
    if kind == WebKit.PolicyDecisionType.RESPONSE:
        if not decision.is_mime_type_supported():  # would be a download
            decision.ignore()
            return True
        return False
    uri = decision.get_navigation_action().get_request().get_uri()
    if kind == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION or not uri.startswith('library://'):
        decision.ignore()
        return True
    return False


def on_activate(app, lib):
    if app.get_active_window():  # dock tapped again: show the open window
        app.get_active_window().present()
        return
    # 2 GB laptops: small caches, and the web process frees memory early (about 500 MB at most).
    mem = WebKit.MemoryPressureSettings.new()
    mem.set_memory_limit(500)
    WebKit.NetworkSession.set_memory_pressure_settings(mem)  # before the session is made (WebKit API)
    session = WebKit.NetworkSession.new_ephemeral()
    session.connect('download-started', lambda s, d: d.cancel())
    # A dead proxy: if something slips past the checks, it still cannot reach a network.
    session.set_proxy_settings(WebKit.NetworkProxyMode.CUSTOM,
                               WebKit.NetworkProxySettings.new('http://127.0.0.1:9', None))
    ctx = WebKit.WebContext(memory_pressure_settings=mem)
    ctx.set_cache_model(WebKit.CacheModel.DOCUMENT_VIEWER)
    ctx.register_uri_scheme('library', on_request, lib)
    sec = ctx.get_security_manager()
    sec.register_uri_scheme_as_secure('library')
    sec.register_uri_scheme_as_cors_enabled('library')

    settings = WebKit.Settings(enable_developer_extras=False, enable_javascript=True,
                               javascript_can_open_windows_automatically=False,
                               allow_file_access_from_file_urls=False,
                               allow_universal_access_from_file_urls=False,
                               enable_back_forward_navigation_gestures=False,
                               enable_webaudio=False, enable_webgl=False, enable_media=False)
    view = WebKit.WebView(web_context=ctx, network_session=session, settings=settings)
    view.connect('decide-policy', on_policy)
    view.connect('context-menu', lambda *a: True)        # no right-click menu
    view.connect('create', lambda *a: None)               # no new windows
    def on_crash(v, reason):
        _emit('web_process_terminated', severity='ERROR', attrs={'reason': str(reason)}, code='E01')
        v.load_uri('library://ui/index.html')
    view.connect('web-process-terminated', on_crash)
    _emit('start', code='A14')
    view.load_uri('library://ui/index.html')
    try:
        from gi.repository import Gdk
        mon = Gdk.Display.get_default().get_monitors().get_item(0)
        if mon and mon.get_geometry().width >= 2200 and mon.get_scale_factor() == 1:
            view.set_zoom_level(1.5)
    except Exception:
        pass

    win = Gtk.ApplicationWindow(application=app, title='Library', decorated=True)
    win.set_default_size(1200, 780)
    win.maximize()
    win.set_child(view)
    win.present()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default=os.path.expanduser('~'), help='dir that holds Library/ and Art/')
    args = ap.parse_args()
    lib = Library(os.path.abspath(args.root), launch)
    app = Gtk.Application(application_id='org.artkit.Library')
    app.connect('activate', on_activate, lib)
    app.run([sys.argv[0]])


if __name__ == '__main__':
    main()
