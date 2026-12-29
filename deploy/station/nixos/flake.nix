{
  description = "sizeup station: the whole machine as one build (NixOS), deploy/station/nixos/README.md";

  # The one input, pinned in flake.lock: every station runs exactly these versions.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs =
    { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];   # NUC, Raspberry Pi
      each = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      # What every station has. The commit it was built from is its version, as the hub compares it.
      nixosModules.station = {
        imports = [ ./station.nix ];
        sizeup.station.build = nixpkgs.lib.mkDefault (self.rev or self.dirtyRev or "unknown");
      };

      # The radio programs, speech-to-text and its model, one by one.
      packages = each (pkgs: import ./programs.nix { inherit pkgs; });

      # The station in a virtual machine: started, restarted, power cut, updated (test.nix).
      checks = each (pkgs: {
        station = import ./test.nix { inherit pkgs; station = self.nixosModules.station; };
      });
    };
}
