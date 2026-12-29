# The USB stick: starts by itself, asks which disk to erase, puts the finished station on it (stick/install.py). The
# station is ON the stick: nothing is fetched or compiled, so it works without a network. No secrets, no login, no sshd
# (which is why this is not nixpkgs' own installer image).
{ modulesPath, lib, pkgs, station, build, note, ... }:
{
  imports = [ (modulesPath + "/installer/cd-dvd/iso-image.nix") ];

  isoImage = {
    makeEfiBootable = true;
    makeUsbBootable = true;
    storeContents = [ station ];
    squashfsCompression = "zstd -Xcompression-level 6";
    volumeID = "SIZEUP-STICK";
    appendToMenuLabel = " sizeup station";
  };
  image.baseName = lib.mkForce (if note == "" then "sizeup-station-stick" else "TEST-ONLY-stick");
  services.lvm.enable = false;                                 # an old system's volumes stay shut: its disk is to be erased
  boot.loader.timeout = lib.mkForce 1;
  boot.kernelParams = [ "consoleblank=0" ];
  boot.consoleLogLevel = 3;
  hardware.enableAllHardware = true;
  networking.hostName = "sizeup-stick";
  networking.useDHCP = false;                                  # it needs no network and uses none
  documentation.enable = false;
  users.mutableUsers = false;
  users.allowNoPasswordLogin = true;                           # nobody can log in: the installer is all there is
  systemd.services."getty@tty1".enable = false;
  systemd.services."autovt@".enable = false;

  systemd.services.sizeup-install = {
    description = "sizeup station: install on this computer";
    wantedBy = [ "multi-user.target" ];
    after = [ "systemd-udev-settle.service" "nix-daemon.socket" ];
    conflicts = [ "getty@tty1.service" ];
    path = [ pkgs.nixos-install pkgs.gptfdisk pkgs.dosfstools pkgs.e2fsprogs pkgs.util-linux pkgs.systemd pkgs.nix pkgs.bash ];
    environment.TERM = "linux";
    serviceConfig = {
      ExecStart = "${pkgs.python3}/bin/python3 -I ${./install.py} ${station} ${build} ${lib.escapeShellArg note}";
      StandardInput = "tty";
      StandardOutput = "tty";
      StandardError = "tty";
      TTYPath = "/dev/tty1";
      TTYReset = true;
      TTYVHangup = true;
      Restart = "on-failure";
      RestartSec = 15;
    };
  };
  system.stateVersion = "26.11";
}
