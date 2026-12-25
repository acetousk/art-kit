# 3. Run the kit

For the setup adult. Do this after [2-install-fedora.md](2-install-fedora.md). Log in as `$ADMIN` at the device.

You need: Wi-Fi that works, and the `$ADMIN` password.

## 1. Get the kit

Choose one option.

| Option | Commands |
|---|---|
| **A. Git** (use this) | `sudo dnf install -y git`<br>`git clone https://github.com/acetousk/art-kit.git`<br>`cd art-kit` |
| **B. ZIP** | Download the ZIP from the GitHub page. Then run `sudo dnf install -y unzip`, `unzip <file>.zip`, and `cd` into the new folder. |

**You should see:** a folder with `kit.conf`, `kiosk/`, and `docs/` in it.

## 2. Edit kit.conf

1. Run `sudo dnf install -y nano`.
2. Run `nano kit.conf`.
3. Set the four lines below.
4. Save: press **Ctrl+O**, then **Enter**. Exit: press **Ctrl+X**.

| Line | Set to | Example |
|---|---|---|
| `KID` | The kid's user name. Use a nickname, not a real name. **Must be different from `ADMIN`.** | `kid` |
| `ADMIN` | Your current Fedora login (`whoami`). **Must match exactly.** | `helper` |
| `HOST` | The device name on your Tailscale network | `art-kiosk` |
| `SURFACE` | `yes` for a Microsoft Surface. `no` for any other device. | `no` |

Check with `whoami` before you save. Do **not** put your logged-in user in `KID`.

## 3. Check the internet

`install.sh` downloads packages and files. Check the connection first.

```sh
ping -c 2 fedoraproject.org
```

**You should see:** `2 packets received`. If not, connect Wi-Fi with the command in section 5, step g.

## 4. Run install.sh

```sh
cd art-kit
sudo sh kiosk/install.sh
```

Run it with `sh`. The file is not marked as a program.

This step takes a long time. The library download is about 3 GB. The script prints `[1/16]` through `[16/16]` with live download/render progress, asks for root/GRUB passwords and **one** Tailscale QR scan, locks down, and prompts to reboot.

Normal messages during the run:
- **`Locking password for user ...`**: expected. The kid account auto-logs in with no password. `$ADMIN` uses Tailscale SSH with passwordless `sudo`.
- **Surface MOK message**: expected. `surface-secureboot` queues a signing key for **MokManager** on the next reboot (explained below).

**You should see:** `Done.` followed by the remote login command and reboot prompt.

If the script stops (or you press **Ctrl+C**), run `sudo sh kiosk/install.sh` again. It skips finished steps and resumes downloads.

To undo the kiosk lockdown at any time, run `sudo sh kiosk/uninstall.sh` (keeps `/home/$KID/Art`, Tailscale, and the cached Library; add `--purge-library` to delete the Library cache too). Safe to run more than once.

## 5. Manual steps (almost all handled by `install.sh`)

`install.sh` handles steps **a**–**c** on the device (root password, GRUB password, Tailscale QR). Do step **d** (agent logins + T3 Code) **remotely from your main computer** so you can use your own browser and clipboard:

```sh
ssh -t $ADMIN@$HOST 'sudo sh ~/art-kit/kiosk/install.sh --agents'
```

| Step | What to do | Command | You should see |
|---|---|---|---|
| **a** | Set the root password. Use a long password. Only you know it. | `sudo passwd root` | `all authentication tokens updated successfully` |
| **b** | Set the GRUB password. It blocks boot-menu edits. A normal boot needs no password. | `sudo grub2-setpassword` | A prompt for the password, twice |
| **c** | Connect Tailscale. Open the link. Sign in. Then in the Tailscale admin console, turn off key expiry for this device, and check `ssh $ADMIN@$HOST true` from your computer. | `sudo tailscale up --ssh` | A sign-in link |
| **d** | Sign in to agents (`claude auth login`, `agy login --no-browser`, `codex login --device-auth`) and start T3 Code for `$ADMIN`. On your computer, add the device in T3 Code: **Settings**, **Environments**, **Add environment**, **SSH**, `$ADMIN@$HOST`. | `sudo -iu $ADMIN t3 up --headless` | A sign-in link |
| **e** | **Surface only.** Restart. On the blue **MokManager** screen: **Enroll MOK**, **Continue**, **Yes**, type `surface`, then restart. Then turn Secure Boot back on in UEFI (hold **Volume Up** + **Power** → **Security** → **Secure Boot** → **Microsoft & 3rd-party CA**). Other devices: restart only. | `sudo reboot` | The kiosk starts after restart |
| **f** | Restart into UEFI (Surface: hold **Volume Up** and press **Power**). Set a UEFI password. Turn off boot from USB. Keep the password with the root password. A USB system has no kiosk and no firewall. Disk encryption is off (`docs/2`): if the device can be stolen, think about it, but then each start needs a password. | `sudo reboot` | UEFI asks for the password |
| **g** | Connect Wi-Fi. Use this only if Wi-Fi is down. Replace `<SSID>` and `<password>`. Keep the quotes. | `sudo nmcli device wifi connect "<SSID>" password "<password>"` | `successfully activated` |

### What is MokManager? (Surface only)

**MokManager** (Machine Owner Key Manager) is a blue boot screen that appears once after `install.sh` installs the `linux-surface` kernel. It adds the `linux-surface` signing key to UEFI so your Surface lets that kernel boot once you turn **Secure Boot** back on.

When MokManager asks for a password, type **`surface`**. That is a one-time enrollment password set by the `surface-secureboot` package — **not** your Linux or root password.

Step g is last in the list. Steps 1 to 4 need Wi-Fi first. Connect Wi-Fi before you run `install.sh`.

## 6. Test

Run these checks by hand. `kiosk/tests.sh` is not installed by `kiosk/install.sh`.

- [ ] **Pen pressure:** In Krita, draw a light line, then a hard line. The line gets thicker when you press harder.
- [ ] **Keys:** Press **Ctrl+Alt+F2**. Nothing happens.
- [ ] **Quit:** In Krita, choose **File**, then **Quit**. Krita starts again.
- [ ] **Python:** Open **Tools**, then **Scripts**. There is no Scripter entry.
- [ ] **Rotation:** Turn the screen. The screen turns.
- [ ] **Low battery:** Test what the device does at low battery.
- [ ] **Kid has no network:** Run `sudo -u $KID curl -sI https://fedoraproject.org`. You should see an error.
- [ ] **Admin SSH:** From your computer, run `tailscale ssh $ADMIN@$HOST`. You should log in with no password prompt.

## Checklist

- [ ] `kit.conf` is set.
- [ ] `install.sh` finished with `Done.`
- [ ] Steps a to g are done.
- [ ] Every test in section 6 passes.
- [ ] Next: [4-first-day.md](4-first-day.md).
