# 2. Install Fedora

For the setup adult. Do this after [1-get-a-device.md](1-get-a-device.md). Time: about 1 hour.

Install Fedora on the device. Then run the kit ([3-run-the-kit.md](3-run-the-kit.md)).

## 1. Choose the download

Use **Fedora 45 or newer** (the dock needs gnome-kiosk 51). Use the **Everything netinstall** image. In the installer, choose **Minimal Install**.

| Option | Pick it when |
|---|---|
| **Everything netinstall + Minimal Install** (use this) | The kit installs only what it needs. No desktop is left to remove. The installer downloads packages, so Wi-Fi must work. |
| Workstation Live | You want a graphical installer and do not mind extra apps. The kit still works, but the device keeps more software. |

1. Go to fedoraproject.org. Choose **Download**. Choose the **Everything** netinstall image for x86_64.
2. Keep the file. It is an ISO file.

## 2. Make the USB stick

You need a USB stick of 8 GB or more. Writing erases the stick.

| # | Step |
|---|---|
| 1 | On your computer, install **Fedora Media Writer** from getfedora.org. |
| 2 | Open Fedora Media Writer. Select the ISO file from step 1 of section 1. |
| 3 | Select your USB stick. Write the image. Wait for it to finish. |

**You should see:** Media Writer reports that the write is complete.

## 3. Boot from the USB stick

**Surface only — turn off Secure Boot first** (otherwise the USB fails with `Verification failed: Security Violation`):

1. Hold **Power** for 15 seconds until the Surface is completely off.
2. Hold **Volume Up**, then press and release **Power**. Keep holding **Volume Up** until Surface UEFI opens.
3. Choose **Security** → **Secure Boot** → **Change configuration** → **None** → **OK**.
4. Choose **Boot configuration** and make sure **USB Storage** is enabled.
5. Choose **Exit** → **Restart now**. A red unlocked bar at boot is normal while Secure Boot is off.

Now boot the USB stick:

1. Plug the USB stick into the device.
2. Turn the device off.
3. Turn it on. Press the boot menu key for your device.

| Device | Boot menu key |
|---|---|
| Surface | Hold **Volume Down**. Press **Power**. Keep holding Volume Down until the menu shows. |
| Lenovo | **F12** at power on |
| HP | **F9** at power on |
| Other | Try **Esc**, **F12**, **F9**, or **F8** at power on. Check the device manual. |

**You should see:** the Fedora boot menu. Choose the line that starts with **Install Fedora**.

## 4. Use the installer

Follow the installer in this order.

| Screen | Choose |
|---|---|
| Language, keyboard | Your language and keyboard |
| Network & Host Name | Connect to Wi-Fi. Wait until it shows connected. |
| Software Selection | **Minimal Install** |
| Installation Destination | Whole disk, **Automatic**, `btrfs`, **Disk encryption OFF** (see below) |
| User Creation *(if shown)* | Only `$ADMIN` (see user table below). Some Fedora images ask for this on first boot instead. |
| Root Account | Skip. You set the root password later. |

### Disk layout

| Setting | Choose |
|---|---|
| Disk | The whole disk. This erases all data on it. |
| Storage configuration | Automatic |
| File system | btrfs (the default) |
| Disk encryption | Off. This kit does not use disk encryption. |

### Users

| User | Create at install? | Make administrator? |
|---|---|---|
| `$ADMIN` | Yes | Yes. Tick **Make this user administrator**. |
| `$KID` | **No.** `install.sh` creates it later. | Never. |

Do **not** create the kid's account here. Use the exact `$ADMIN` name in `kit.conf` later.

## 5. Finish the install and first boot

1. Click **Begin Installation** (or **Install**). Wait until it finishes.
2. Remove the USB stick.
3. Restart the device.
4. **If Fedora opens a Welcome / Create User screen on first boot:** create **only `$ADMIN`** (administrator, with a password — **not** the kid's account), connect Wi-Fi if asked, finish the welcome screen, and open **Terminal**.
5. **If Fedora shows a text login prompt:** log in as `$ADMIN`.

## 6. Secure Boot

| Device | Secure Boot during install | After install |
|---|---|---|
| Surface | Off (set in section 3) | Turn back on (**Microsoft & 3rd-party CA**) after the MOK step in [3-run-the-kit.md](3-run-the-kit.md), section 5, step e. |
| Other | Leave on or off. Both work. | Nothing to do. |

Surface MOK note: the blue **MokManager** screen appears after the first reboot that follows `install.sh`. Choose **Enroll MOK**, then **Continue**, then **Yes**. Type the password `surface` (QWERTY layout).

## 7. First update

Log in as `$ADMIN`. Run:

```sh
sudo dnf upgrade --refresh -y
sudo reboot
```

**You should see:** `Complete!` at the end of the upgrade. The device restarts.

## Checklist

- [ ] Fedora installed with Minimal Install.
- [ ] Only `$ADMIN` exists. `$ADMIN` is an administrator.
- [ ] Wi-Fi works.
- [ ] First update done.
- [ ] Next: [3-run-the-kit.md](3-run-the-kit.md).
