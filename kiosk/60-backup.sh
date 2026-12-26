#!/bin/sh
# Tresorit backup. Run as root, after install.sh. Names come from kit.conf.
#   sh kiosk/60-backup.sh /path/to/tresorit_installer.run   (then type the Tresorit password, press Enter)
#   2FA: TOTP=123456 sh kiosk/60-backup.sh ...
# The password is read from stdin once. This script never writes it to a file.
# Tresorit keeps its own login secret in /home/$ADMIN (autologin).
#
# Sources (official Tresorit docs):
#   Install:  https://support.tresorit.com/hc/en-us/articles/216114157-Tresorit-for-Linux-FAQ
#             (download tresorit_installer.run from https://tresorit.com/download, run it as a normal user)
#   CLI:      https://support.tresorit.com/hc/en-us/articles/360009330614-Using-Tresorit-CLI-for-Linux
#             (tresorit-daemon, login --password-on-stdin [--totp], sync --start, transfers, X11 libs)
#   Filters:  https://support.tresorit.com/hc/en-us/articles/217103697-Exclude-specific-file-types-from-sync-advanced
#             (.tresorit/Filters/local.filter, "[Ignore] <path>")
#
# Result:
#   Backup      = /home/$KID (except Library: install.sh downloads it again) + /home/$KID/.kiosk-etc/etc.tar.gz.
#                 $ADMIN reads the kid home through ACLs (read only). Make parents Readers in the Tresorit app.
#   From Family = synced to /home/$ADMIN/From Family. Root copies only .png .jpg .jpeg .pdf .txt
#                 to /var/lib/art-kit/Library/From Family (root:$KID, mode 750/640: the kid reads, cannot write).
#                 It is outside the kid home (~/Library is a link to it), so root never writes through her paths.
#   /run/art-kit/backup-state = "ok|sync|fail <ISO-time> [reason]" for the dock (every 15 min). sync = transfers still listed.
set -eu
. "$(dirname "$0")/../kit.conf"   # KID, ADMIN, TRESORIT_EMAIL

[ -n "$TRESORIT_EMAIL" ] || { echo "TRESORIT_EMAIL is empty in kit.conf: no backup."; exit 0; }

TD=/home/$ADMIN/.local/share/tresorit
CLI=$TD/tresorit-cli

# 1. Packages. The CLI doc says Tresorit needs X11 libs; these are the Fedora names of its Ubuntu list.
dnf install -y acl rsync xcb-util-wm xcb-util-image xcb-util-keysyms xcb-util-renderutil libxkbcommon-x11

# 2. Client (as $ADMIN, never as root: FAQ). Auto-download official installer if no path was given.
if [ ! -x "$CLI" ]; then
  INST="${1:-}"
  if [ -z "$INST" ]; then
    INST=/tmp/tresorit_installer.run
    curl -fsSL -o "$INST" https://installer.tresorit.com/tresorit_installer.run
    chmod 755 "$INST"
  fi
  printf 'n\nn\n' | runuser -u "$ADMIN" -- sh "$INST"
fi

# 3. Helper: root runs it. Mirrors /home/$KID (excluding caches/Library) into $ADMIN-owned /home/$ADMIN/Backup
#    (so tresorit-daemon has full ownership for inotify + xattrs with zero Permission denied errors),
#    copies From Family into the read-only Library, and writes /run/art-kit/backup-state for the dock.
cat > /usr/local/sbin/art-kit-backup <<EOF
#!/bin/sh
set -u
install -d -m 755 /run/art-kit
exec 9>/run/art-kit/backup.lock
flock 9
H=/home/$KID
B=/home/$ADMIN/Backup
E=\$B/.kiosk-etc
if [ "\${1:-}" = nightly ]; then
  # Only the kiosk config that install.sh and these scripts write. No keys, Wi-Fi, or password files.
  C="etc/gdm/custom.conf etc/systemd/user etc/dconf/db/local.d etc/dconf/profile/user etc/sysctl.d/90-kiosk.conf
     etc/systemd/logind.conf.d/kiosk.conf etc/modprobe.d/kiosk-usb.conf etc/rpm/macros.kiosk etc/xdg/kritarc
     etc/nftables/kiosk.nft etc/sysconfig/nftables.conf etc/dnf/automatic.conf etc/fstab etc/systemd/system/tresorit.service
     etc/systemd/system/art-kit-backup.service etc/systemd/system/art-kit-backup.timer etc/systemd/system/art-kit-backup-watch.service
     etc/systemd/system/art-kit-daily.service etc/systemd/system/art-kit-backup-nightly.service
     etc/systemd/system/art-kit-backup-nightly.timer etc/systemd/system/art-kit-daily.timer
     usr/local/share/gnome-kiosk/window-config.ini var/lib/AccountsService/users/$KID"
  install -d -o $ADMIN -g $ADMIN -m 700 "\$B" "\$E"
  if tar -C / --ignore-failed-read -czf "\$E/etc.tmp" \$C || [ \$? -eq 1 ]; then
    chown $ADMIN:$ADMIN "\$E/etc.tmp" && chmod 600 "\$E/etc.tmp" && mv -f "\$E/etc.tmp" "\$E/etc.tar.gz"
  else rm -f "\$E/etc.tmp"; exit 1; fi
  exit 0
fi
# Preserve previous versions of modified or deleted files under ~/Art/.History/ BEFORE rsync overwrites them,
# so both the latest save and every previous state are synced immediately into Tresorit Backup.
install -d -o $ADMIN -g $ADMIN -m 700 "\$B"
KID_UID=\$(id -u $KID 2>/dev/null || echo "")
KID_GID=\$(id -g $KID 2>/dev/null || echo "")
if [ -x /usr/local/sbin/art-kit-snapshot ] && [ -d "\$H/Art" ] && [ -d "\$B/Art" ]; then
  /usr/local/sbin/art-kit-snapshot "\$H/Art" "\$B/Art" \${KID_UID:+--uid "\$KID_UID"} \${KID_GID:+--gid "\$KID_GID"} || true
fi
# Mirror kid home into $ADMIN-owned Backup folder using --chown so unchanged files keep their ctime
# and do not trigger spurious Tresorit rescans (preserves .tresorit and .kiosk-etc inside \$B).
rsync -a --delete --no-specials --no-devices --chown=$ADMIN:$ADMIN \\
  --exclude='/.tresorit' --exclude='/.kiosk-etc' --exclude='/Library' \\
  --exclude='/.cache' --exclude='/.local/share/Trash' --exclude='/.local/share/gvfs-metadata' \\
  --exclude='/.local/share/xorg' --exclude='/.local/state' --exclude='/.config/ibus' \\
  --exclude='/.config/mozilla' --exclude='/.var/app/*/cache' --exclude='/.Xauthority' \\
  --exclude='/.ICEauthority' --exclude='/.dbus' --exclude='*/lock' \\
  --exclude='*.tmp' --exclude='*.part' --exclude='*.swp' --exclude='.goutputstream-*' \\
  "\$H/" "\$B/"
# From Family: only Library file types. Root-owned, the kid reads only.
F="/home/$ADMIN/From Family"
if [ -d "\$F" ]; then
  rsync -rt --delete --delete-excluded --prune-empty-dirs --chown=root:$KID --chmod=Du=rwx,Dg=rx,Do=,Fu=rw,Fg=r,Fo= \\
    --exclude='.*' --include='*/' --include='*.[pP][nN][gG]' --include='*.[jJ][pP][gG]' \\
    --include='*.[jJ][pP][eE][gG]' --include='*.[pP][dD][fF]' --include='*.[tT][xX][tT]' --exclude='*' \\
    "\$F/" "/var/lib/art-kit/Library/From Family/"
fi
# State for the dock (porcelain columns: TRESOR<tab>STATUS<tab>FILES_LEFT<tab>ERRORS).
R= T= T_STATE= T_LEFT=0
systemctl -q is-active tresorit.service || R="sync service stopped"
[ -n "\$R" ] || T=\$(runuser -u $ADMIN -- $CLI transfers --tresor Backup --porcelain 2>/dev/null) || R="tresorit-cli error"
if [ -z "\$R" ]; then
  T_STATE=\$(printf '%s\n' "\$T" | awk -F '\t' '{print \$2; exit}')
  T_LEFT=\$(printf '%s\n' "\$T" | awk -F '\t' '{print \$3 + 0; exit}')
fi
[ -n "\$R" ] || [ -n "\$(find "\$E/etc.tar.gz" -mmin -2880 2>/dev/null)" ] || R="etc copy older than 2 days"
if [ -z "\$R" ] && { [ "\$T_STATE" = syncing ] || [ "\${T_LEFT:-0}" -gt 0 ]; }; then echo "sync \$(date -Is)"
elif [ -z "\$R" ]; then echo "ok \$(date -Is)"; else echo "fail \$(date -Is) \$R"; fi > /run/art-kit/backup-state.tmp
chmod 644 /run/art-kit/backup-state.tmp && mv -f /run/art-kit/backup-state.tmp /run/art-kit/backup-state
EOF
chmod 755 /usr/local/sbin/art-kit-backup
install -m 755 "$(dirname "$0")/backup-watch.py" /usr/local/sbin/art-kit-backup-watch
install -m 755 "$(dirname "$0")/art-kit-snapshot.py" /usr/local/sbin/art-kit-snapshot

# 4. Sync folders (both owned by $ADMIN so Tresorit has full inotify + xattr ownership).
install -d -o "$ADMIN" -g "$ADMIN" -m 700 "/home/$ADMIN/Backup" "/home/$ADMIN/From Family"
install -d -o root -g "$KID" -m 750 "/var/lib/art-kit/Library/From Family"

# 5. systemd units. The CLI doc: start tresorit-daemon with no arguments from an init script.
# TODO: check that tresorit-daemon stays in the foreground (Type=simple). If it forks, use Type=forking.
cat > /etc/systemd/system/tresorit.service <<EOF
[Unit]
Description=Tresorit sync as $ADMIN (Backup, From Family)
Wants=network-online.target
After=network-online.target

[Service]
Type=forking
User=$ADMIN
ExecStart=$CLI start
ExecStop=$CLI stop
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/art-kit-backup.service <<'EOF'
[Unit]
Description=Copy From Family to the Library, write the backup state

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/art-kit-backup
EOF
cat > /etc/systemd/system/art-kit-backup.timer <<'EOF'
[Unit]
Description=Backup mirror, From Family sync, and state every 2 minutes

[Timer]
OnBootSec=30s
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
EOF
rm -f /etc/systemd/system/art-kit-backup.path
cat > /etc/systemd/system/art-kit-backup-watch.service <<EOF
[Unit]
Description=Watch Art Kit files recursively and mirror to Tresorit on create or edit
After=tresorit.service

[Service]
Type=simple
ExecStart=/usr/local/sbin/art-kit-backup-watch --recursive "/home/$KID/Art" --recursive "/home/$ADMIN/From Family" --shallow "/home/$KID" -- /usr/local/sbin/art-kit-backup
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/art-kit-backup-nightly.service <<'EOF'
[Unit]
Description=ACLs for the admin and /etc copy into the Backup tresor

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/art-kit-backup nightly
EOF
cat > /etc/systemd/system/art-kit-backup-nightly.timer <<'EOF'
[Unit]
Description=Nightly backup prep at 03:00

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
/usr/local/sbin/art-kit-backup nightly   # first ACLs and /etc copy (after the units: they are in it)
# Fedora SELinux blocks systemd (init_t) from executing user_home_t binaries; label bin_t.
chcon -t bin_t "$TD/tresorit-daemon" "$TD/tresorit-cli" 2>/dev/null || true
systemctl enable --now tresorit.service
for _ in 1 2 3 4 5 6 7 8 9 10; do
  runuser -u "$ADMIN" -- "$CLI" status >/dev/null 2>&1 && break
  sleep 1
done

# 6. Login. The password goes from stdin to the CLI through a pipe (printf is a shell builtin: not in ps).
[ -t 0 ] && { printf 'Tresorit password for %s: ' "$TRESORIT_EMAIL" >&2; stty -echo; }
IFS= read -r PW
[ -t 0 ] && { stty echo; echo >&2; }
printf '%s\n' "$PW" | runuser -u "$ADMIN" -- "$CLI" login --email "$TRESORIT_EMAIL" --password-on-stdin ${TOTP:+--totp "$TOTP"}
unset PW

# 7. Start sync. Create Backup and From Family tresors automatically if they do not exist yet.
runuser -u "$ADMIN" -- "$CLI" tresors -p | awk -F '\t' '$1 == "Backup"' | grep -q . || \
  runuser -u "$ADMIN" -- "$CLI" create-tresor --tresor Backup
runuser -u "$ADMIN" -- "$CLI" tresors -p | awk -F '\t' '$1 == "From Family"' | grep -q . || \
  runuser -u "$ADMIN" -- "$CLI" create-tresor --tresor "From Family"
runuser -u "$ADMIN" -- "$CLI" sync --start Backup --path "/home/$ADMIN/Backup"
runuser -u "$ADMIN" -- "$CLI" sync --start "From Family" --path "/home/$ADMIN/From Family"

/usr/local/sbin/art-kit-backup || true
systemctl disable --now art-kit-backup.path >/dev/null 2>&1 || true
systemctl enable --now art-kit-backup-watch.service art-kit-backup.timer art-kit-backup-nightly.timer
echo "Done. Check: sudo -u $ADMIN $CLI tresors ; cat /run/art-kit/backup-state"
