#!/bin/sh
# Interactive post-install helper: root/GRUB passwords, Tailscale SSH (QR), agent logins (QR/browser), T3 Code, reboot.
# Run as root after kiosk/install.sh (safe to stop and re-run; skips steps already done).
set -eu

[ "$(id -u)" -eq 0 ] || { echo "ERROR: run with sudo: sudo sh kiosk/finish.sh" >&2; exit 1; }
. "$(dirname "$0")/../kit.conf"   # ADMIN, HOST, SURFACE

command -v qrencode >/dev/null 2>&1 || dnf install -y -q qrencode >/dev/null 2>&1 || true

# Detect whether $ADMIN has a local graphical desktop + browser (zero copy-paste localhost callback).
HAS_GUI=no
if [ "${SUDO_USER:-}" = "$ADMIN" ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v xdg-open >/dev/null 2>&1; then
  HAS_GUI=yes
fi

ask() {
  # ask "Prompt" default(y|n)
  if [ "$2" = y ]; then printf '%s [Y/n]: ' "$1"; else printf '%s [y/N]: ' "$1"; fi
  read -r ans || ans=""
  case "${ans:-$2}" in [Yy]*) return 0 ;; *) return 1 ;; esac
}

as_admin() {
  su - "$ADMIN" -c "PATH=\"\$HOME/.local/bin:\$PATH\"; $1"
}

# Run a login command for $ADMIN in a real PTY and print a scannable QR code under each https:// URL.
as_admin_qr() {
  python3 -c '
import fcntl, os, pty, re, select, shlex, shutil, subprocess, sys, termios, tty

user, cmd, gui = sys.argv[1], sys.argv[2], sys.argv[3] == "yes"
env_pass = ""
if gui:
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        v = os.environ.get(k)
        if v:
            env_pass += "export %s=%s; " % (k, shlex.quote(v))
argv = ["su", "-", user, "-c", env_pass + "PATH=\"$HOME/.local/bin:$PATH\"; " + cmd]
if not shutil.which("qrencode"):
    sys.exit(subprocess.call(argv))

ANSI = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
URL = re.compile(r"https://[^\s\"\x27<>)\]]+")
fmt = "ANSI" if os.environ.get("TERM") == "linux" else "ANSIUTF8"

m, s = pty.openpty()
is_tty = sys.stdin.isatty()
if is_tty:
    try:
        fcntl.ioctl(s, termios.TIOCSWINSZ, fcntl.ioctl(0, termios.TIOCGWINSZ, b"\x00" * 8))
    except OSError:
        pass
pid = os.fork()
if pid == 0:
    os.setsid()
    os.close(m)
    for fd in (0, 1, 2):
        os.dup2(s, fd)
    if s > 2:
        os.close(s)
    os.execvp(argv[0], argv)
os.close(s)

old = termios.tcgetattr(0) if is_tty else None
if is_tty:
    tty.setraw(0)
buf, seen = "", set()

def flush_qr(text):
    for u in URL.findall(ANSI.sub("", text)):
        u = u.rstrip(".,;:")
        if u not in seen:
            seen.add(u)
            qr = subprocess.run(["qrencode", "-t", fmt, "-m", "1", u], capture_output=True).stdout
            if qr:
                os.write(1, b"\r\n" + qr.replace(b"\n", b"\r\n") + b"\r\n")

try:
    while True:
        r, _, _ = select.select([m, 0] if is_tty else [m], [], [], 0.2)
        if not r:
            if buf:
                flush_qr(buf)
                buf = ""
            continue
        if 0 in r:
            d = os.read(0, 1024)
            if d:
                os.write(m, d)
        if m in r:
            try:
                d = os.read(m, 4096)
            except OSError:
                break
            if not d:
                break
            os.write(1, d)
            buf += d.decode("utf-8", "ignore")
            if "\n" in buf:
                head, buf = buf.rsplit("\n", 1)
                flush_qr(head)
    if buf:
        flush_qr(buf)
finally:
    if old is not None:
        termios.tcsetattr(0, termios.TCSADRAIN, old)
    os.close(m)
_, st = os.waitpid(pid, 0)
sys.exit(os.waitstatus_to_exitcode(st))
' "$ADMIN" "$1" "$HAS_GUI"
}

printf '\n==> [1/6] Root password\n'
case "$(passwd -S root 2>/dev/null | awk '{print $2}')" in
  P|PS) ask "Root password is already set. Change it?" n && passwd root || true ;;
  *) passwd root ;;
esac

printf '\n==> [2/6] GRUB password\n'
if [ -s /boot/grub2/user.cfg ]; then
  ask "GRUB password is already set. Change it?" n && grub2-setpassword || true
else
  grub2-setpassword
fi

printf '\n==> [3/6] Tailscale SSH\n'
if tailscale ip -4 >/dev/null 2>&1; then
  echo "Tailscale is already connected ($(tailscale ip -4 | head -n 1))."
else
  echo "Scan the QR code on your phone to sign in:"
  tailscale up --ssh --qr
fi
echo "Reminder: in the Tailscale admin console, disable key expiry for '$HOST',"
echo "and verify from your computer:  ssh $ADMIN@$HOST true"

printf '\n==> [4/6] Agent logins for %s\n' "$ADMIN"
if [ "$HAS_GUI" = yes ]; then
  AGY_LOGIN="agy login"
  CODEX_LOGIN="codex login"
  T3_UP="t3 up"
else
  AGY_LOGIN="agy login --no-browser"
  CODEX_LOGIN="codex login --device-auth"
  T3_UP="t3 up --headless"
fi
for spec in \
  "Claude Code|claude|claude auth status|claude auth login" \
  "Antigravity|agy|agy login --status|$AGY_LOGIN" \
  "Codex|codex|codex login status|$CODEX_LOGIN"
do
  IFS='|' read -r label bin check_cmd login_cmd <<EOF
$spec
EOF
  if ! as_admin "command -v $bin >/dev/null 2>&1"; then
    echo "  - $label ($bin): not installed (run sudo sh kiosk/install.sh first)."
    continue
  fi
  if as_admin "$check_cmd >/dev/null 2>&1"; then
    echo "  - $label: already signed in."
  elif ask "Sign in to $label now?" y; then
    as_admin_qr "$login_cmd" || echo "  - $label login skipped or failed (re-run finish.sh anytime)."
  fi
done

printf '\n==> [5/6] T3 Code (%s)\n' "$T3_UP"
if as_admin "command -v t3 >/dev/null 2>&1"; then
  if ask "Run '$T3_UP' for $ADMIN now?" y; then
    as_admin_qr "$T3_UP" || echo "  - t3 up failed (re-run finish.sh anytime)."
  fi
  echo "On your main computer: T3 Code -> Settings -> Environments -> Add environment -> SSH -> $ADMIN@$HOST"
else
  echo "  - t3 not installed (run sudo sh kiosk/install.sh first)."
fi

printf '\n==> [6/6] Ready to reboot into the kiosk\n'
if [ "$SURFACE" = yes ]; then
  echo "Surface reminders after reboot:"
  echo "  1. Blue MokManager screen: Enroll MOK -> Continue -> Yes -> password: surface -> Reboot."
  echo "  2. Surface UEFI (Volume Up + Power): Secure Boot -> Microsoft & 3rd-party CA, set UEFI password, turn off USB boot."
else
  echo "After reboot: enter UEFI, set a UEFI password, and turn off USB boot."
fi
if ask "Reboot into the kiosk now?" n; then
  reboot
else
  echo "Not rebooting. Run 'sudo reboot' when ready."
fi
