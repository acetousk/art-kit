#!/bin/sh
# Interactive post-install helper: root/GRUB passwords, Tailscale SSH, agent logins, T3 Code, reboot.
# Run as root after kiosk/install.sh (safe to stop and re-run; skips steps already done).
set -eu

[ "$(id -u)" -eq 0 ] || { echo "ERROR: run with sudo: sudo sh kiosk/finish.sh" >&2; exit 1; }
. "$(dirname "$0")/../kit.conf"   # ADMIN, HOST, SURFACE

ask() {
  # ask "Prompt" default(y|n)
  if [ "$2" = y ]; then printf '%s [Y/n]: ' "$1"; else printf '%s [y/N]: ' "$1"; fi
  read -r ans || ans=""
  case "${ans:-$2}" in [Yy]*) return 0 ;; *) return 1 ;; esac
}

as_admin() {
  su - "$ADMIN" -c "PATH=\"\$HOME/.local/bin:\$PATH\"; $1"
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
  echo "Open the link below on your phone or another computer to sign in:"
  tailscale up --ssh
fi
echo "Reminder: in the Tailscale admin console, disable key expiry for '$HOST',"
echo "and verify from your computer:  ssh $ADMIN@$HOST true"

printf '\n==> [4/6] Agent logins for %s (headless — open links on your phone or main laptop)\n' "$ADMIN"
for spec in \
  "Claude Code|claude|claude auth status|claude auth login" \
  "Antigravity|agy|agy login --status|agy login --no-browser" \
  "Codex|codex|codex login status|codex login --device-auth"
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
    as_admin "$login_cmd" || echo "  - $label login skipped or failed (re-run finish.sh anytime)."
  fi
done

printf '\n==> [5/6] T3 Code (t3 up)\n'
if as_admin "command -v t3 >/dev/null 2>&1"; then
  if ask "Run 't3 up --headless' for $ADMIN now?" y; then
    as_admin "t3 up --headless" || echo "  - t3 up failed (re-run finish.sh anytime)."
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
