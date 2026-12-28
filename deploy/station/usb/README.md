# A station from a USB stick

A blank PC becomes a sizeup station: plug in the stick, the network cable and the power, answer one question, wait.

**The PC:** 64-bit Intel or AMD, a disk of 30 GB or more inside it, a wired network. **The whole disk is erased.**
The stick (8 GB or more) holds no password and no key, so it can be used again and again.

## Write the stick (on a Mac)

1. GitHub > the repo > **Actions** > **station-usb**. Take the image **only from a run on `main` that was started with
   "Run workflow"** (never from a pull request's run: anyone's changes can be in it). None there: press **Run
   workflow** (branch `main`) and wait for green, a few hours with its test. Then **Artifacts** > `sizeup-station-usb`
   (kept 3 days) and unzip it: `sizeup-station-usb.iso`.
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

## Before you leave it in a firehouse

**Set the password and the keys first.** Until the password is set, anyone at the PC's keyboard can set it (and then
owns the station), enter keys of their own and change the network. After that the screen asks for it.

A person who has the PC in their hands can **always** get in, password or not: the disk is not encrypted (it has to
start by itself after a power cut). A stolen or lost PC: tell the admin, who replaces the station's keys.

## What the screen says

| It says | Do |
|---|---|
| Installing (about 30 minutes) | Wait. |
| No network: check the cable | Check the cable and the router. It goes on by itself. |
| No address | The router gives this PC none: ask the network's owner (below), or set a fixed address. |
| No internet / Names are not found | The network works, the internet (or its DNS) does not. It goes on by itself. |
| This network has a sign-in page | Ask its owner to let this card through: read them the `Card` line. |
| Blocked: ... does not let NAME through | Give the owner the sheet below. |
| The certificate of NAME is not the site's own | The network inspects traffic. Ask its owner to leave these names alone. The station never accepts it. |
| The clock is wrong | Type `n`, set the network's time server. |
| Something went wrong | It tries again by itself. |
| Ready: enter the station's keys | Press Enter. Type a new password for this computer (twice), then the station token, Client ID and Client Secret from the admin. Nothing shows while you type. |
| This station is set up | Done. The keyboard and screen can be unplugged. |

A key typed wrong: type `k`, press Enter, give the computer's password, type the keys again.

The screen also shows the network card's address (MAC) and IP. **A network that needs settings:** type `n`, press Enter:
a fixed address (address, gateway, DNS) or the network's own time server. Each is tried first and put back if it does
not work. Automatic is the normal way. (After the password is set, `n` asks for it.) Wi-Fi is not supported: use a cable.

## When it is stuck

- **The PC starts into Windows or says "no boot device":** use the boot menu key and pick the USB stick.
- **The question comes back after installing:** the stick is still in. Turn the PC off, take it out, turn it on.
- **No disk to install on:** the disk is under 30 GB, broken, or a USB drive.
- **An error during the install, or "Something went wrong" for over an hour:** photograph the screen (it shows which
  commit made the stick) and send it to the admin. Turning the PC off and on is always safe after the install; during
  the install from the stick, start again with the stick.
- **The password is lost:** install again with the stick.

## For whoever runs the network

The station is one small PC on a wired port. **Outgoing connections only:** nothing needs to reach it, no port
forwarding, no fixed address, no access to other devices. It gets its address by DHCP (a fixed one can be set at its
screen) and uses your DNS. Please do not inspect (re-sign) its HTTPS: it refuses a certificate that isn't the site's
own. Its MAC address is on its screen.

| To | Port | For |
|---|---|---|
| `sizeup.actualsecurity.org` | TCP 443 | the station's own service (through Cloudflare), all the time |
| `github.com` | TCP 443 | the program and its updates |
| `pypi.org`, `files.pythonhosted.org` | TCP 443 | a library the program uses, at install and some updates |
| `huggingface.co`, `*.hf.co` | TCP 443 | the speech model, at install |
| `archive.ubuntu.com`, `security.ubuntu.com` | TCP 80 | system programs and security updates (signed) |
| `ntp.ubuntu.com`, `0.ubuntu.pool.ntp.org`, `1.ubuntu.pool.ntp.org`, `2.ubuntu.pool.ntp.org` | UDP 123 | the clock (or your own time server, set at its screen) |
| `connectivity-check.ubuntu.com` | TCP 80 | telling a sign-in page from no internet |
| your DHCP and DNS | UDP 67/68, 53 | the address and names |

May be blocked without harm (Ubuntu's own extras): `api.snapcraft.io`, `*.snapcraftcontent.com`, `esm.ubuntu.com`,
`changelogs.ubuntu.com`.

Only on the one station that runs the incident-source adapter: `github.com` TCP **22** (its code), the adapter's own
service (the admin gives the name), and `ssm.<region>.amazonaws.com` TCP 443 if its credentials are kept in AWS.

Traffic: the most is at install (system programs, program sources, a speech model of about 200 MB); running, it
sends what the radios hear. Neither is measured yet.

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
