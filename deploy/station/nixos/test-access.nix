# ONLY for GitHub's virtual machine, never on a stick for a station: a root shell on the serial port, and the hub's name
# pointed at the machine itself (no request reaches the hub).
{
  systemd.services."serial-getty@ttyS0" = {
    enable = true;
    wantedBy = [ "getty.target" ];
    overrideStrategy = "asDropin";
    serviceConfig.ExecStart = [ "" "/run/current-system/sw/bin/agetty --autologin root --keep-baud 115200,57600,38400,9600 - vt100" ];
  };
  networking.hosts."127.0.0.1" = [ "sizeup.actualsecurity.org" ];
}
