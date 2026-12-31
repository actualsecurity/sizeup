# The station in a virtual machine, with no dongles and no token: it runs, records nothing and waits for its token.
# Started, asked to transcribe a recording, updated (P25 and whisper must keep running), taken back, restarted, power cut.
{ pkgs, station }:
let
  first = "1111111111111111111111111111111111111111";
  second = "2222222222222222222222222222222222222222";
  whisper = (import ./programs.nix { inherit pkgs; }).whisper;
in
pkgs.testers.runNixOSTest {
  name = "sizeup-station";
  nodes.machine = {
    imports = [ station ];
    virtualisation = { memorySize = 4096; cores = 4; diskSize = 8192; };
    sizeup.station.build = first;
    # a sizeup update and nothing else: another commit
    specialisation.next.configuration.sizeup.station.build = pkgs.lib.mkForce second;
  };
  testScript = ''
    SERVICES = ["sizeup-station", "sizeup-trunk-recorder", "sizeup-whisper", "sizeup-adsb", "sizeup-ais", "sizeup-logread",
                "sizeup-stt-encode"]

    def up(build):
        machine.wait_for_unit("multi-user.target")
        for s in SERVICES:
            machine.wait_for_unit(f"{s}.service")
        machine.wait_until_succeeds("curl -fsS http://127.0.0.1:8091/healthz", timeout=180)
        got = machine.succeed("cat /opt/sizeup/current/BUILD").strip()
        assert got == build, f"runs {got}, not {build}"

    def pid(s):
        return machine.succeed(f"systemctl show -p MainPID --value {s}.service").strip()

    with subtest("a first start"):
        up("${first}")
        machine.succeed("test \"$(stat -c '%U:%G %a' /etc/sizeup/config.toml)\" = 'root:sizeup 640'")
        machine.succeed("cmp /etc/sizeup/config.toml /opt/sizeup/current/deploy/station/config.station.toml")
        machine.succeed("test \"$(cat /sys/module/usbcore/parameters/usbfs_memory_mb)\" = 0")
        machine.succeed("systemctl is-active chronyd")

    with subtest("its programs"):
        machine.succeed("/opt/sizeup/trunk-recorder/bin/trunk-recorder --version 2>&1 | grep -i 5.2.0")
        machine.succeed("find -L /opt/sizeup/trunk-recorder -name libunit_script.so | grep -q .")
        machine.fail("ldd /opt/sizeup/trunk-recorder/bin/trunk-recorder | grep 'not found'")
        machine.succeed("/opt/sizeup/readsb/bin/readsb --version")
        machine.succeed("test -x /opt/sizeup/rtl-sdr/bin/rtl_fm && test -x /opt/sizeup/rtl-sdr/bin/rtl_sdr")
        machine.wait_until_succeeds("test -f /run/sizeup-adsb/decoder.json", timeout=30)
        print(machine.execute("sizeup-station doctor")[1])      # (no dongles, no token: some of it fails by design)

    with subtest("speech to text"):
        machine.copy_from_host("${whisper.src}/samples/jfk.wav", "/tmp/jfk.wav")
        machine.wait_until_succeeds("curl -s -o /dev/null http://127.0.0.1:8179/", timeout=120)
        said = machine.succeed("curl -fsS -F file=@/tmp/jfk.wav -F response_format=text http://127.0.0.1:8179/inference")
        assert "country" in said, said

    with subtest("an update of sizeup leaves P25 and speech to text running"):
        before = {s: pid(s) for s in SERVICES}
        machine.succeed("echo '# mine' >> /etc/sizeup/config.toml")
        machine.succeed("/run/current-system/specialisation/next/bin/switch-to-configuration test >&2")
        up("${second}")
        after = {s: pid(s) for s in SERVICES}
        for s in ["sizeup-trunk-recorder", "sizeup-whisper", "sizeup-adsb", "sizeup-ais", "sizeup-logread"]:
            assert before[s] == after[s], f"{s} was restarted"
        assert before["sizeup-station"] != after["sizeup-station"], "sizeup still runs the old build"
        machine.succeed("grep -qx '# mine' /etc/sizeup/config.toml")

    with subtest("a restart: the build it boots, its own config kept"):
        machine.shutdown()
        machine.start()
        up("${first}")
        machine.succeed("grep -qx '# mine' /etc/sizeup/config.toml")

    with subtest("a config that a power cut left empty is made again"):
        machine.succeed("truncate -s 0 /etc/sizeup/config.toml && sync")
        machine.crash()
        machine.start()
        up("${first}")
        machine.succeed("cmp /etc/sizeup/config.toml /opt/sizeup/current/deploy/station/config.station.toml")

    failed = machine.succeed("systemctl --failed --no-legend --plain").strip()
    assert not failed, failed
  '';
}
