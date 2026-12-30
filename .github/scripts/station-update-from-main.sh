#!/usr/bin/env bash
# CI (.github/workflows/station-install.yml, job update-from-main), as root on a clean Ubuntu 24.04: what a running
# station does when this change is merged. The commit before it is installed and started, with its own installer and
# updater; then the hub "runs" the new one, and that installed updater fetches, stages and switches to it.
#   station-update-from-main.sh BEFORE AFTER      (commits of the checkout in the current folder; AFTER builds on BEFORE)
set -euo pipefail

BEFORE=$(git rev-parse "$1^{commit}")
AFTER=$(git rev-parse "$2^{commit}")
WORK=/srv/sizeup-from-main
BARE=$WORK/sizeup.git
STATE=/var/lib/sizeup-update/state.json
CONFIG=/etc/sizeup/config.toml

say() { printf '\n== %s\n' "$*"; }
build() { curl -fsS --max-time 3 http://127.0.0.1:8091/healthz | python3 -c 'import json, sys; print(json.load(sys.stdin)["build"])'; }
is_build() { [ "$(build)" = "$1" ]; }
settled() { python3 -c 'import json, sys; d = json.load(open(sys.argv[1])); sys.exit(not (d.get("hub") == sys.argv[2] and d.get("state") in ("current", "failed")))' "$STATE" "$1"; }
state() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("state"))' "$STATE"; }
pid_of() { systemctl show -p MainPID --value "$1"; }
identity() {
  python3 -c 'import sys, tomllib; d = tomllib.load(open(sys.argv[1], "rb")); s = d["station"]; r = d["radio"]; print(s.get("id"), s.get("name"), s.get("lat"), s.get("lon"), r.get("auto_assign"), r.get("auto_assign_order"))' "$CONFIG"
}
wait_for() {
  local limit=$1
  shift
  for _ in $(seq 1 "$limit"); do
    if "$@" >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  echo "timed out after $limit s: $*" >&2
  return 1
}

say "before: $BEFORE, installed and running"
mkdir -p "$WORK/before"
git clone -q --bare . "$BARE"
git --git-dir="$BARE" update-ref refs/heads/main "$BEFORE"
git --git-dir="$BARE" symbolic-ref HEAD refs/heads/main
git --git-dir="$BARE" archive "$BEFORE" | tar -x -C "$WORK/before"
"$WORK/before/deploy/station/install-linux.sh" --ci --repo "$BARE" --ref main | tail -n 15
test "$(cat /opt/sizeup/current/BUILD)" = "$BEFORE"
mkdir -p /etc/systemd/system/sizeup-update.service.d
printf '[Service]\nEnvironment=SIZEUP_UPDATE_SETTLE_S=0\n' > /etc/systemd/system/sizeup-update.service.d/ci-no-settle.conf
systemctl daemon-reload
systemctl start sizeup-whisper.service sizeup-trunk-recorder.service sizeup-adsb.service sizeup-station.service
wait_for 120 is_build "$BEFORE"
systemctl enable --now sizeup-update.path sizeup-update.timer
was=$(identity)
echo "$was"
tr_pid=$(pid_of sizeup-trunk-recorder.service)
tr_build=$(readlink -f /opt/sizeup/trunk-recorder)
test "$tr_pid" -gt 0

say "after: $AFTER, by the updater that was installed with $BEFORE"
git --git-dir="$BARE" update-ref refs/heads/main "$AFTER"
t0=$(date +%s)
echo "$AFTER" > /run/sizeup/update-wanted
wait_for 3000 settled "$AFTER"
tail -n 1 /var/log/sizeup-update.log
echo "$(state) after $(( $(date +%s) - t0 )) s"
test "$(state)" = current
now=$(build)
if [ "$now" = "$BEFORE" ]; then
  echo "nothing the station runs changed: no switch"
else
  test "$now" = "$AFTER"
fi

say "the station is the same one, with the same jobs"
identity
test "$(identity)" = "$was"

# information for the review: a change that means to restart or rebuild these is allowed to
if [ "$(pid_of sizeup-trunk-recorder.service)" = "$tr_pid" ]; then echo "trunk-recorder: left running"
else echo "::notice::this change restarts trunk-recorder (P25) on every station"; fi
if [ "$(readlink -f /opt/sizeup/trunk-recorder)" = "$tr_build" ]; then echo "trunk-recorder: same build"
else echo "::notice::this change builds trunk-recorder again on every station"; fi
