# A station on a PC of its own (an Intel NUC or like it): station.nix, the disk the stick makes (stick/install.py), the
# network card, and the machine's screen. No desktop, no remote login; nothing answers the network.
{ lib, pkgs, ... }:
{
  # UEFI only. A new system gets three starts to come up (boot-complete.target); then the one before it is started.
  boot.loader = {
    systemd-boot = { enable = true; editor = false; configurationLimit = 5; bootCounting.enable = true; };
    efi.canTouchEfiVariables = true;
    timeout = 1;
  };
  boot.kernelParams = [ "usbcore.autosuspend=-1" "fsck.repair=yes" "panic=30" "consoleblank=0" ];
  boot.consoleLogLevel = 3;
  hardware.enableAllHardware = true;                           # whichever PC the disk ends up in
  hardware.enableRedistributableFirmware = true;
  hardware.cpu.intel.updateMicrocode = pkgs.stdenv.hostPlatform.isx86_64;
  hardware.cpu.amd.updateMicrocode = pkgs.stdenv.hostPlatform.isx86_64;
  fileSystems."/" = { device = "/dev/disk/by-label/sizeup"; fsType = "ext4"; };
  fileSystems."/boot" = { device = "/dev/disk/by-label/SIZEUPBOOT"; fsType = "vfat"; options = [ "umask=0077" ]; };

  # Any wired card, an address from the network; a missing network holds nothing up. A fixed address or the network's own
  # time server is set on the screen (screen/netcheck.py) and stays on the disk.
  networking.hostName = "sizeup-station";
  networking.useNetworkd = true;
  networking.useDHCP = false;
  systemd.network.networks."50-wired" = { matchConfig.Name = "e*"; networkConfig.DHCP = "yes"; };
  systemd.network.wait-online = { anyInterface = true; timeout = 20; };
  services.resolved.settings.Resolve = { LLMNR = false; MulticastDNS = false; };
  services.chrony.extraConfig = "sourcedir /var/lib/sizeup-net";
  systemd.tmpfiles.rules = [ "d /var/lib/sizeup-net 0755 root root -" ];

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
