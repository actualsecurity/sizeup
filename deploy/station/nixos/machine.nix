# A station on a PC of its own (an Intel NUC or like it): station.nix, the disk the stick makes (stick/install.py), the
# network cards, and the machine's screen. No desktop, no remote login; nothing answers the network.
{ lib, pkgs, ... }:
{
  # UEFI only. A new system gets three starts to prove itself: sizeup answers (good.py). Then the one before it is started.
  boot.loader = {
    systemd-boot = { enable = true; editor = false; configurationLimit = 5; bootCounting.enable = true; };
    efi.canTouchEfiVariables = true;
    timeout = 1;
  };
  boot.kernelParams = [ "usbcore.autosuspend=-1" "fsck.repair=yes" "panic=30" "boot.panic_on_fail" "consoleblank=0" ];
  boot.consoleLogLevel = 3;
  hardware.enableAllHardware = true;                           # whichever PC the disk ends up in
  hardware.enableRedistributableFirmware = true;
  hardware.cpu.intel.updateMicrocode = pkgs.stdenv.hostPlatform.isx86_64;
  hardware.cpu.amd.updateMicrocode = pkgs.stdenv.hostPlatform.isx86_64;
  fileSystems."/" = { device = "/dev/disk/by-label/sizeup"; fsType = "ext4"; };
  fileSystems."/boot" = { device = "/dev/disk/by-label/SIZEUPBOOT"; fsType = "vfat"; options = [ "umask=0077" "nofail" "x-systemd.device-timeout=30" ]; };
  # Nobody is there to type at an emergency shell: go on with what can be mounted, start again when the disk can't be.
  systemd.enableEmergencyMode = false;

  systemd.services.sizeup-good = {
    description = "sizeup station: does sizeup answer on this new system?";
    requiredBy = [ "boot-complete.target" ];
    before = [ "boot-complete.target" ];
    after = [ "sizeup-station.service" "boot.mount" ];
    path = [ pkgs.systemd ];
    restartIfChanged = false;                                  # asked once per start of the PC, never by an update's switch
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      TimeoutStartSec = "15min";
      ExecStart = "${pkgs.python3}/bin/python3 -I ${./good.py}";
    };
  };

  # Any wired card, an address from the network; a missing network holds nothing up. A fixed address (wired only), the
  # network's own time server or a Wi-Fi network is set on the screen (screen/netcheck.py) and stays on the disk.
  networking.hostName = "sizeup-station";
  networking.useNetworkd = true;
  networking.useDHCP = false;
  systemd.network.networks."50-wired" = { matchConfig.Name = "e*"; networkConfig = { DHCP = "yes"; Domains = "~."; }; };
  # The cable always goes first: Wi-Fi's routes count for less (a higher number), every name is asked over the cable while
  # it gives a DNS server ("~.", also in netcheck.py's fixed address), and Wi-Fi has no IPv6, which could be the only IPv6
  # way out beside a cable without it. Only iwd brings the card up.
  systemd.network.networks."60-wireless" = {
    matchConfig.Name = "wl*";
    linkConfig = { ActivationPolicy = "manual"; RequiredForOnline = "routable"; };
    networkConfig = { DHCP = "ipv4"; IPv6AcceptRA = false; };
    dhcpV4Config.RouteMetric = 2048;
  };
  systemd.network.wait-online = { anyInterface = true; timeout = 20; };

  # Wi-Fi: iwd only joins, networkd does the addresses. It keeps the kernel's own interface (never one of its own making,
  # under another name), and never lets it sleep.
  networking.wireless.iwd = {
    enable = true;
    settings = {
      General = { EnableNetworkConfiguration = false; Country = "US"; };
      DriverQuirks = { DefaultInterface = "?*"; PowerSaveDisable = "?*"; };
      Blacklist.MaximumTimeout = 300;          # (an access point that failed is left alone for up to a day otherwise)
    };
  };
  hardware.wirelessRegulatoryDatabase = true;
  # Off until a network is chosen: iwd starts only when one is saved, or while the screen looks for one (screen/wifi.py).
  systemd.services.iwd = {
    startLimitIntervalSec = 0;
    unitConfig = {
      ConditionPathExistsGlob = [ "|/var/lib/iwd/*.psk" "|/var/lib/iwd/*.open" ];
      ConditionPathExists = "|/run/sizeup-screen/wifi-looking";
    };
  };
  # A saved network that isn't joined for a while: iwd afresh (netcheck.py, rejoin).
  systemd.services.sizeup-wifi = {
    description = "sizeup station: Wi-Fi joined again when it was lost";
    unitConfig.ConditionPathExistsGlob = [ "|/var/lib/iwd/*.psk" "|/var/lib/iwd/*.open" ];
    environment.PATH = lib.mkForce "/run/current-system/sw/bin";
    serviceConfig = { Type = "oneshot"; ExecStart = "${pkgs.python3}/bin/python3 -I ${./screen}/netcheck.py rejoin"; };
  };
  systemd.timers.sizeup-wifi = {
    wantedBy = [ "timers.target" ];
    timerConfig = { OnBootSec = "5min"; OnUnitInactiveSec = "5min"; AccuracySec = "30s"; };
  };
  services.resolved.settings.Resolve = { LLMNR = false; MulticastDNS = false; };
  services.chrony.extraConfig = "sourcedir /var/lib/sizeup-net";
  systemd.tmpfiles.rules = [ "d /var/lib/sizeup-net 0755 root root -" "d /var/lib/iwd 0700 root root -" ];

  # The person at the machine: an account without a password (locked) until one is set on the screen.
  users.users.station = { isNormalUser = true; extraGroups = [ "wheel" ]; };
  services.logind.settings.Login = { IdleAction = "ignore"; HandleLidSwitch = "ignore"; HandleSuspendKey = "ignore"; };
  systemd.services."getty@tty1".enable = false;
  systemd.services."autovt@tty1".enable = false;
  systemd.services.sizeup-screen = {
    description = "sizeup station: the machine's own screen";
    after = [ "systemd-user-sessions.service" "sizeup-setup.service" ];
    conflicts = [ "getty@tty1.service" ];
    wantedBy = [ "multi-user.target" ];
    startLimitIntervalSec = 0;
    # (the setuid su and the station's own command: not from the store)
    environment = { TERM = "linux"; PATH = lib.mkForce "/run/wrappers/bin:/run/current-system/sw/bin"; };
    serviceConfig = {
      ExecStart = "${pkgs.python3}/bin/python3 -I ${./screen}/screen.py";
      StandardInput = "tty";
      StandardOutput = "tty";
      StandardError = "journal";
      TTYPath = "/dev/tty1";
      TTYReset = true;
      TTYVHangup = true;
      Restart = "always";
      RestartSec = 2;
    };
  };

  system.stateVersion = "26.11";
}
