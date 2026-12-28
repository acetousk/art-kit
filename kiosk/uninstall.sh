#!/bin/sh
# Undo kiosk/install.sh. Safe to run after a partial install, a full install, or multiple times.
# Keeps /home/$KID/Art (the kid's art) and Tailscale/T3 Code.
# Pass --purge-library to also remove /var/lib/art-kit and /var/cache/art-kit.
set -eu

[ "$(id -u)" -eq 0 ] || { echo "ERROR: run with sudo: sudo sh kiosk/uninstall.sh" >&2; exit 1; }
. "$(dirname "$0")/../kit.conf"   # KID, ADMIN

PURGE_LIBRARY=no
for arg in "$@"; do
  case "$arg" in
    --purge-library) PURGE_LIBRARY=yes ;;
    *) echo "Usage: sudo sh kiosk/uninstall.sh [--purge-library]" >&2; exit 1 ;;
  esac
done

# 1. Unlock first: restore text login, TTYs, SysRq, USB storage, and $ADMIN password.
systemctl set-default multi-user.target >/dev/null 2>&1 || ln -sf /usr/lib/systemd/system/multi-user.target /etc/systemd/system/default.target
systemctl disable --now gdm >/dev/null 2>&1 || true
rm -f /etc/systemd/logind.conf.d/kiosk.conf /etc/sysctl.d/90-kiosk.conf /etc/modprobe.d/kiosk-usb.conf
sysctl -w kernel.sysrq=1 >/dev/null 2>&1 || true
if id "$ADMIN" >/dev/null 2>&1; then
  case "$(passwd -S "$ADMIN" 2>/dev/null | awk '{print $2}')" in
    L|LK) passwd -u "$ADMIN" >/dev/null 2>&1 || true ;;
  esac
  # Only drop NOPASSWD sudoers once $ADMIN has a usable password (avoid lockout).
  case "$(passwd -S "$ADMIN" 2>/dev/null | awk '{print $2}')" in
    P|PS) rm -f /etc/sudoers.d/90-artkit-admin "/etc/sudoers.d/90-$ADMIN" ;;
    *) echo "NOTE: $ADMIN has no password set; keeping /etc/sudoers.d/90-artkit-admin. Run: sudo passwd $ADMIN" ;;
  esac
fi

# 2. Remove kiosk session, autologin, dconf locks, and dock.
rm -f /etc/gdm/custom.conf "/var/lib/AccountsService/users/$KID"
[ ! -f /etc/pam.d/gdm-password ] || sed -i "/pam_succeed_if\.so user = $KID quiet/d" /etc/pam.d/gdm-password
rm -f /usr/share/wayland-sessions/krita-kiosk.desktop /usr/share/gnome-session/sessions/krita-kiosk.session
rm -rf /etc/systemd/user/gnome-session@krita-kiosk.target.d
rm -f /etc/systemd/user/krita-kiosk.service /etc/systemd/user/art-library.service /etc/systemd/user/art-dock.service
rm -f /etc/dconf/db/local.d/00-kiosk /etc/dconf/db/local.d/locks/00-kiosk
! command -v dconf >/dev/null 2>&1 || dconf update || true
rm -rf /opt/art-kit/dock /opt/art-kit/app /usr/local/share/gnome-kiosk/window-config.ini \
  /etc/polkit-1/rules.d/90-artkit-power.rules /etc/polkit-1/rules.d/90-artkit-wifi.rules

# 3. Remove firewall block, Krita overrides, Flatpak overrides, timers, and swapfile.
rm -f /etc/nftables/kiosk.nft
[ ! -f /etc/sysconfig/nftables.conf ] || sed -i '\|kiosk\.nft|d' /etc/sysconfig/nftables.conf
! command -v nft >/dev/null 2>&1 || nft delete table inet kiosk >/dev/null 2>&1 || true
rm -f /etc/rpm/macros.kiosk /etc/xdg/kritarc /etc/xdg/mimeapps.list \
  /usr/share/applications/artkit-noop.desktop /etc/systemd/coredump.conf.d/kiosk.conf
if command -v flatpak >/dev/null 2>&1; then
  flatpak override --system --reset com.sweethome3d.Sweethome3d >/dev/null 2>&1 || true
  flatpak override --system --reset org.blender.Blender >/dev/null 2>&1 || true
  flatpak override --system --reset org.turbowarp.TurboWarp >/dev/null 2>&1 || true
fi
systemctl disable --now art-kit-daily.timer dnf5-automatic.timer \
  art-kit-telemetry.timer art-kit-reporter.path art-kit-reporter.timer >/dev/null 2>&1 || true
rm -f /etc/systemd/system/art-kit-daily.timer /etc/systemd/system/art-kit-daily.service /usr/local/sbin/art-kit-daily \
  /etc/systemd/system/art-kit-telemetry.timer /etc/systemd/system/art-kit-telemetry.service /usr/local/sbin/art-kit-telemetry \
  /etc/systemd/system/art-kit-reporter.path /etc/systemd/system/art-kit-reporter.timer /etc/systemd/system/art-kit-reporter.service /usr/local/sbin/art-kit-reporter
rm -rf /var/spool/art-kit
rm -f /etc/dnf/automatic.conf /etc/dnf/libdnf5.conf.d/90-artkit-surface-kernel.conf
systemctl daemon-reload >/dev/null 2>&1 || true
swapoff /var/swapfile >/dev/null 2>&1 || true
rm -f /var/swapfile
[ ! -f /etc/fstab ] || sed -i '\|^[[:space:]]*/var/swapfile[[:space:]]|d' /etc/fstab

# 4. Library symlink (keep /home/$KID/Art; keep cached Library unless --purge-library).
[ ! -L "/home/$KID/Library" ] || rm -f "/home/$KID/Library"
if [ "$PURGE_LIBRARY" = yes ]; then
  rm -rf /var/lib/art-kit /var/cache/art-kit
fi

echo "Done. Kiosk lockdown removed. Kept /home/$KID/Art (and Tailscale). Reboot to return to normal text login."
echo "Optional: run 'sudo dnf reinstall -y krita' to restore Krita's Python plugin."
