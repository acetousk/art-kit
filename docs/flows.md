# Kiosk Flows, Failure Modes, and Telemetry

This document defines the user flows, failure modes, invariants, and telemetry coverage for the Art Kit kiosk.

## Window Management, Saving, and Memory

- **GNOME Kiosk + Dock & `☰ Menu` dropdown:** Bottom dock (`org.artkit.Dock`) with large touch targets (`Krita`, `3D Home`, `Blender`, `Library`, `Scratch`, `Files`, `◫ Split`, compact battery/backup badges, and one `☰ Menu` button holding Wi-Fi, full Backup status, Open Apps + polite Close buttons, Report, and Power). Tool dialogs run under `org.artkit.Dialog` with bottom padding above the 80px dock.
- **Saving & My Art File Manager (`Files`):** All creative work saves inside `~/Art` (`Drawing`, `3D Home`, `Blender`, `Notes`, `Inspire`). Krita defaults to `~/Art/Drawing` with 5-minute autosave; Sweet Home 3D and Blender Flatpaks are sandboxed to `~/Art` (read-write) and `~/Library` (read-only). Tapping `Files` opens a scoped file manager for `~/Art` that reopens `.kra`/images in Krita, `.sh3d` in Sweet Home 3D, `.blend` in Blender, and moves deleted items safely to `~/Art/.Trash`.
- **Live Memory Guard:** Before launching an additional app, the dock checks live `MemAvailable` and swap usage against per-app headroom (`Krita` 450 MB, `3D Home` 650 MB, `Blender` 850 MB, `Library` 300 MB). When memory is tight, it opens a friendly prompt to close an open app politely (allowing save prompts) instead of thrashing swap.

## Invariants

1. **Kid offline boundary:** The `$KID` user has zero outbound network access (`nftables` `meta skuid "$KID" drop`). Wi-Fi joins run through NetworkManager polkit; telemetry and problem reports ship only from root-owned systemd units.
2. **Dock never blocks active UI:** Main app windows fit above physical `dock_px(sh)`. Modal dialogs clamp inside `[16, sh - dock_px(sh) - 16]`. Dock dialogs pad their bottom edge by `96px`.
3. **Stylus and touch parity:** Every dock and dialog button uses `wire_tap` (`Gtk.Button.clicked` + `Gtk.GestureStylus.down` with 350 ms debounce).
4. **Zero-PII telemetry:** Telemetry and reports never record Wi-Fi passwords, API tokens, search queries, or artwork filenames.

## Good Flows

| ID | Flow | Expected Outcome | Verification |
|---|---|---|---|
| GF-01 | Boot into Krita | GDM autologins `$KID` into `krita-kiosk`; Krita fills the area above the dock (`0` px overlap). | `kiosk/tests.sh`, `tests/test_kiosk_flows.py` |
| GF-02 | Switch app from dock | Tap Krita, Sweet Home 3D, Blender, or Library (finger or pen); app starts or raises without closing Library. | `tests/test_kiosk_flows.py` |
| GF-03 | Guide split view | Tap `◫ Guide`; Library fits left 36% and active art app fits right 64%, both above the dock. Tap `Hide Guide` to restore full width. | `tests/test_kiosk_flows.py` |
| GF-04 | Open lesson/file in Krita | Click "Open in Krita" in Library; dock switches to Krita and opens the file via `request.json`. | `tests/test_kiosk_flows.py` |
| GF-05 | Pen drawing with palm rejection | `iptsd` disables touch on palm/stylus (`DisableOnPalm=true`, `DisableOnStylus=true`); Krita sets `disableTouchOnCanvas=true`. | `kiosk/install.sh`, `kiosk/tests.sh` |
| GF-06 | Connect to Wi-Fi | Tap `Wi-Fi` in dock; scan SSIDs asynchronously; tap open or WPA2 network, enter password if needed, connect via `nmcli`, status updates to `Wi-Fi ✓`. `$KID` remains offline via `nftables`. | `tests/test_kiosk_flows.py`, `kiosk/tests.sh` |
| GF-07 | Report a problem (online) | Tap `Report` in dock, pick category, type description, tap `Send report`. Report spools atomically with `AppReportV1` event trail and reproduction snapshot; `art-kit-reporter.path` POSTs it to the configured issue endpoint and moves it to `sent/`. | `tests/test_kiosk_flows.py` |
| GF-08 | Two-tap Power menu | Tap `⏻`, then `Sleep`, `Restart`, or `Shut down`; polkit allows `$KID` `login1` power actions even with inhibitors active. | `kiosk/tests.sh` |
| GF-09 | Telemetry export | `art-kit-telemetry.timer` reads new lines from `/var/spool/art-kit/telemetry.jsonl`, adds a `sys.health` snapshot, and POSTs OTLP/HTTP JSON (`resourceLogs` and `resourceSpans`). | `tests/test_kiosk_flows.py` |

## Bad Flows & Failure Modes

| ID | Failure Mode | Expected Behavior | Verification |
|---|---|---|---|
| BF-01 | Wrong Wi-Fi password or AP out of range | `nmcli` returns non-zero; dialog shows a clear error without freezing the dock and logs `dock.wifi_connect` (`ok=false`, `E03`). Password is never logged. | `tests/test_kiosk_flows.py` |
| BF-02 | Report submitted while offline or endpoint 5xx | Report saves to `/var/spool/art-kit/reports/` and shows "Saved ✓ — will send automatically when online." Shipper leaves file queued and retries every 5 minutes until HTTP `2xx`. | `tests/test_kiosk_flows.py` |
| BF-03 | Rage-tapping a slow or stuck button | 3+ taps on the same control within 2 s emits `dock.rage_tap` (`severity=WARN`, `E04`) as a frustration signal. | `tests/test_kiosk_flows.py` |
| BF-04 | Modal dialog extends behind dock or off-screen | `clamp_dialog` shrinks and moves the dialog above `dock_px(sh)` and emits rate-limited `dock.dialog_clamp`. | `tests/test_kiosk_flows.py` |
| BF-05 | App start times out (120 s) or all apps closed | Start timeout logs `dock.app_start_done` (`timed_out=true`, `E04`). Closing all apps triggers `dock.auto_recover` and reopens Krita. | `tests/test_kiosk_flows.py` |
| BF-06 | Library WebKit process crashes | `web-process-terminated` logs `library.web_process_terminated` (`E01`) and reloads `library://ui/index.html`. | `app/library-app.py` |
| BF-07 | Spool file grows past 2 MiB or rotates | `telemetry.emit` rotates `telemetry.jsonl` to `telemetry.jsonl.1`; shipper detects inode/offset change and resets cursor cleanly without losing new events. | `tests/test_kiosk_flows.py` |
| BF-08 | Unconfigured telemetry or reporter | Missing `/etc/art-kit/telemetry.conf` or `/etc/art-kit/reporter.conf` exits 0 without error and keeps reports safely on disk. | `tests/test_kiosk_flows.py` |
| BF-09 | Spool directory unwritable or disk full | `telemetry.emit` catches `OSError` and never crashes the dock or Library UI. | `tests/test_kiosk_flows.py` |
| BF-10 | Kid attempts internet access after Wi-Fi connect | `nftables` drops all packets from `$KID`; admin and root keep connectivity for updates, telemetry, and reports. | `kiosk/tests.sh` |

## Telemetry Coverage Matrix

| Surface / Flow | Event(s) | Key Attributes | Frustration / Health Signal | Status |
|---|---|---|---|---|
| Dock startup | `dock.start` | `logical_h`, `low_ram` | Startup visibility | `MEASURED` |
| App switching & launch | `dock.switch`, `dock.app_start_begin`, `dock.app_start_done` | `from`, `to`, `running`, `split`, `duration_ms`, `timed_out` | Slow start span, timeout `E04` | `MEASURED` |
| Guide split mode | `dock.split_toggle` | `split`, `art_app` | Feature usage | `MEASURED` |
| Window fit & dialog clamp | `dock.fit`, `dock.dialog_clamp` | `from`, `to` | Layout fighting / clipped dialogs | `MEASURED` |
| Frustration / stuck UI | `dock.rage_tap`, `dock.auto_recover` | `control`, `taps`, `app` | Repeated taps `E04`, recovery `E04` | `MEASURED` |
| Wi-Fi picker | `dock.wifi_open`, `dock.wifi_scan`, `dock.wifi_connect`, `dock.wifi_cancel` | `count`, `ok`, `secured`, `duration_ms` | Connect failure `E03` | `MEASURED` |
| Problem reporting | `dock.report_open`, `dock.report_spooled`, `dock.report_cancel` | `category`, `report_id` | User-reported defects + `AppReportV1` trail | `MEASURED` |
| Power menu | `dock.power_menu_open`, `dock.power_action`, `dock.power_cancel` | `action` | Power usage | `MEASURED` |
| Library app | `library.start`, `library.api_request`, `library.open_in_krita`, `library.web_process_terminated` | `route`, `status`, `duration_ms`, `ext`, `reason` | API errors / WebKit crash `E01` | `MEASURED` |
| System health (2 min) | `system.sys.health` | `mem_used_mb`, `swap_used_mb`, `wifi_connected`, `iptsd_state`, `pending_reports` | RAM/swap pressure, pen daemon drop, spool backlog | `MEASURED` |
| In-canvas Krita brush latency | — | — | Krita runs without Python plugin by design | `BLIND` |

## Configuration (Root-Only)

Both shippers are disabled by default until an administrator creates root-only `0600` config files in `/etc/art-kit/`.

### OTLP/HTTP Telemetry (`/etc/art-kit/telemetry.conf`)

```ini
OTEL_LOGS_URL=https://telemetry.example.com/v1/logs
OTEL_TRACES_URL=https://telemetry.example.com/v1/traces
OTEL_AUTH_HEADER=Bearer your-token-here
OTEL_SERVICE_NAME=art-kit
```

### Problem Report Issue Tracker (`/etc/art-kit/reporter.conf`)

```ini
ISSUE_API_URL=https://git.example.com/api/v1/repos/owner/repo/issues
ISSUE_AUTH_HEADER=Authorization
ISSUE_AUTH_PREFIX=token
ISSUE_API_TOKEN=your-token-here
ISSUE_CONFIDENTIAL=true
```

For an anonymous report inbox that takes one `packet` form field, no token is needed. Reports are always confidential:

```ini
ISSUE_API_URL=https://git.example.com/-/do/submitReport
ISSUE_FORMAT=packet
ISSUE_PROJECT=owner/repo
```

Set permissions so `$KID` cannot read credentials:

```sh
sudo chmod 600 /etc/art-kit/telemetry.conf /etc/art-kit/reporter.conf
```
