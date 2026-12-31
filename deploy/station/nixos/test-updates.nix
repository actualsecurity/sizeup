# Updates for real (update.py), between two virtual machines: "builds" serves signed systems as the storage does, "machine"
# is a station that has none of them. It must take the hub's build, leave P25 running, refuse one that isn't signed, and go
# back by itself from one on which sizeup never starts. (An update with a restart of the PC: the stick's test.)
{ pkgs, station }:
let
  first = "1111111111111111111111111111111111111111";
  second = "2222222222222222222222222222222222222222";
  third = "3333333333333333333333333333333333333333";
  # made for this test, new every time
  key = pkgs.runCommand "test-key" { nativeBuildInputs = [ pkgs.nix ]; } ''
    mkdir $out
    export NIX_STATE_DIR=$TMPDIR NIX_STORE_DIR=$TMPDIR/store HOME=$TMPDIR
    nix-store --generate-binary-cache-key test-1 $out/secret $out/public
  '';
  # What Amazon's storage does for a private one: nothing without a pass (it doesn't check the signature itself)
  storage = pkgs.writeText "storage.py" ''
    import http.server

    class Storage(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            who = self.headers.get("authorization", "")
            if not who.startswith("AWS4-HMAC-SHA256 Credential=MADEUPKEYMADEUPKEY/") or self.headers.get("x-amz-security-token") != "madeuptokenmadeuptoken":
                return self.send_error(403)
            super().do_GET()

        do_HEAD = do_GET

        def translate_path(self, path):
            return super().translate_path(path.removeprefix("/store"))

    http.server.ThreadingHTTPServer(("", 8080), lambda *a: Storage(*a, directory="/srv")).serve_forever()
  '';
in
pkgs.testers.runNixOSTest {
  name = "sizeup-station-updates";
  includeTestScriptReferences = false;                         # else "machine" has the builds before it fetched them
  nodes.machine = { extendModules, lib, ... }: {
    imports = [ station ];
    # a disk of its own, with its own system on it and nothing else
    virtualisation = { memorySize = 4096; cores = 4; diskSize = 8192; useNixStoreImage = true; writableStore = true; };
    boot.loader.grub.enable = false;
    system.build.installBootLoader = lib.mkForce "${pkgs.coreutils}/bin/true";
    sizeup.station.build = lib.mkOverride 900 first;           # over the flake's own (1000), under the two below
    environment.etc."sizeup-builds.json".source = lib.mkForce (pkgs.writeText "builds.json" (builtins.toJSON {
      url = "s3://store?endpoint=builds:8080&scheme=http&region=us-east-1";
      key = lib.trim (builtins.readFile "${key}/public");
    }));
    systemd.services.sizeup-update.environment = { SIZEUP_UPDATE_SETTLE_S = "0"; SIZEUP_ADAPTER_ALLOW_LOCAL = "1"; };
    system.build.second = (extendModules { modules = [{ sizeup.station.build = second; }]; }).config.system.build.toplevel;
    system.build.third = (extendModules {
      modules = [
        { sizeup.station.build = third; }
        { systemd.units."sizeup-station.service".text = lib.mkForce "[Service]\nExecStart=/run/current-system/sw/bin/false\n"; }
      ];
    }).config.system.build.toplevel;
  };
  nodes.builds = { nodes, ... }: {
    virtualisation = { memorySize = 3072; cores = 4; diskSize = 12288; additionalPaths = [ nodes.machine.system.build.second nodes.machine.system.build.third key ./sign.py ]; };
    networking.firewall.allowedTCPPorts = [ 8080 ];
    environment.systemPackages = [ pkgs.openssl pkgs.python3 ];
    systemd.tmpfiles.rules = [ "d /srv/builds 0755 root root -" ];
    systemd.services.storage = {
      wantedBy = [ "multi-user.target" ];
      after = [ "systemd-tmpfiles-setup.service" ];
      serviceConfig.ExecStart = "${pkgs.python3}/bin/python3 ${storage}";
    };
  };
  testScript = { nodes, ... }: ''
    import json

    SYSTEMS = {"${second}": "${nodes.machine.system.build.second}", "${third}": "${nodes.machine.system.build.third}"}
    NIX = "nix --extra-experimental-features nix-command"
    KEPT = ["sizeup-trunk-recorder", "sizeup-whisper", "sizeup-adsb"]

    def publish(sha, n, sign=True, sign_note=True):
        """What the workflow does."""
        if sign:
            builds.succeed(f"{NIX} store sign -r -k ${key}/secret {SYSTEMS[sha]}")
        builds.succeed(f"{NIX} copy --no-check-sigs --to 'file:///srv?compression=none' {SYSTEMS[sha]} >&2", timeout=900)
        note = {"build": sha, "n": n, "urgent": 0, "runs": {"x86_64-linux": sha}, "systems": {"x86_64-linux": SYSTEMS[sha]}}
        builds.succeed(f"rm -f /srv/builds/{sha}.json*; echo '{json.dumps(note)}' > /srv/builds/{sha}.json")
        if sign_note:
            builds.succeed(f"python3 ${./sign.py} ${key}/secret /srv/builds/{sha}.json")
        else:
            builds.succeed(f"head -c 64 /dev/zero > /srv/builds/{sha}.json.sig")

    def update(sha):
        """What sizeup does when the hub says which build it runs."""
        machine.succeed(f"echo {sha} > /run/sizeup/update-wanted")
        machine.wait_until_fails("systemctl is-active sizeup-update.service", timeout=20)
        machine.execute("systemctl start sizeup-update.service", timeout=600)
        print(machine.execute("journalctl -u sizeup-update --no-pager | tail -40; sizeup-station autoupdate status")[1])

    def runs(sha):
        machine.wait_until_succeeds("curl -fsS http://127.0.0.1:8091/healthz", timeout=180)
        assert sha in machine.succeed("curl -fsS http://127.0.0.1:8091/healthz"), "sizeup runs another build"
        assert machine.succeed("cat /run/current-system/etc/sizeup-build").strip() == sha

    def state():
        return json.loads(machine.succeed("cat /var/lib/sizeup-update/state.json"))

    def pids():
        return {s: machine.succeed(f"systemctl show -p MainPID --value {s}.service").strip() for s in KEPT}

    machine.start()
    builds.start()
    machine.wait_for_unit("multi-user.target")
    builds.wait_for_unit("storage.service")
    machine.wait_until_succeeds("curl -sS http://builds:8080/", timeout=60)
    runs("${first}")
    # (the stick's nixos-install does this on a real one)
    machine.succeed("nix-env --profile /nix/var/nix/profiles/system --set $(readlink -f /run/current-system)")

    with subtest("nothing without the hub's pass for the storage"):
        update("${second}")
        runs("${first}")
        machine.succeed("journalctl -u sizeup-update | grep 'no pass for the storage'")
        assert not state().get("failed"), state()
        a_pass = {"key": "MADEUPKEYMADEUPKEY", "secret": "madeupsecretmadeup", "token": "madeuptokenmadeuptoken", "until": 4000000000}
        machine.succeed(f"install -m 600 /dev/null /run/sizeup/builds-pass; echo '{json.dumps(a_pass)}' > /run/sizeup/builds-pass")

    with subtest("a build that isn't there yet"):
        update("${second}")
        runs("${first}")
        assert state()["state"] == "behind" and not state().get("failed"), state()

    with subtest("nothing without our signature: neither the note nor what it names"):
        machine.fail(f"test -e {SYSTEMS['${second}']}")
        publish("${second}", 2, sign=False, sign_note=False)
        update("${second}")
        runs("${first}")
        machine.succeed("journalctl -u sizeup-update | grep 'signed with our key'")
        publish("${second}", 2, sign=False)
        update("${second}")
        runs("${first}")
        machine.fail(f"test -e {SYSTEMS['${second}']}/etc/sizeup-build")
        # (nix's words for "not from anybody we trust"; the very same files are taken below, once signed)
        assert "no substituter" in state()["last"]["why"], state()

    with subtest("the hub's build, P25 and speech to text left running"):
        builds.succeed("rm -rf /srv/*.narinfo /srv/nar")         # (else a copy leaves the unsigned ones as they are)
        publish("${second}", 2)
        machine.succeed("rm -f /var/lib/sizeup-update/state.json; echo '# mine' >> /etc/sizeup/config.toml")
        before = pids()
        update("${second}")
        runs("${second}")
        assert state()["last"]["result"] == "ok", state()
        assert pids() == before, "an update of sizeup restarted more than sizeup"
        machine.succeed("grep -qx '# mine' /etc/sizeup/config.toml")

    with subtest("a private adapter (a made-up one) beside the system, its credential for sizeup only"):
        machine.succeed("""
            set -e
            mkdir -p /srv/adapter/example_adapter /etc/credstore && cd /srv/adapter
            printf '%s\\n' '[build-system]' 'requires = ["setuptools"]' 'build-backend = "setuptools.build_meta"' \\
              '[project]' 'name = "example-adapter"' 'version = "1.0"' \\
              '[project.entry-points."sizeup.incident_sources"]' 'example = "example_adapter:make"' > pyproject.toml
            printf '%s\\n' 'def make(*a, **k):' '    return None' > example_adapter/__init__.py
            git init -q -b main . && git add -A && git -c user.name=t -c user.email=t@example.org commit -qm one
            install -m 600 /dev/null /etc/sizeup/adapter-deploy-key
            echo '{"repo": "/srv/adapter", "ref": "main", "env": []}' > /etc/sizeup/adapter-pending.json
            echo made-up > /etc/credstore/sizeup-adapter.EXAMPLE && chmod 600 /etc/credstore/sizeup-adapter.EXAMPLE
        """)
        update("${second}")
        runs("${second}")
        assert "installed" in machine.succeed("sizeup-station adapter status"), "no adapter"
        machine.succeed("ls /opt/sizeup/adapter-for/*/example_adapter/__init__.py")
        machine.succeed("test -f /run/credentials/sizeup-station.service/sizeup-adapter.EXAMPLE")
        pid = machine.succeed("systemctl show -p MainPID --value sizeup-station.service").strip()
        assert "made-up" not in machine.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ")
        assert pids() == before, "an adapter restarted more than sizeup"

    with subtest("one on which sizeup never starts: back by itself, and not again"):
        publish("${third}", 3)
        update("${third}")
        runs("${second}")
        assert state()["last"]["result"] == "rolled back" and "${third}" in state()["failed"], state()
        assert pids() == before
        update("${third}")
        runs("${second}")

    with subtest("back by hand"):
        machine.succeed("sizeup-station rollback >&2")
        runs("${first}")
        # (the first one never had an adapter; it gets its own at the next look)
        update("${first}")
        machine.succeed("ls /opt/sizeup/adapter-for/$(basename $(readlink -f /etc/sizeup-release))/ADAPTER.json")
        runs("${first}")
  '';
}
