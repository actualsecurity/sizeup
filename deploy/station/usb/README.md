# A station from a USB stick

A blank PC becomes a sizeup station: plug in the stick, the network cable and the power, answer one question, wait.

**The PC:** 64-bit Intel or AMD, a disk of 30 GB or more inside it, a wired network. **The whole disk is erased.**
The stick (8 GB or more) holds no password and no key, so it can be used again and again.

## Write the stick (on a Mac)

1. GitHub > the repo > **Actions** > **station-usb** > the newest green run > **Artifacts** > `sizeup-station-usb`.
   Unzip it: `sizeup-station-usb.iso`. (Kept a few days. **Run workflow** makes a new one, a few hours with its test.)
2. Put the stick in. Write the file to it with [balenaEtcher](https://etcher.balena.io): **Flash from file**, pick the
   stick, **Flash**. (Or in Terminal: `diskutil list` to find the stick's `/dev/diskN`, then
   `diskutil unmountDisk /dev/diskN` and `sudo dd if=sizeup-station-usb.iso of=/dev/rdiskN bs=4m`. A wrong N erases
   that disk.)

## Set the PC up once (its BIOS)

Press the key shown at power-on (often `F2`, `Del` or `F10`):

- **After power loss** (or "Restore on AC power loss"): **Power On**. Otherwise a power cut leaves it off.
- **Boot from USB**: allowed. Some PCs need the one-time boot menu (often `F12`) to start from the stick.
- **Secure Boot** may stay as it is.

## Install

1. Plug in the network cable, the stick and the power. Start the PC (from the stick).
2. The screen shows the disk that will be erased. Type `erase` and press Enter. With several disks, type `erase` and
   the disk's number (`erase 2`). USB drives are never offered.
3. Wait. When it says so, **take the stick out** and press Enter. The PC restarts.
4. It installs sizeup by itself (about 30 minutes; an older PC can take over an hour). Leave it on.

## What the screen says

| It says | Do |
|---|---|
| Installing (about 30 minutes) | Wait. |
| No network: check the cable | Check the cable and the router. It goes on by itself. |
| No internet | The network works, the internet does not. It goes on by itself. |
| Something went wrong | It tries again by itself. |
| Ready: enter the station's keys | Press Enter. Type a new password for this computer (twice), then the station token, Client ID and Client Secret from the admin. Nothing shows while you type. |
| This station is set up | Done. The keyboard and screen can be unplugged. |

A key typed wrong: type `k`, press Enter, give the computer's password, type the keys again.

## When it is stuck

- **The PC starts into Windows or says "no boot device":** use the boot menu key and pick the USB stick.
- **The question comes back after installing:** the stick is still in. Turn the PC off, take it out, turn it on.
- **No disk to install on:** the disk is under 30 GB, broken, or a USB drive.
- **An error during the install, or "Something went wrong" for over an hour:** photograph the screen (it shows which
  commit made the stick) and send it to the admin. Turning the PC off and on is always safe after the install; during
  the install from the stick, start again with the stick.
- **The password is lost:** install again with the stick.

## For the admin

- `make-image.py` makes the image on Linux (`xorriso`): the pinned Ubuntu Server ISO (SHA-256 checked) plus
  `autoinstall/` and `stick/`. `/sizeup/VERSION` on the stick and the screen say which commit.
- The installed system: user `station` (in sudo), password locked until it is set at the screen. No SSH server, nothing
  listening beyond localhost. Never sleeps, no USB autosuspend, fsck repairs by itself. Ubuntu's security updates stay
  on, with no automatic restart.
- The first start (`sizeup-usb-first-start.service`, `journalctl -u sizeup-usb-first-start`, installer log
  `/var/log/sizeup-install.log`) clones `main` over HTTPS and runs `../install-linux.sh`. Once done it never runs again;
  updates then follow the hub as on any station. `tty2` (Alt+F2) has a normal sign-in.
- The test in a virtual machine: `.github/workflows/station-usb.yml`.
