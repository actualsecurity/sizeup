#!/usr/bin/env bash
# The installer's late-command: sizeup's first start and screen, and the system's settings, into the new system.
#   install-target.sh /target
# (tests/test_station_usb.py runs it against a folder, with a stand-in curtin.)
set -euo pipefail
T=${1:?the folder of the new system}
SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LIB=$T/usr/local/lib/sizeup-usb
ETC=$T/etc

install -d -m 0755 "$LIB" "$ETC/sizeup-usb" "$ETC/systemd/system" "$T/var/lib/sizeup-usb"
install -m 0755 "$SRC/first-start" "$LIB/first-start"
install -m 0644 "$SRC/screen.py" "$SRC/netcheck.py" "$LIB/"
install -m 0644 "$SRC/VERSION" "$ETC/sizeup-usb/VERSION"
install -m 0644 "$SRC/sizeup-usb-first-start.service" "$SRC/sizeup-usb-screen.service" "$ETC/systemd/system/"
printf 'REPO=https://github.com/actualsecurity/sizeup.git\nREF=main\n' > "$ETC/sizeup-usb/first-start.conf"

# wired DHCP on whatever card there is, now or after the disk moves; a missing network holds nothing up
install -d -m 0755 "$ETC/netplan" "$ETC/cloud/cloud.cfg.d"
rm -f "$ETC"/netplan/*.yaml
cat > "$ETC/netplan/50-sizeup-station.yaml" <<'NET'
network:
  version: 2
  ethernets:
    wired:
      match:
        name: "e*"
      dhcp4: true
      optional: true
NET
chmod 0600 "$ETC/netplan/50-sizeup-station.yaml"
echo 'network: {config: disabled}' > "$ETC/cloud/cloud.cfg.d/99-sizeup-no-network.cfg"
install -d -m 0755 "$ETC/systemd/system/systemd-networkd-wait-online.service.d"
cat > "$ETC/systemd/system/systemd-networkd-wait-online.service.d/sizeup.conf" <<'WAIT'
[Service]
ExecStart=
ExecStart=/usr/lib/systemd/systemd-networkd-wait-online --any --timeout=20
WAIT

# nothing answers the network: no name service of our own (resolved stays on 127.0.0.53)
install -d -m 0755 "$ETC/systemd/resolved.conf.d"
printf '[Resolve]\nLLMNR=no\nMulticastDNS=no\n' > "$ETC/systemd/resolved.conf.d/sizeup.conf"

# no news fetched at sign-in (one outside name fewer)
[ ! -f "$ETC/default/motd-news" ] || sed -i.bak 's/^ENABLED=.*/ENABLED=0/' "$ETC/default/motd-news"
rm -f "$ETC/default/motd-news.bak"

# never sleeps
for t in sleep suspend hibernate hybrid-sleep suspend-then-hibernate; do
  ln -sfn /dev/null "$ETC/systemd/system/$t.target"
done
install -d -m 0755 "$ETC/systemd/logind.conf.d"
printf '[Login]\nIdleAction=ignore\nHandleLidSwitch=ignore\nHandleLidSwitchExternalPower=ignore\nHandleSuspendKey=ignore\n' \
  > "$ETC/systemd/logind.conf.d/sizeup.conf"

# boot: no USB autosuspend (the dongles), fsck repairs by itself, a panic restarts, no waiting menu after a power cut
install -d -m 0755 "$ETC/default/grub.d"
cat > "$ETC/default/grub.d/99-sizeup-station.cfg" <<'GRUB'
GRUB_CMDLINE_LINUX_DEFAULT="usbcore.autosuspend=-1 fsck.repair=yes panic=30 consoleblank=0"
GRUB_TIMEOUT_STYLE=hidden
GRUB_TIMEOUT=1
GRUB_RECORDFAIL_TIMEOUT=1
GRUB

# Ubuntu's security updates stay on; nothing restarts the station by itself (#1574)
install -d -m 0755 "$ETC/apt/apt.conf.d"
cat > "$ETC/apt/apt.conf.d/99-sizeup-station" <<'APT'
Unattended-Upgrade::Automatic-Reboot "false";
DPkg::Lock::Timeout "600";
APT

# tty1 is sizeup's screen; kernel messages stay off it
ln -sfn /dev/null "$ETC/systemd/system/getty@tty1.service"
install -d -m 0755 "$ETC/sysctl.d"
echo 'kernel.printk = 3 4 1 3' > "$ETC/sysctl.d/99-sizeup-station.conf"

curtin in-target --target="$T" -- systemctl enable sizeup-usb-first-start.service sizeup-usb-screen.service
curtin in-target --target="$T" -- update-grub

# let the installer's end say "remove the installation medium, then press ENTER" (it doesn't when unattended)
rm -f /run/casper-no-prompt
msg="
  Installed. When the screen says so: TAKE THE USB STICK OUT, then press Enter.
sizeup-usb: installed"
printf '%s\n' "$msg" > /dev/console 2>/dev/null || true
[ ! -c /dev/ttyS0 ] || printf '%s\r\n' "$msg" > /dev/ttyS0 2>/dev/null || true
