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
MODE=full
case "${1:-}" in
  --finish) MODE=finish ;;
  --agents) MODE=agents ;;
  "") ;;
  *) echo "Usage: sudo sh kiosk/install.sh [--finish|--agents]" >&2; exit 1 ;;
esac
step() { printf '\n==> [%s/16] %s\n' "$1" "$2"; }

ask() {
  if [ "$2" = y ]; then printf '%s [Y/n]: ' "$1"; else printf '%s [y/N]: ' "$1"; fi
  read -r ans || ans=""
  case "${ans:-$2}" in [Yy]*) return 0 ;; *) return 1 ;; esac
}
as_admin() { su - "$ADMIN" -c "PATH=\"\$HOME/.local/bin:\$PATH\"; $1"; }

setup_agents() {
  for spec in \
    "Claude Code|claude|claude auth status|claude auth login" \
    "Antigravity|agy|agy login --status|agy login --no-browser" \
    "Codex|codex|codex login status|codex login --device-auth"
  do
    IFS='|' read -r label bin check_cmd login_cmd <<EOF
$spec
EOF
    as_admin "command -v $bin >/dev/null 2>&1" || continue
    if as_admin "$check_cmd >/dev/null 2>&1"; then
      echo "$label: already signed in."
    elif ask "Sign in to $label?" y; then
      as_admin "$login_cmd" || echo "$label skipped (re-run --agents anytime)."
    fi
  done
  if as_admin "command -v t3 >/dev/null 2>&1" && ask "Start T3 Code (t3 up --headless) for $ADMIN?" y; then
    as_admin "t3 up --headless" || echo "t3 up skipped (re-run --agents anytime)."
  fi
}

if [ "$MODE" = agents ]; then
  setup_agents
  echo "Done. In T3 Code on your computer: Settings -> Environments -> Add environment -> SSH -> $ADMIN@$HOST"
  exit 0
fi

if [ "$MODE" = full ]; then

# 1. linux-surface kernel (Surface devices only): pen (iptsd), touch, Wi-Fi fixes.
if [ "$SURFACE" = yes ]; then
step 1 "Surface kernel and Secure Boot key (MOK)"
dnf config-manager addrepo --overwrite --from-repofile=https://pkg.surfacelinux.com/fedora/linux-surface.repo
dnf install -y --allowerasing kernel-surface iptsd libwacom-surface kernel-surface-default-watchdog
dnf install -y surface-secureboot
systemctl enable linux-surface-default-watchdog.path
# Pen and touch need the Surface kernel. Keep updates from adding a newer Fedora kernel that then boots first.
mkdir -p /etc/dnf/libdnf5.conf.d
printf '[main]\nexcludepkgs=kernel,kernel-core,kernel-modules,kernel-modules-*\n' > /etc/dnf/libdnf5.conf.d/90-artkit-surface-kernel.conf
SK=$(ls -1 /boot/vmlinuz-*surface* 2>/dev/null | sort -V | tail -n 1)
[ -z "$SK" ] || grubby --set-default "$SK"
# Enable palm rejection while drawing with the Surface Pen.
if [ -f /etc/iptsd.conf ]; then
  sed -i -E 's/^[#[:space:]]*DisableOnPalm[[:space:]]*=.*/DisableOnPalm = true/; s/^[#[:space:]]*DisableOnStylus[[:space:]]*=.*/DisableOnStylus = true/' /etc/iptsd.conf
fi
systemctl restart 'iptsd@*' 2>/dev/null || true
fi

# 2. GNOME Kiosk (Wayland) + Krita. No desktop. Wi-Fi for updates and admin.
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

# 3. Kid user: no sudo, GDM autologin into the Krita kiosk session (never locks out an existing kid password).
step 3 "Kid account (autologin; no sudo)"
id "$KID" >/dev/null 2>&1 || useradd -m "$KID"
gpasswd -d "$KID" wheel >/dev/null 2>&1 || true
# Allow passwordless GDM re-entry for $KID (if a password is set for $KID, it stays usable too).
if [ -f /etc/pam.d/gdm-password ] && ! grep -q "user = $KID" /etc/pam.d/gdm-password; then
  sed -i "1a auth       sufficient   pam_succeed_if.so user = $KID quiet" /etc/pam.d/gdm-password
fi
runuser -u "$KID" -- mkdir -p "/home/$KID/Art/Drawing" "/home/$KID/Art/Painting" "/home/$KID/Art/Nature and Landscapes" "/home/$KID/Art/Anime and Storybook" "/home/$KID/Art/Revoy" "/home/$KID/Art/Design" "/home/$KID/Art/Lettering" "/home/$KID/Art/Interior Design" "/home/$KID/Art/3D Home" "/home/$KID/Art/Blender" "/home/$KID/Art/Scratch" "/home/$KID/Art/Notes" "/home/$KID/Art/Inspire"
cat > /etc/gdm/custom.conf <<EOF
[daemon]
AutomaticLoginEnable=True
AutomaticLogin=$KID
EOF
mkdir -p /var/lib/AccountsService/users
printf '[User]\nSession=krita-kiosk\nSystemAccount=false\n' > /var/lib/AccountsService/users/$KID

# 4. Session = GNOME Kiosk + Krita, the dock, and the Library app. Root-owned files; the kid cannot edit them.
step 4 "Kiosk session files"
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
MemoryHigh=2000M
MemoryMax=2400M
TasksMax=256
Restart=on-failure
RestartSec=1
EOF
cat > /etc/systemd/user/art-library.service <<'EOF'
[Unit]
Description=Library app (kiosk)
BindsTo=gnome-session.target
After=gnome-session.target

[Service]
Environment=GDK_BACKEND=x11
ExecStart=/usr/bin/python3 /opt/art-kit/app/library-app.py
MemoryHigh=700M
MemoryMax=900M
TasksMax=128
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
# Never lock the screen on idle or wake from sleep (the kid account autologins into the kiosk).
cat >> /etc/dconf/db/local.d/00-kiosk <<'EOF'
[org/gnome/desktop/screensaver]
lock-enabled=false
idle-activation-enabled=false

[org/gnome/desktop/lockdown]
disable-lock-screen=true
disable-user-switching=true
EOF
cat >> /etc/dconf/db/local.d/locks/00-kiosk <<'EOF'
/org/gnome/desktop/screensaver/lock-enabled
/org/gnome/desktop/screensaver/idle-activation-enabled
/org/gnome/desktop/lockdown/disable-lock-screen
/org/gnome/desktop/lockdown/disable-user-switching
EOF
mkdir -p /etc/dconf/profile
grep -q '^system-db:local' /etc/dconf/profile/user 2>/dev/null || printf 'user-db:user\nsystem-db:local\n' > /etc/dconf/profile/user
dconf update

# 6. Remove Krita's Python support (Scripter = shell escape). _netsharedpath keeps it out after upgrades.
step 6 "Remove Krita Python plugin"
PY_SO=$(rpm -qla 'krita*' | grep -E 'kritapykrita\.so$' | paste -sd:)
[ -n "$PY_SO" ] || { echo "ERROR: kritapykrita.so not found; check Krita's Python plugin by hand." >&2; exit 1; }
echo "%_netsharedpath $PY_SO" > /etc/rpm/macros.kiosk
echo "$PY_SO" | tr : '\n' | xargs rm -f
# Krita defaults for 2 GB RAM + 60s autosave + local backup versions + palm rejection + large toolbox icons.
cat > /etc/xdg/kritarc <<EOF
imageWidthDef=1920
imageHeightDef=1200
imageResolutionDef=150
undoStackLimit=30
AutoSaveInterval=60
CreateBackupFile=true
backupfilelocation=0
numberofbackupfiles=10
autosavefileshidden=false
disableTouchOnCanvas=true
ToolBoxIconSize=32
memoryHardLimitPercent=35
memorySoftLimitPercent=5
memoryPoolLimitPercent=2

[FileDialog]
LastUsedDir=/home/$KID/Art/Drawing
EOF
# Remove browser leftovers (e.g. Firefox from installer) and register a no-op URL handler so
# tapping Help/Web links in Krita, Sweet Home 3D, or Blender cannot spawn a browser storm.
dnf remove -y --noautoremove firefox firefox-langpacks anaconda-webui anaconda-live >/dev/null 2>&1 || true
cat > /usr/share/applications/artkit-noop.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Disabled Browser
Exec=/usr/bin/true %u
NoDisplay=true
MimeType=x-scheme-handler/http;x-scheme-handler/https;text/html;
EOF
cat > /etc/xdg/mimeapps.list <<'EOF'
[Default Applications]
x-scheme-handler/http=artkit-noop.desktop
x-scheme-handler/https=artkit-noop.desktop
text/html=artkit-noop.desktop
EOF
update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
# Disable coredump storage so an app crash cannot spawn concurrent coredump workers and freeze RAM.
mkdir -p /etc/systemd/coredump.conf.d
cat > /etc/systemd/coredump.conf.d/kiosk.conf <<'EOF'
[Coredump]
Storage=none
ProcessSizeMax=0
EOF
if [ -f "/home/$KID/.config/kritarc" ]; then
  for kv in "disableTouchOnCanvas=true" "AutoSaveInterval=60" "CreateBackupFile=true" "backupfilelocation=0" "numberofbackupfiles=10" "autosavefileshidden=false"; do
    k="${kv%%=*}"
    if grep -q "^$k=" "/home/$KID/.config/kritarc"; then
      runuser -u "$KID" -- sed -i "s/^$k=.*/$kv/" "/home/$KID/.config/kritarc"
    else
      runuser -u "$KID" -- sh -c 'printf "\n%s\n" "$1" >> "$2"' _ "$kv" "/home/$KID/.config/kritarc"
    fi
  done
fi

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
dnf install -y tailscale dnf5-plugin-automatic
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
step 12 "Sweet Home 3D, Blender, and Scratch"
dnf install -y flatpak
flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install -y --noninteractive flathub com.sweethome3d.Sweethome3d org.blender.Blender org.turbowarp.TurboWarp
for app in com.sweethome3d.Sweethome3d org.blender.Blender org.turbowarp.TurboWarp; do
  flatpak override --system "$app" --unshare=network --nofilesystem=host --nofilesystem=home \
    --filesystem=/home/$KID/Art --filesystem=/var/lib/art-kit/Library:ro --filesystem=/home/$KID/Library:ro
done
flatpak override --system org.blender.Blender --nosocket=wayland --socket=x11   # X11: the dock can raise it
# Scratch (TurboWarp Desktop): X11 like Blender; no camera or microphone, only the GPU.
flatpak override --system org.turbowarp.TurboWarp --nosocket=wayland --socket=x11 --nodevice=all --device=dri
# Detect HiDPI primary display (>= 2200px wide, e.g. Surface Pro 2736x1824) for touch-friendly 2x UI scaling.
HIDPI_W=$(head -n 1 /sys/class/drm/card*-*/modes 2>/dev/null | grep -oE '^[0-9]+' | sort -nr | head -n 1 || true)
UI_SCALE=1.0
[ "${HIDPI_W:-0}" -ge 2200 ] && UI_SCALE=2.0
# Sweet Home 3D: smaller Java heap, no OpenGL for 2D (OpenGL left black, frozen areas on weak GPUs), HiDPI scale.
flatpak override --system com.sweethome3d.Sweethome3d --env="_JAVA_OPTIONS=-Xmx700m -XX:+UseSerialGC -Dsun.java2d.opengl=false -Dsun.java2d.uiScale=$UI_SCALE"
# Blender: save the kid's preferences (no Quick Setup or splash, 3-button mouse emulation for pen, 1-min autosave into ~/Art/Blender/.autosave, 5 save versions).
BV=$(LC_ALL=C flatpak info org.blender.Blender | awk '$1 == "Version:" { split($2, v, "."); print v[1] "." v[2] }')   # e.g. 4.5
if [ -n "$BV" ]; then
  runuser -u "$KID" -- mkdir -p "/home/$KID/Art/Blender/.autosave"
  KRUN=$(mktemp -d)
  chown "$KID:$KID" "$KRUN" && chmod 700 "$KRUN"
  (cd / && runuser -u "$KID" -- env -u DBUS_SESSION_BUS_ADDRESS -u DISPLAY -u WAYLAND_DISPLAY \
    HOME="/home/$KID" XDG_RUNTIME_DIR="$KRUN" flatpak run org.blender.Blender -b --factory-startup --python-expr \
    "import bpy; p = bpy.context.preferences; p.view.show_splash = False; p.view.ui_scale = $UI_SCALE; p.inputs.use_mouse_emulate_3_button = True; p.filepaths.use_auto_save_temporary_files = True; p.filepaths.auto_save_time = 1; p.filepaths.temporary_directory = '/home/$KID/Art/Blender/.autosave'; p.filepaths.save_version = 5; bpy.ops.wm.save_userpref(); bpy.ops.wm.save_as_mainfile(filepath='/home/$KID/Art/Blender/.blank-template.blend')") \
    || echo "WARNING: Blender default prefs skipped (non-fatal)."
  if [ -f "/home/$KID/Art/Blender/.blank-template.blend" ]; then
    install -D -m 644 "/home/$KID/Art/Blender/.blank-template.blend" /opt/art-kit/dock/blank.blend
    rm -f "/home/$KID/Art/Blender/.blank-template.blend"
  fi
  rm -rf "$KRUN"
fi

# Build pure-white 1920x1200 Krita blank template so krita-open auto-creates timestamped canvases.
if [ -f /usr/share/krita/templates/texture/.source/Texture2048x20488bitsrgb.kra ]; then
  mkdir -p /opt/art-kit/dock
  python3 -c '
import re, zipfile
src = "/usr/share/krita/templates/texture/.source/Texture2048x20488bitsrgb.kra"
dst = "/opt/art-kit/dock/blank.kra"
with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w") as zout:
    for info in zin.infolist():
        data = zin.read(info.filename)
        if info.filename == "maindoc.xml":
            txt = data.decode("utf-8")
            txt = re.sub(r"width=\"\d+\"", "width=\"1920\"", txt)
            txt = re.sub(r"height=\"\d+\"", "height=\"1200\"", txt)
            data = txt.encode("utf-8")
        elif info.filename.endswith("layer3.defaultpixel"):
            data = b"\xff\xff\xff\xff"
        comp = zipfile.ZIP_STORED if info.filename == "mimetype" else zipfile.ZIP_DEFLATED
        zout.writestr(info.filename, data, compress_type=comp)
' && chmod 644 /opt/art-kit/dock/blank.kra || true
fi

# 13. Dock at the bottom edge: Krita, Sweet Home 3D, Blender, Library, Wi-Fi, Report, battery, backup state, Power.
step 13 "Kiosk dock, Wi-Fi polkit, telemetry and report shippers"
#     The window rules need gnome-kiosk 51 or newer (Fedora 45+). MONITOR = the screen name, for example eDP-1.
install -D -m 755 "$(dirname "$0")/dock/kiosk-dock.py" /opt/art-kit/dock/kiosk-dock.py
install -D -m 644 "$(dirname "$0")/dock/telemetry.py" /opt/art-kit/dock/telemetry.py
install -D -m 755 "$(dirname "$0")/dock/krita-open" /opt/art-kit/dock/krita-open
install -D -m 755 "$(dirname "$0")/dock/blender-open" /opt/art-kit/dock/blender-open
install -D -m 755 "$(dirname "$0")/dock/scratch-open" /opt/art-kit/dock/scratch-open
install -D -m 755 "$(dirname "$0")/art-kit-telemetry.py" /usr/local/sbin/art-kit-telemetry
install -D -m 755 "$(dirname "$0")/art-kit-reporter.py" /usr/local/sbin/art-kit-reporter
MON=$(grep -l '^connected' /sys/class/drm/card*-*/status 2>/dev/null | head -n 1 | cut -d/ -f5 | cut -d- -f2- || true)
[ -n "$MON" ] || MON=eDP-1
mkdir -p /usr/local/share/gnome-kiosk
sed "s/MONITOR/$MON/" "$(dirname "$0")/dock/window-config.ini" > /usr/local/share/gnome-kiosk/window-config.ini
# Allow the dock's Power button (Sleep / Restart / Shut down) to work even with session inhibitors or admin SSH active.
mkdir -p /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/90-artkit-power.rules <<EOF
polkit.addRule(function(action, subject) {
  if (subject.user === "$KID" && /^org\.freedesktop\.login1\.(power-off|reboot|suspend)/.test(action.id)) {
    return polkit.Result.YES;
  }
});
EOF
# Allow the dock's Wi-Fi button to scan and join networks via NetworkManager (nftables still blocks all $KID packets).
cat > /etc/polkit-1/rules.d/90-artkit-wifi.rules <<EOF
polkit.addRule(function(action, subject) {
  if (subject.user === "$KID" && /^org\.freedesktop\.NetworkManager\.(network-control|wifi\.scan|settings\.modify\.(system|own))$/.test(action.id)) {
    return polkit.Result.YES;
  }
});
EOF
# Local spool writable by $KID; root-only /etc/art-kit holds optional telemetry.conf and reporter.conf (mode 600).
mkdir -p /var/spool/art-kit/reports /etc/art-kit
chown -R "$KID:$KID" /var/spool/art-kit
chmod 755 /var/spool/art-kit /var/spool/art-kit/reports
chmod 700 /etc/art-kit
cat > /etc/systemd/system/art-kit-telemetry.service <<'EOF'
[Unit]
Description=Art Kit OTLP telemetry shipper
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/art-kit-telemetry
EOF
cat > /etc/systemd/system/art-kit-telemetry.timer <<'EOF'
[Unit]
Description=Ship Art Kit telemetry every 2 minutes

[Timer]
OnBootSec=1min
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/art-kit-reporter.service <<'EOF'
[Unit]
Description=Art Kit problem report shipper
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/art-kit-reporter
EOF
cat > /etc/systemd/system/art-kit-reporter.path <<'EOF'
[Unit]
Description=Watch Art Kit problem report spool

[Path]
PathChanged=/var/spool/art-kit/reports

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/art-kit-reporter.timer <<'EOF'
[Unit]
Description=Retry pending Art Kit problem reports every 5 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now art-kit-telemetry.timer art-kit-reporter.path art-kit-reporter.timer

# 14. Daily page for the family at 21:00. The backup (60-backup.sh) needs the Tresorit installer: manual step i.
step 14 "Daily summary job"
sh "$(dirname "$0")/70-daily.sh"
fi

# 15. On-device setup: root/GRUB passwords + Tailscale SSH (1 QR scan). Agent/T3 logins happen remotely over SSH.
step 15 "Passwords and Tailscale SSH"
if [ -t 0 ] && [ "${NONINTERACTIVE:-0}" != 1 ]; then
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
  echo "Reminder: disable key expiry for '$HOST' in Tailscale."
  if [ -n "${SSH_CONNECTION:-}" ]; then
    setup_agents
  fi
else
  echo "Non-interactive shell: run 'sudo sh kiosk/install.sh --finish' interactively before rebooting."
fi

# 16. Final lockdown (applied last, after Tailscale, so an interruption never locks you out).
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
echo "From your main computer (with your browser and clipboard), finish agent logins & T3 Code:"
echo "  ssh -t $ADMIN@$HOST 'sudo sh ~/art-kit/kiosk/install.sh --agents'"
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
