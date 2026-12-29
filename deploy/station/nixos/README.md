# The station on NixOS

A station's whole machine as one build: the system, the radio programs, speech-to-text and sizeup (#1571). It is built and
tested once, and every station of the same kind runs exactly that. **On trial:** no station runs it yet.

- `flake.nix`, `flake.lock`: what is built, and the exact system version.
- `programs.nix`: rtl-sdr-blog, trunk-recorder with our patch, readsb, whisper and its model, at the versions
  `install-linux.sh` pins.
- `station.nix`: sizeup, the services (the same files as in `../systemd/`), users, the dongles' rules.
- `setup.py`: before the services start, the config when there is none, and the files under `/var/lib/sizeup`.
- `test.nix`: all of it in a virtual machine (`.github/workflows/station-nixos.yml`).
- `machine.nix`: a PC as a station: its disk, network card and own screen (`screen/`). No remote login.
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

**Not here yet:** updates, the county CAD adapter, and AIS-catcher (the ship receiver; on Ubuntu it is installed by hand too).
