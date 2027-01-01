# Wi-Fi on a station's PC (machine.nix), chosen on its own screen. Two pretend radios (mac80211_hwsim): one is an access
# point with its own addresses, shut away in a network namespace; the other is the station's Wi-Fi card. Nothing on the
# air before a network is chosen, a wrong password, the right one, the cable out and in again, a restart, forgotten.
{ pkgs, station }:
let
  name = "Bay's Wi-Fi";                    # (an apostrophe: iwd writes such a name as =hex)
  password = "pretend-password-1";
  wrong = "pretend-password-2";
  file = "/var/lib/iwd/=42617927732057692d4669.psk";
  access = pkgs.writeText "hostapd.conf" ''
    interface=wlan0
    driver=nl80211
    ssid=${name}
    country_code=US
    hw_mode=g
    channel=6
    wpa=2
    wpa_key_mgmt=WPA-PSK
    rsn_pairwise=CCMP
    wpa_passphrase=${password}
  '';
  # the access point's radio, moved where the station sees nothing of it but what is on the air
  away = pkgs.writeShellScript "ap-away" ''
    set -eu
    ip netns add ap
    iw phy "$(cat /sys/class/net/wlan0/phy80211/name)" set netns name ap
    ip -n ap addr add 192.0.2.1/24 dev wlan0
    ip -n ap addr add 198.51.100.1/32 dev lo        # (an address further out)
    ip -n ap link set lo up
  '';
  emptyPage = pkgs.writeTextDir "index.html" "further out";
  inAp = more: {
    wantedBy = [ "multi-user.target" ];
    requires = [ "ap-away.service" ];
    after = [ "ap-away.service" ];
    serviceConfig = { NetworkNamespacePath = "/run/netns/ap"; Restart = "on-failure"; RestartSec = 1; } // more;
  };
in
pkgs.testers.runNixOSTest {
  name = "sizeup-station-wifi";
  nodes.machine = { lib, ... }: {
    imports = [ station ./machine.nix ];
    virtualisation = { memorySize = 4096; cores = 4; diskSize = 8192; vlans = [ ]; };
    boot.consoleLogLevel = lib.mkForce 3;                      # (the test's own tools set another)
    sizeup.station.build = "1111111111111111111111111111111111111111";
    boot.kernelModules = [ "mac80211_hwsim" ];
    environment.systemPackages = [ pkgs.curl pkgs.iw pkgs.tcpdump ];

    systemd.services.ap-away = {
      wantedBy = [ "multi-user.target" ];
      before = [ "iwd.service" "sizeup-screen.service" ];
      wants = [ "sys-subsystem-net-devices-wlan0.device" ];
      after = [ "sys-subsystem-net-devices-wlan0.device" ];
      path = [ pkgs.iproute2 pkgs.iw ];
      serviceConfig = { Type = "oneshot"; RemainAfterExit = true; ExecStart = away; };
    };
    systemd.services.ap = inAp { ExecStart = "${pkgs.hostapd}/bin/hostapd ${access}"; };
    systemd.services.ap-addresses = inAp {
      ExecStart = "${pkgs.dnsmasq}/bin/dnsmasq -k --no-resolv --no-hosts --address=/#/198.51.100.1 --user=root --interface=wlan0 --bind-dynamic"
        + " --dhcp-range=192.0.2.10,192.0.2.50,1h --dhcp-option=3,192.0.2.1 --dhcp-leasefile=/run/ap.leases";
    };
    systemd.services.ap-web = inAp { ExecStart = "${pkgs.python3}/bin/python3 -m http.server --directory ${emptyPage} 80"; };
  };

  testScript = ''
    NAME = "${name}"
    PASSWORD = "${password}"
    WRONG = "${wrong}"
    FILE = "${file}"

    def up():
        machine.wait_for_unit("multi-user.target")
        machine.wait_for_unit("ap.service")
        machine.wait_for_unit("sizeup-screen.service")
        machine.wait_until_succeeds("test -f /run/sizeup-screen/screen.txt", timeout=60)

    def see(words, timeout=180):
        machine.wait_until_tty_matches("1", words, timeout=timeout)

    def menu():
        machine.send_chars("n\n")
        see("Which\\?")

    def go_on():
        see("Press Enter to go on")
        machine.send_chars("\n")
        see("Network settings: type N")

    def join(password):
        menu()
        machine.send_chars("4\n")
        see("name of a hidden network")
        line = next(ln for ln in machine.get_tty_text("1").splitlines() if NAME in ln)
        assert line.rstrip().endswith("password"), line
        machine.send_chars(line.split()[0] + "\n")
        see("Password \\(typing stays hidden")
        machine.send_chars(password + "\n")
        see("Trying it")
        assert password not in machine.get_tty_text("1"), "the password is on the screen"

    def defaults():
        return machine.succeed("ip -4 route show default").splitlines()

    with subtest("nothing on the air before a network is chosen"):
        up()
        machine.fail("systemctl is-active iwd.service")
        machine.fail("ip link show wlan1 | grep -q '[<,]UP[,>]'")
        mac = machine.succeed("cat /sys/class/net/wlan1/address").strip()
        machine.succeed("ip link set hwsim0 up")
        machine.execute("timeout 30 tcpdump -i hwsim0 -w /tmp/air.pcap")
        # (the access point's beacons show that the capture hears the air)
        machine.succeed("test \"$(tcpdump -r /tmp/air.pcap | wc -l)\" -gt 0")
        machine.succeed(f"test \"$(tcpdump -r /tmp/air.pcap 'wlan addr2 {mac}' | wc -l)\" = 0")
        assert "type N for Wi-Fi" not in machine.succeed("cat /run/sizeup-screen/screen.txt")    # (the cable is in)

    with subtest("a wrong password is said, and nothing is kept"):
        join(WRONG)
        see("check the password. Put back as before")
        machine.succeed("test -z \"$(find /var/lib/iwd -type f)\"")
        machine.fail("systemctl is-active iwd.service")
        go_on()

    with subtest("the right one is kept, in one file only root reads"):
        join(PASSWORD)
        see("Kept, but the hub", timeout=240)      # (there is no hub here, and no saved network it would replace)
        machine.succeed(f"test \"$(stat -c '%U %a' \"{FILE}\")\" = 'root 600'")
        machine.succeed("test \"$(stat -c '%U %a' /var/lib/iwd)\" = 'root 700'")
        machine.succeed("systemctl is-active iwd.service")
        go_on()
        machine.succeed("iw reg get | grep -q 'country US'")
        machine.succeed("iw dev wlan1 get power_save | grep -q 'Power save: off'")

    with subtest("a network without the hub does not replace a saved one"):
        join(PASSWORD)
        see("To use it anyway", timeout=240)
        machine.succeed(f"test -f \"{FILE}\"")
        machine.succeed("test \"$(find /var/lib/iwd -name '*.before' | wc -l)\" = 0")
        go_on()

    with subtest("the password is nowhere else"):
        for p in (PASSWORD, WRONG):
            machine.fail(f"journalctl -b -o cat | grep -F -e '{p}'")
            machine.fail(f"cat /run/sizeup-screen/screen.txt | grep -F -e '{p}'")
        found = machine.succeed(f"grep -rlF -D skip -e '{PASSWORD}' /var/lib /etc /run /tmp 2>/dev/null || true").split("\n")
        assert [f for f in found if f] == [FILE], found

    with subtest("the cable goes first, Wi-Fi takes over when it is out, and back"):
        machine.wait_until_succeeds("ip -4 route show default | grep -q 'dev wlan1 .*metric 2048'", timeout=60)
        assert "dev eth0" in defaults()[0], defaults()
        machine.wait_until_succeeds("resolvectl --interface=wlan1 -4 query further.example.org | grep -q 198.51.100.1", timeout=60)
        machine.succeed("curl -sS -m 10 --interface wlan1 http://198.51.100.1/ | grep -q 'further out'")
        # names are asked over the cable alone (its DNS has no answer here: none is right, Wi-Fi's would be wrong)
        machine.fail("timeout 30 resolvectl -4 query other.example.org | grep -q 198.51.100.1")
        machine.succeed("test -z \"$(ip -6 addr show dev wlan1 scope global)\"")
        machine.send_monitor_command("set_link user.0 off")
        machine.wait_until_succeeds("test \"$(ip -4 route show default | grep -c .)\" = 1", timeout=60)
        assert "dev wlan1" in defaults()[0], defaults()
        machine.succeed("ping -c 1 -W 5 192.0.2.1")
        machine.wait_until_succeeds("resolvectl -4 query third.example.org | grep -q 198.51.100.1", timeout=60)
        said = machine.succeed("python3 -I ${./screen}/netcheck.py status")
        assert "No network" not in said and "No address" not in said, said
        machine.send_monitor_command("set_link user.0 on")
        machine.wait_until_succeeds("ip -4 route show default | head -1 | grep -q 'dev eth0'", timeout=60)

    with subtest("the access point goes and comes back"):
        machine.succeed("systemctl stop ap.service")
        machine.wait_until_fails("ip -4 addr show wlan1 | grep -q 'inet 192.0.2'", timeout=120)
        machine.succeed("systemctl start ap.service")
        machine.wait_until_succeeds("ip -4 addr show wlan1 | grep -q 'inet 192.0.2'", timeout=240)

    with subtest("not joined at two looks: iwd starts afresh"):
        machine.succeed("systemctl stop sizeup-wifi.timer; rm -f /run/sizeup-screen/wifi-away")
        machine.succeed("systemctl stop ap.service")
        machine.wait_until_fails("ip -4 addr show wlan1 | grep -q 'inet 192.0.2'", timeout=120)
        before = machine.succeed("systemctl show -P MainPID iwd.service")
        machine.succeed("systemctl start sizeup-wifi.service")
        assert machine.succeed("systemctl show -P MainPID iwd.service") == before
        machine.succeed("systemctl start sizeup-wifi.service")
        assert machine.succeed("systemctl show -P MainPID iwd.service") != before
        machine.succeed("systemctl start ap.service")
        machine.wait_until_succeeds("ip -4 addr show wlan1 | grep -q 'inet 192.0.2'", timeout=240)
        machine.succeed("systemctl start sizeup-wifi.service")
        machine.succeed("test ! -e /run/sizeup-screen/wifi-away")

    with subtest("it is joined again after a restart"):
        machine.shutdown()
        machine.start()
        up()
        machine.wait_for_unit("iwd.service")
        machine.wait_until_succeeds("ip -4 addr show wlan1 | grep -q 'inet 192.0.2'", timeout=120)

    with subtest("forgotten: off again"):
        menu()
        machine.send_chars("5\n")
        see("Wi-Fi forgotten")
        go_on()
        machine.succeed("test -z \"$(find /var/lib/iwd -type f)\"")
        machine.fail("systemctl is-active iwd.service")
        machine.wait_until_fails("ip -4 addr show wlan1 | grep -q inet", timeout=30)
  '';
}
