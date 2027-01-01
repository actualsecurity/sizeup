# The station on NixOS

A station's whole machine as one build: the system, the radio programs, speech-to-text and sizeup (#1571). It is built and
tested once, and every station of the same kind runs exactly that. **On trial:** no station runs it yet.

- `flake.nix`, `flake.lock`: what is built, and the exact system version.
- `programs.nix`: rtl-sdr-blog, trunk-recorder with our patch, readsb, whisper and its model, at the versions
  `install-linux.sh` pins.
- `station.nix`: sizeup, the services (the same files as in `../systemd/`), users, the dongles' rules.
- `setup.py`: before the services start, the config when there is none, and the files under `/var/lib/sizeup`.
- `update.py`, `builds.json`: updates (below); where the builds are, and the key they must be signed with.
- `test.nix`, `test-updates.nix`: all of it in virtual machines (`.github/workflows/station-nixos.yml`).
- `machine.nix`: a PC as a station: its disk, network card and own screen (`screen/`: password, keys, each dongle's job, network). No remote login.
- `good.py`: a new system counts as good only when sizeup answers on it. After three failed starts the PC goes back to the
  system before by itself.
- `stick/`: the USB stick that installs all of it, without internet. It asks one question: which disk to erase.
- `test-access.nix`, `test-broken.nix`: only for GitHub's virtual PC (`.github/scripts/station-stick-test.py`). Its stick says
  TEST ONLY and is never kept.

**What a station keeps**, outside every build: `/etc/sizeup` (its settings and its token) and `/var/lib/sizeup`
(recordings, databases, what waits for the hub).

**Builds are public. Never put a token, a key or a station's own details in these files.**

An update of sizeup alone restarts only sizeup: trunk-recorder keeps its control channel and whisper its model. A service
restarts when the program it runs, or its own file, changed.

## After a freeze or an outage

- **In the PC's BIOS, set "power on after an outage"** (on a NUC: F2 at start, Power, "After Power Failure": "Power On").
  Without it a station stays off when the power returns.
- A kernel that locks up restarts the PC; the hardware watchdog restarts one that stops altogether. One crashed driver or
  hung program (a broken dongle) doesn't: the other radios go on.
- At every start `sizeup-alive` says in one line how the last run ended: shut down properly, or not (power lost or frozen,
  kernel panic, watchdog, as far as something shows which), when it was last alive and how long it was gone (`alive.py`).
- A wired card with its cable in and no address or gateway is set up afresh after 3 minutes, later the network service is
  restarted, with growing waits (`netheal.py`); while IPv6 still works only twice. Never the PC, and never for an internet outage.

Both lines, the card's link going down and up, and the kernel's errors are in the station's log on the hub.

## Updates

GitHub builds and tests every commit of main once, signs it and puts it in our storage
(`.github/workflows/station-builds.yml`). A station takes the one the hub runs:

1. It downloads only what its disk doesn't have. Anything without our signature is refused: the note that names
   the build (`sign.py`) and the build itself.
2. It checks the new build with its own settings, beside the running one.
3. It waits for the same quiet moment as every station: never during a page or one of our calls just dispatched.
4. It switches. Only what changed is restarted; another kernel restarts the PC.
5. If sizeup doesn't answer, or the station has no network with it, it goes back by itself and doesn't try that build
   again.

`sizeup-station autoupdate status|now|on|off` and `rollback` work as on Ubuntu. A commit that changes nothing a station runs
(docs, tests, the hub's own files) restarts nothing.

`builds.json` names the storage and the key that signs its builds (sizeup-aws steps 41 and 43). The storage is private and a
station has no key for it: the hub gives each one a pass that only reads, for an hour, against the station's own token. A build that names none doesn't update itself.

**The private county adapter** is never in a build. The one station that has it keeps it beside the system
(`/opt/sizeup/adapters`), made there from its own repo with `sudo sizeup-station adapter setup`. Only one station may have it.

**Not here yet:** one station at a time (#1618), and AIS-catcher (the ship receiver; on Ubuntu it is installed by hand too).
