# ONLY for GitHub's virtual machine: a system on which sizeup never starts. The station must go back from it by itself.
{ lib, ... }:
{
  systemd.units."sizeup-station.service".text = lib.mkForce "[Service]\nExecStart=/run/current-system/sw/bin/false\n";
  systemd.services.sizeup-good.environment.SIZEUP_GOOD_WAIT_S = "30";
}
