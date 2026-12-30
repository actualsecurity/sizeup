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
in
pkgs.testers.runNixOSTest {
  name = "sizeup-station-updates";
  nodes.machine = { extendModules, lib, ... }: {
    imports = [ station ];
    # a disk of its own, with its own system on it and nothing else
    virtualisation = { memorySize = 4096; cores = 4; diskSize = 8192; useNixStoreImage = true; writableStore = true; };
    boot.loader.grub.enable = false;
    system.build.installBootLoader = lib.mkForce "${pkgs.coreutils}/bin/true";
    sizeup.station.build = lib.mkDefault first;
    environment.etc."sizeup-builds.json".source = lib.mkForce (pkgs.writeText "builds.json" (builtins.toJSON {
      url = "http://builds:8080";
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
    virtualisation = { memorySize = 2048; diskSize = 4096; additionalPaths = [ nodes.machine.system.build.second nodes.machine.system.build.third key ]; };
    networking.firewall.allowedTCPPorts = [ 8080 ];
    systemd.tmpfiles.rules = [ "d /srv/builds 0755 root root -" ];
    systemd.services.storage = {
      wantedBy = [ "multi-user.target" ];
      after = [ "systemd-tmpfiles-setup.service" ];
      serviceConfig.ExecStart = "${pkgs.python3}/bin/python3 -m http.server 8080 --directory /srv";
    };
  };
  testScript = { nodes, ... }: ''
    import json

    SYSTEMS = {"${second}": "${nodes.machine.system.build.second}", "${third}": "${nodes.machine.system.build.third}"}
    NIX = "nix --extra-experimental-features nix-command"
    KEPT = ["sizeup-trunk-recorder", "sizeup-whisper", "sizeup-adsb"]

    def publish(sha, n, sign=True):
        """What the workflow does, for the paths a station of this test doesn't have."""
        have = set(machine.succeed("nix-store -qR /run/current-system").split())
        new = [p for p in builds.succeed(f"nix-store -qR {SYSTEMS[sha]}").split() if p not in have]
        print(f"{len(new)} new paths")
        if sign:
            builds.succeed(f"{NIX} store sign -k ${key}/secret {' '.join(new)}")
        builds.succeed(f"{NIX} copy --no-recursive --no-check-sigs --to 'file:///srv?compression=zstd' {' '.join(new)}")
        note = {"build": sha, "n": n, "urgent": 0, "runs": {"x86_64-linux": sha}, "systems": {"x86_64-linux": SYSTEMS[sha]}}
        builds.succeed(f"echo '{json.dumps(note)}' > /srv/builds/{sha}.json")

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
    machine.wait_until_succeeds("curl -fsS http://builds:8080/", timeout=60)
    runs("${first}")
    machine.succeed("mkdir -p /run/sizeup")

    with subtest("a build that isn't there yet"):
        update("${second}")
        runs("${first}")
        assert state()["state"] == "behind" and not state().get("failed"), state()

    with subtest("one without a signature is refused"):
        machine.fail(f"test -e {SYSTEMS['${second}']}")
        publish("${second}", 2, sign=False)
        update("${second}")
        runs("${first}")
        machine.fail(f"test -e {SYSTEMS['${second}']}/etc/sizeup-build")
        assert "signature" in state()["last"]["why"], state()

    with subtest("the hub's build, P25 and speech to text left running"):
        builds.succeed("rm -rf /srv/*.narinfo /srv/nar")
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
        machine.succeed("test -f /opt/sizeup/adapter/example_adapter/__init__.py")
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
        machine.succeed("test -f /opt/sizeup/adapter/ADAPTER.json")
  '';
}
