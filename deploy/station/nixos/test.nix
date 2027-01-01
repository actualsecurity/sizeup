# The station in a virtual machine, with no dongles and no token: it runs, records nothing and waits for its token.
# Started, asked to transcribe a recording, updated (P25 and whisper must keep running), taken back, restarted, power cut,
# a kernel panic, a lost address.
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
    # the network as on a station (machine.nix), and less waiting before a card is set up afresh
    networking.useNetworkd = true;
    networking.interfaces.eth0.useDHCP = true;
    systemd.network.wait-online.anyInterface = true;
    systemd.services.sizeup-network.environment.SIZEUP_NET_WAIT_S = "20";
    # a virtual machine has no UEFI store for crash traces: a piece of memory that a restart leaves alone
    boot.initrd.kernelModules = [ "ramoops" ];                # (loaded before systemd-pstore looks)
    boot.kernelParams = [ "nokaslr" "reserve_mem=2M:4096:oops" "ramoops.mem_name=oops" "ramoops.record_size=0x20000" ];
    # a sizeup update and nothing else: another commit
    specialisation.next.configuration.sizeup.station.build = pkgs.lib.mkForce second;
  };
  testScript = ''
    SERVICES = ["sizeup-station", "sizeup-trunk-recorder", "sizeup-whisper", "sizeup-adsb", "sizeup-ais", "sizeup-logread",
                "sizeup-stt-encode", "sizeup-alive", "sizeup-network"]

    def up(build):
        machine.wait_for_unit("multi-user.target")
        for s in SERVICES:
            machine.wait_for_unit(f"{s}.service")
        machine.wait_until_succeeds("curl -fsS http://127.0.0.1:8091/healthz", timeout=180)
        got = machine.succeed("cat /opt/sizeup/current/BUILD").strip()
        assert got == build, f"runs {got}, not {build}"

    def ended(words):
        """This start's line about the run before it."""
        machine.wait_until_succeeds(f"journalctl -b -u sizeup-alive -o cat | grep -F '{words}'", timeout=60)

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
        for s in ["sizeup-trunk-recorder", "sizeup-whisper", "sizeup-adsb", "sizeup-ais", "sizeup-logread", "sizeup-alive",
                  "sizeup-network"]:
            assert before[s] == after[s], f"{s} was restarted"
        assert before["sizeup-station"] != after["sizeup-station"], "sizeup still runs the old build"
        machine.succeed("grep -qx '# mine' /etc/sizeup/config.toml")

    with subtest("a restart: the build it boots, its own config kept"):
        machine.shutdown()
        machine.start()
        up("${first}")
        machine.succeed("grep -qx '# mine' /etc/sizeup/config.toml")
        ended("the last run was shut down properly")

    with subtest("a config that a power cut left empty is made again"):
        machine.succeed("truncate -s 0 /etc/sizeup/config.toml && sync")
        machine.crash()
        machine.start()
        up("${first}")
        machine.succeed("cmp /etc/sizeup/config.toml /opt/sizeup/current/deploy/station/config.station.toml")
        ended("the last run was NOT shut down: power lost, frozen or reset")

    with subtest("a kernel panic restarts the machine, and is named after it"):
        machine.shutdown()
        machine.start(allow_reboot=True)                         # (else the driver's machine just stops)
        up("${first}")
        assert machine.succeed("sysctl -n kernel.panic_on_oops kernel.hung_task_panic").split() == ["1", "0"]
        before = machine.succeed("cat /proc/sys/kernel/random/boot_id")
        machine.succeed("sync && systemd-run --on-active=3 sh -c 'echo c > /proc/sysrq-trigger'")
        machine.connected = False
        up("${first}")
        assert machine.succeed("cat /proc/sys/kernel/random/boot_id") != before
        ended("the last run was NOT shut down: kernel panic (sysrq triggered crash)")

    with subtest("a card that lost its address gets it back, without a restart"):
        address = "ip -4 addr show dev eth0 scope global | grep -q inet && ip -4 route show default dev eth0 | grep -q via"
        machine.wait_until_succeeds(address, timeout=60)
        machine.sleep(15)                                        # (seen with it)
        before = machine.succeed("cat /proc/sys/kernel/random/boot_id")
        machine.succeed("ip addr flush dev eth0")
        machine.wait_until_succeeds("journalctl -u sizeup-network -o cat | grep -F 'setting the card up afresh'", timeout=90)
        machine.wait_until_succeeds(address, timeout=90)
        assert machine.succeed("cat /proc/sys/kernel/random/boot_id") == before

    failed = machine.succeed("systemctl --failed --no-legend --plain").strip()
    assert not failed, failed
  '';
}
