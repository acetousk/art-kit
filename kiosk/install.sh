#!/bin/sh
# Art kiosk (GNOME Kiosk) on Fedora (Everything netinstall, "Minimal Install").
# Admin access for the setup adult: Tailscale + T3 Code. Settings: kit.conf. Run as root after the first boot. Reboot when done.
set -e

[ "$(id -u)" -eq 0 ] || { echo "ERROR: run with sudo: sudo sh kiosk/install.sh" >&2; exit 1; }
. "$(dirname "$0")/../kit.conf"   # KID, ADMIN, HOST, SURFACE
for v in KID ADMIN HOST SURFACE; do
  eval "val=\${$v:-}"
  [ -n "$val" ] || { echo "ERROR: $v is empty in kit.conf." >&2; exit 1; }
done
case "$SURFACE" in yes|no) ;; *) echo "ERROR: SURFACE in kit.conf must be yes or no (got '$SURFACE')." >&2; exit 1 ;; esac
for u in "$KID" "$ADMIN"; do
  case "$u" in root) echo "ERROR: KID and ADMIN in kit.conf cannot be root." >&2; exit 1 ;; esac
  printf '%s' "$u" | grep -Eq '^[a-z_][a-z0-9_-]*$' || { echo "ERROR: invalid username '$u' in kit.conf (use lowercase letters, digits, - or _)." >&2; exit 1; }
done
[ "$KID" != "$ADMIN" ] || { echo "ERROR: KID and ADMIN in kit.conf must be different." >&2; exit 1; }
if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "$ADMIN" ]; then
  echo "ERROR: kit.conf has ADMIN=$ADMIN, but you ran sudo as $SUDO_USER. Set ADMIN=$SUDO_USER (and a different KID) in kit.conf." >&2
  exit 1
fi
if [ "$SURFACE" = no ] && grep -qi surface /sys/devices/virtual/dmi/id/product_name 2>/dev/null; then
  echo "ERROR: this looks like a Microsoft Surface, but SURFACE=no in kit.conf. Set SURFACE=yes." >&2
  exit 1
fi
curl -fsSI --max-time 10 https://fedoraproject.org >/dev/null 2>&1 || {
  echo 'ERROR: no internet. Connect Wi-Fi first: sudo nmcli device wifi connect "<SSID>" password "<password>"' >&2
  exit 1
}
FINISH_ONLY=no
case "${1:-}" in
  --finish) FINISH_ONLY=yes ;;
  "") ;;
  *) echo "Usage: sudo sh kiosk/install.sh [--finish]" >&2; exit 1 ;;
esac
step() { printf '\n==> [%s/16] %s\n' "$1" "$2"; }

if [ "$FINISH_ONLY" = no ]; then

# 1. linux-surface kernel (Surface devices only): pen (iptsd), touch, Wi-Fi fixes.
if [ "$SURFACE" = yes ]; then
step 1 "Surface kernel and Secure Boot key (MOK)"
dnf config-manager addrepo --overwrite --from-repofile=https://pkg.surfacelinux.com/fedora/linux-surface.repo
dnf install -y --allowerasing kernel-surface iptsd libwacom-surface kernel-surface-default-watchdog
dnf install -y surface-secureboot
systemctl enable linux-surface-default-watchdog.path
fi

# 2. GNOME Kiosk (Wayland, one app) + Krita. No desktop. Wi-Fi for updates and admin.
step 2 "GNOME Kiosk, Krita, and swap"
dnf install -y --setopt=install_weak_deps=False gnome-kiosk gdm gnome-session \
  xorg-x11-server-Xwayland iio-sensor-proxy krita NetworkManager-wifi linux-firmware nftables
# Build the MIME cache: without it GTK cannot load icons, and Krita's file dialog aborts (Ctrl+S crash).
update-mime-database /usr/share/mime
# Swap for 2 GB RAM: zram first (Fedora default), then a 2 GB swap file on disk as a fallback.
dnf install -y zram-generator-defaults
# A line from an earlier run whose file does not start: remove it, make the file again.
SW='^[[:space:]]*/var/swapfile[[:space:]]'   # an active fstab line (first field), not a comment
if grep -q "$SW" /etc/fstab && ! swapon --show=NAME | grep -q /var/swapfile && ! swapon /var/swapfile; then
  sed -i "\|$SW|d" /etc/fstab
fi
if ! grep -q "$SW" /etc/fstab; then
  swapoff /var/swapfile 2>/dev/null || true
  rm -f /var/swapfile   # a part-made file from an earlier run
  # All in an "if": under set -e a failed step must not stop the install.
  if { if [ "$(findmnt -no FSTYPE -T /var)" = btrfs ]; then btrfs filesystem mkswapfile --size 2g /var/swapfile
       else fallocate -l 2G /var/swapfile && chmod 600 /var/swapfile && mkswap /var/swapfile; fi; } && swapon /var/swapfile; then
    echo '/var/swapfile none swap defaults,pri=10 0 0' >> /etc/fstab
  else rm -f /var/swapfile; echo "WARNING: the swap file did not start. Only zram swap is on." >&2; fi
fi
hostnamectl set-hostname "$HOST"

# 3. Kid user: no sudo, GDM autologin into the Krita kiosk session.
step 3 "Kid account (autologin; no sudo, password locked)"
id "$KID" >/dev/null 2>&1 || useradd -m "$KID"
gpasswd -d "$KID" wheel >/dev/null 2>&1 || true
case "$(passwd -S "$KID" 2>/dev/null | awk '{print $2}')" in L|LK) ;; *) passwd -l "$KID" ;; esac
runuser -u "$KID" -- mkdir -p /home/$KID/Art/Drawing   # as the kid: root never writes through a path in her home
cat > /etc/gdm/custom.conf <<EOF
[daemon]
AutomaticLoginEnable=True
AutomaticLogin=$KID
EOF
mkdir -p /var/lib/AccountsService/users
printf '[User]\nSession=krita-kiosk\nSystemAccount=false\n' > /var/lib/AccountsService/users/$KID

# 4. Session = GNOME Kiosk + Krita, the dock, and the Library app. Root-owned files; the kid cannot edit them.
step 4 "Kiosk session files"
#    Only one app runs at a time (less memory): the dock closes the open app before it starts the next one.
#    If an app crashes, systemd starts it again. If the kid quits it, the dock opens Krita.
cat > /usr/share/wayland-sessions/krita-kiosk.desktop <<'EOF'
[Desktop Entry]
Name=Krita Kiosk
Exec=gnome-session --session krita-kiosk
TryExec=gnome-session
Type=Application
DesktopNames=GNOME-Kiosk;GNOME;
X-GDM-SessionRegisters=false
EOF
printf '[GNOME Session]\nName=Krita Kiosk\n' > /usr/share/gnome-session/sessions/krita-kiosk.session
mkdir -p /etc/systemd/user/gnome-session@krita-kiosk.target.d
cat > /etc/systemd/user/gnome-session@krita-kiosk.target.d/session.conf <<'EOF'
[Unit]
Requires=org.gnome.Kiosk.target
Wants=art-dock.service
Wants=org.gnome.SettingsDaemon.A11ySettings.target
Wants=org.gnome.SettingsDaemon.MediaKeys.target
Wants=org.gnome.SettingsDaemon.Power.target
EOF
cat > /etc/systemd/user/krita-kiosk.service <<'EOF'
[Unit]
Description=Krita (kiosk)
BindsTo=gnome-session.target
After=gnome-session.target

[Service]
Environment=QT_QPA_PLATFORM=xcb
ExecStart=/opt/art-kit/dock/krita-open
Restart=on-failure
RestartSec=1
EOF
# Library app and dock (steps 12 and 14). All apps run on X11 (Xwayland): the dock raises them with xdotool.
cat > /etc/systemd/user/art-library.service <<'EOF'
[Unit]
Description=Library app (kiosk)
BindsTo=gnome-session.target
After=gnome-session.target

[Service]
Environment=GDK_BACKEND=x11
ExecStart=/usr/bin/python3 /opt/art-kit/app/library-app.py
Restart=on-failure
RestartSec=1
EOF
cat > /etc/systemd/user/art-dock.service <<'EOF'
[Unit]
Description=Dock (kiosk)
BindsTo=gnome-session.target
After=gnome-session.target

[Service]
ExecStart=/usr/bin/python3 /opt/art-kit/dock/kiosk-dock.py
Restart=always
RestartSec=1
EOF

# 5. Kiosk desktop keybinding locks (TTY/USB/autologin lockdown is applied last in step 15).
step 5 "Kiosk shortcut locks"
mkdir -p /etc/dconf/db/local.d/locks
: > /etc/dconf/db/local.d/00-kiosk
: > /etc/dconf/db/local.d/locks/00-kiosk
echo '[org/gnome/mutter/wayland/keybindings]' >> /etc/dconf/db/local.d/00-kiosk
for n in 1 2 3 4 5 6 7 8 9 10 11 12; do
  echo "switch-to-session-$n=['']" >> /etc/dconf/db/local.d/00-kiosk
  echo "/org/gnome/mutter/wayland/keybindings/switch-to-session-$n" >> /etc/dconf/db/local.d/locks/00-kiosk
done
echo '[org/gnome/desktop/wm/keybindings]' >> /etc/dconf/db/local.d/00-kiosk
for key in switch-applications switch-applications-backward close; do
  echo "$key=['']" >> /etc/dconf/db/local.d/00-kiosk
  echo "/org/gnome/desktop/wm/keybindings/$key" >> /etc/dconf/db/local.d/locks/00-kiosk
done
echo "[org/gnome/mutter]" >> /etc/dconf/db/local.d/00-kiosk
echo "overlay-key=''" >> /etc/dconf/db/local.d/00-kiosk
echo "/org/gnome/mutter/overlay-key" >> /etc/dconf/db/local.d/locks/00-kiosk
mkdir -p /etc/dconf/profile
grep -q '^system-db:local' /etc/dconf/profile/user 2>/dev/null || printf 'user-db:user\nsystem-db:local\n' > /etc/dconf/profile/user
dconf update

# 6. Remove Krita's Python support (Scripter = shell escape). _netsharedpath keeps it out after upgrades.
step 6 "Remove Krita Python plugin"
PY_SO=$(rpm -qla 'krita*' | grep -E 'kritapykrita\.so$' | paste -sd:)
[ -n "$PY_SO" ] || { echo "ERROR: kritapykrita.so not found; check Krita's Python plugin by hand." >&2; exit 1; }
echo "%_netsharedpath $PY_SO" > /etc/rpm/macros.kiosk
echo "$PY_SO" | tr : '\n' | xargs rm -f
# Krita defaults for 2 GB RAM (the kid's own kritarc can change them): smaller new image, autosave every 5 min.
printf 'imageWidthDef=1920\nimageHeightDef=1200\nimageResolutionDef=150\nundoStackLimit=30\nAutoSaveInterval=300\n' > /etc/xdg/kritarc

# 7. No network for the kid user. Root, Tailscale, and the admin keep network.
step 7 "Block network for kid account"
cat > /etc/nftables/kiosk.nft <<EOF
table inet kiosk {
  chain output {
    type filter hook output priority 0; policy accept;
    meta skuid "$KID" drop
  }
}
EOF
grep -q kiosk.nft /etc/sysconfig/nftables.conf || echo 'include "/etc/nftables/kiosk.nft"' >> /etc/sysconfig/nftables.conf
systemctl enable nftables

# 8. Admin passwordless sudo (password stays unlocked until step 15 succeeds).
step 8 "Admin passwordless sudo"
id "$ADMIN" >/dev/null 2>&1 || useradd -m -G wheel "$ADMIN"
printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$ADMIN" > /etc/sudoers.d/90-artkit-admin.tmp
chmod 440 /etc/sudoers.d/90-artkit-admin.tmp
! command -v visudo >/dev/null 2>&1 || visudo -cf /etc/sudoers.d/90-artkit-admin.tmp
mv -f /etc/sudoers.d/90-artkit-admin.tmp /etc/sudoers.d/90-artkit-admin
runuser -u "$ADMIN" -- sudo -n true || { echo "ERROR: passwordless sudo failed for $ADMIN." >&2; exit 1; }

# 9. Tailscale (remote access) and automatic updates (night reboot: see kiosk-maintenance-plan.md).
step 9 "Tailscale and automatic updates"
dnf config-manager addrepo --overwrite --from-repofile=https://pkgs.tailscale.com/stable/fedora/tailscale.repo
dnf install -y tailscale dnf5-plugin-automatic qrencode
systemctl enable --now tailscaled
mkdir -p /etc/dnf
printf '[commands]\napply_updates = yes\nreboot = never\n' > /etc/dnf/automatic.conf
systemctl enable dnf5-automatic.timer

# 10. T3 Code and agent CLIs (Claude Code, Antigravity, Codex) for the admin user (never as root).
step 10 "T3 Code and agent CLIs (claude, agy, codex)"
su - "$ADMIN" -c 'curl -fsSL https://t3.codes/install.sh | sh'
su - "$ADMIN" -c '[ -x "$HOME/.local/bin/claude" ] || command -v claude >/dev/null 2>&1 || curl -fsSL https://claude.ai/install.sh | bash' \
  || echo "WARNING: Claude Code install failed (run: curl -fsSL https://claude.ai/install.sh | bash)."
su - "$ADMIN" -c '[ -x "$HOME/.local/bin/agy" ] || command -v agy >/dev/null 2>&1 || curl -fsSL https://antigravity.google/cli/install.sh | bash' \
  || echo "WARNING: Antigravity CLI install failed (run: curl -fsSL https://antigravity.google/cli/install.sh | bash)."
su - "$ADMIN" -c '[ -x "$HOME/.local/bin/codex" ] || command -v codex >/dev/null 2>&1 || {
  mkdir -p "$HOME/.local/bin" &&
  curl -fsSL https://github.com/openai/codex/releases/latest/download/codex-x86_64-unknown-linux-musl.tar.gz \
    | tar -xz -O codex-x86_64-unknown-linux-musl > "$HOME/.local/bin/codex.tmp" &&
  chmod 755 "$HOME/.local/bin/codex.tmp" &&
  mv -f "$HOME/.local/bin/codex.tmp" "$HOME/.local/bin/codex"
}' || echo "WARNING: Codex CLI install failed."

# 11. Library (read-only for the kid) and the Library app. build_library.py lists the sources and makes the search index.
step 11 "Library (~3 GB download and page render)"
dnf install -y python3-gobject gtk4 webkitgtk6.0 python3-markdown python3-pillow python3-pip urw-base35-fonts xdotool xprop wmctrl
python3 -m pip install --root-user-action=ignore 'pypdfium2==5.15.2'   # PDF pages and text (not in Fedora); into /usr/local
# The Library is outside the kid home (root never writes there). ~/Library is a link to it. An old ~/Library folder goes.
mkdir -p /var/lib/art-kit && chmod 755 /var/lib/art-kit
[ -L /home/$KID/Library ] || rm -rf /home/$KID/Library
ln -sfn /var/lib/art-kit/Library /home/$KID/Library
python3 "$(dirname "$0")/../library/build_library.py" || {
  rc=$?; [ "$rc" -eq 130 ] && exit 130
  echo "WARNING: build_library.py failed. Run it again (it resumes)."
}
rm -rf /opt/art-kit/app && mkdir -p /opt/art-kit && cp -r "$(dirname "$0")/../app" /opt/art-kit/app

# 12. Offline 3D apps. Keep network and file access limited for the kid.
step 12 "Sweet Home 3D and Blender"
dnf install -y flatpak
flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install -y --noninteractive flathub com.sweethome3d.Sweethome3d org.blender.Blender
for app in com.sweethome3d.Sweethome3d org.blender.Blender; do
  flatpak override --system "$app" --unshare=network --nofilesystem=host --nofilesystem=home \
    --filesystem=/home/$KID/Art --filesystem=/var/lib/art-kit/Library:ro --filesystem=/home/$KID/Library:ro
done
flatpak override --system org.blender.Blender --nosocket=wayland --socket=x11   # X11: the dock can raise it
# Sweet Home 3D: smaller Java heap, no OpenGL for 2D (OpenGL left black, frozen areas on weak GPUs).
flatpak override --system com.sweethome3d.Sweethome3d --env=_JAVA_OPTIONS="-Xmx700m -XX:+UseSerialGC -Dsun.java2d.opengl=false"
# Blender: save the kid's preferences once (not on a rerun), so no Quick Setup or splash. Emulate 3 Button Mouse for a pen.
BV=$(LC_ALL=C flatpak info org.blender.Blender | awk '$1 == "Version:" { split($2, v, "."); print v[1] "." v[2] }')   # e.g. 4.5
if [ -n "$BV" ] && [ ! -s "/home/$KID/.var/app/org.blender.Blender/config/blender/$BV/config/userpref.blend" ]; then
  KRUN=$(mktemp -d)
  chown "$KID:$KID" "$KRUN" && chmod 700 "$KRUN"
  (cd / && runuser -u "$KID" -- env -u DBUS_SESSION_BUS_ADDRESS -u DISPLAY -u WAYLAND_DISPLAY \
    HOME="/home/$KID" XDG_RUNTIME_DIR="$KRUN" flatpak run org.blender.Blender -b --factory-startup --python-expr \
    "import bpy; p = bpy.context.preferences; p.view.show_splash = False; p.inputs.use_mouse_emulate_3_button = True; bpy.ops.wm.save_userpref()") \
    || echo "WARNING: Blender default prefs skipped (non-fatal)."
  rm -rf "$KRUN"
fi

# 13. Dock at the bottom edge: Krita, Sweet Home 3D, Blender, Library, battery, backup state.
step 13 "Kiosk dock"
#     The window rules need gnome-kiosk 51 or newer (Fedora 45+). MONITOR = the screen name, for example eDP-1.
install -D -m 755 "$(dirname "$0")/dock/kiosk-dock.py" /opt/art-kit/dock/kiosk-dock.py
install -D -m 755 "$(dirname "$0")/dock/krita-open" /opt/art-kit/dock/krita-open
MON=$(grep -l '^connected' /sys/class/drm/card*-*/status 2>/dev/null | head -n 1 | cut -d/ -f5 | cut -d- -f2- || true)
[ -n "$MON" ] || MON=eDP-1
mkdir -p /usr/local/share/gnome-kiosk
sed "s/MONITOR/$MON/" "$(dirname "$0")/dock/window-config.ini" > /usr/local/share/gnome-kiosk/window-config.ini

# 14. Daily page for the family at 21:00. The backup (60-backup.sh) needs the Tresorit installer: manual step i.
step 14 "Daily summary job"
sh "$(dirname "$0")/70-daily.sh"
fi

# 15. Interactive setup: root/GRUB passwords, Tailscale SSH (QR), agent logins (QR/browser), T3 Code.
step 15 "Passwords, Tailscale SSH, agent logins, and T3 Code"
if [ -t 0 ] && [ "${NONINTERACTIVE:-0}" != 1 ]; then
  command -v qrencode >/dev/null 2>&1 || dnf install -y -q qrencode >/dev/null 2>&1 || true
  HAS_GUI=no
  if [ "${SUDO_USER:-}" = "$ADMIN" ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v xdg-open >/dev/null 2>&1; then
    HAS_GUI=yes
  fi
  ask() {
    if [ "$2" = y ]; then printf '%s [Y/n]: ' "$1"; else printf '%s [y/N]: ' "$1"; fi
    read -r ans || ans=""
    case "${ans:-$2}" in [Yy]*) return 0 ;; *) return 1 ;; esac
  }
  as_admin() { su - "$ADMIN" -c "PATH=\"\$HOME/.local/bin:\$PATH\"; $1"; }
  as_admin_qr() {
    python3 -c '
import fcntl, os, pty, re, select, shlex, shutil, subprocess, sys, termios, tty
user, cmd, gui = sys.argv[1], sys.argv[2], sys.argv[3] == "yes"
env_pass = ""
if gui:
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        v = os.environ.get(k)
        if v: env_pass += "export %s=%s; " % (k, shlex.quote(v))
argv = ["su", "-", user, "-c", env_pass + "PATH=\"$HOME/.local/bin:$PATH\"; " + cmd]
if not shutil.which("qrencode"):
    sys.exit(subprocess.call(argv))
ANSI = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
URL = re.compile(r"https://[^\s\"\x27<>)\]]+")
fmt = "ANSI" if os.environ.get("TERM") == "linux" else "ANSIUTF8"
m, s = pty.openpty()
is_tty = sys.stdin.isatty()
if is_tty:
    try: fcntl.ioctl(s, termios.TIOCSWINSZ, fcntl.ioctl(0, termios.TIOCGWINSZ, b"\x00" * 8))
    except OSError: pass
pid = os.fork()
if pid == 0:
    os.setsid(); os.close(m)
    for fd in (0, 1, 2): os.dup2(s, fd)
    if s > 2: os.close(s)
    os.execvp(argv[0], argv)
os.close(s)
old = termios.tcgetattr(0) if is_tty else None
if is_tty: tty.setraw(0)
buf, seen = "", set()
def flush_qr(text):
    for u in URL.findall(ANSI.sub("", text)):
        u = u.rstrip(".,;:")
        if u not in seen:
            seen.add(u)
            qr = subprocess.run(["qrencode", "-t", fmt, "-m", "1", u], capture_output=True).stdout
            if qr: os.write(1, b"\r\n" + qr.replace(b"\n", b"\r\n") + b"\r\n")
try:
    while True:
        r, _, _ = select.select([m, 0] if is_tty else [m], [], [], 0.2)
        if not r:
            if buf: flush_qr(buf); buf = ""
            continue
        if 0 in r:
            d = os.read(0, 1024)
            if d: os.write(m, d)
        if m in r:
            try: d = os.read(m, 4096)
            except OSError: break
            if not d: break
            os.write(1, d)
            buf += d.decode("utf-8", "ignore")
            if "\n" in buf:
                head, buf = buf.rsplit("\n", 1); flush_qr(head)
    if buf: flush_qr(buf)
finally:
    if old is not None: termios.tcsetattr(0, termios.TCSADRAIN, old)
    os.close(m)
_, st = os.waitpid(pid, 0)
sys.exit(os.waitstatus_to_exitcode(st))
' "$ADMIN" "$1" "$HAS_GUI"
  }

  case "$(passwd -S root 2>/dev/null | awk '{print $2}')" in
    P|PS) ask "Root password already set. Change it?" n && passwd root || true ;;
    *) echo "Set root password:"; passwd root ;;
  esac
  if [ -s /boot/grub2/user.cfg ]; then
    ask "GRUB password already set. Change it?" n && grub2-setpassword || true
  else
    echo "Set GRUB password:"
    grub2-setpassword
  fi
  if tailscale ip -4 >/dev/null 2>&1; then
    echo "Tailscale connected ($(tailscale ip -4 | head -n 1))."
  else
    echo "Tailscale SSH — scan the QR code on your phone:"
    tailscale up --ssh --qr
  fi
  echo "Reminder: disable key expiry for '$HOST' in Tailscale, and test: ssh $ADMIN@$HOST true"

  if [ "$HAS_GUI" = yes ]; then
    AGY_LOGIN="agy login"; CODEX_LOGIN="codex login"; T3_UP="t3 up"
  else
    AGY_LOGIN="agy login --no-browser"; CODEX_LOGIN="codex login --device-auth"; T3_UP="t3 up --headless"
  fi
  for spec in \
    "Claude Code|claude|claude auth status|claude auth login" \
    "Antigravity|agy|agy login --status|$AGY_LOGIN" \
    "Codex|codex|codex login status|$CODEX_LOGIN"
  do
    IFS='|' read -r label bin check_cmd login_cmd <<EOF
$spec
EOF
    as_admin "command -v $bin >/dev/null 2>&1" || continue
    if as_admin "$check_cmd >/dev/null 2>&1"; then
      echo "$label: already signed in."
    elif ask "Sign in to $label?" y; then
      as_admin_qr "$login_cmd" || echo "$label login skipped (re-run: sudo sh kiosk/install.sh --finish)."
    fi
  done
  if as_admin "command -v t3 >/dev/null 2>&1" && ask "Start T3 Code ($T3_UP) for $ADMIN?" y; then
    as_admin_qr "$T3_UP" || echo "t3 up skipped (re-run: sudo sh kiosk/install.sh --finish)."
  fi
else
  echo "Non-interactive shell: run 'sudo sh kiosk/install.sh --finish' interactively before rebooting."
fi

# 16. Final lockdown (applied last, after Tailscale and logins, so an interruption never locks you out).
step 16 "Final lockdown (kiosk autologin, disable TTYs/USB, lock $ADMIN password)"
echo 'kernel.sysrq = 0' > /etc/sysctl.d/90-kiosk.conf
mkdir -p /etc/systemd/logind.conf.d
printf '[Login]\nNAutoVTs=0\nReserveVT=0\n' > /etc/systemd/logind.conf.d/kiosk.conf
printf 'install usb-storage /bin/false\ninstall uas /bin/false\n' > /etc/modprobe.d/kiosk-usb.conf
systemctl set-default graphical.target
systemctl enable gdm
runuser -u "$ADMIN" -- sudo -n true || { echo "ERROR: passwordless sudo failed for $ADMIN; keeping password." >&2; exit 1; }
case "$(passwd -S "$ADMIN" 2>/dev/null | awk '{print $2}')" in L|LK) ;; *) passwd -l "$ADMIN" ;; esac

echo ""
echo "Done."
if [ "$SURFACE" = yes ]; then
  echo "Surface reminders after reboot:"
  echo "  1. Blue MokManager screen: Enroll MOK -> Continue -> Yes -> password: surface -> Reboot."
  echo "  2. Surface UEFI (Volume Up + Power): Secure Boot -> Microsoft & 3rd-party CA, set UEFI password, turn off USB boot."
else
  echo "After reboot: enter UEFI, set a UEFI password, and turn off USB boot."
fi
if [ -t 0 ] && [ "${NONINTERACTIVE:-0}" != 1 ] && ask "Reboot into the kiosk now?" n; then
  reboot
fi

# MANUAL STEPS (do a-d BEFORE you reboot, because reboot locks out local login):
# a. Root password: long, only you know it.  ->  passwd root
# b. GRUB password (blocks boot-entry edits; normal boot needs no password):  grub2-setpassword
#    Keep Fedora's hidden menu. Hold Shift or Esc at boot to pick the old kernel for rollback.
# c. Tailscale:  tailscale up --ssh   (open the printed link, sign in, turn off key expiry
#    for this device in the Tailscale admin console, and test ssh $ADMIN@$HOST true).
# d. T3 Code:  sudo -iu $ADMIN t3 up   (open the printed sign-in link). Then add this machine in
#    T3 Code on your computer: Settings -> Environments -> Add environment -> SSH -> $ADMIN@$HOST.
#    Install and sign in to an agent for $ADMIN if you want agents to run here (e.g. claude auth login).
# e. Reboot (Surface only: at the blue MokManager screen, Enroll MOK -> Continue -> Yes, password: surface,
#    then turn Secure Boot back on in UEFI).
# f. UEFI: set a password, turn off boot from USB (a USB system has no kiosk and no firewall).
# g. Wi-Fi: nmcli device wifi connect "<SSID>" password "<password>"
# h. Test: pen pressure in Krita, Ctrl+Alt+F2 (must do nothing), quit Krita (must restart), Scripts menu (must be empty),
#    screen rotation, low-battery action,
#    sudo -u $KID curl -sI https://fedoraproject.org (must fail), tailscale ssh $ADMIN@$HOST (must work).
# i. Backup: set TRESORIT_EMAIL in kit.conf. Download tresorit_installer.run (tresorit.com/download). Then as root:
#    sh kiosk/60-backup.sh /path/to/tresorit_installer.run   (type the Tresorit password when asked).
