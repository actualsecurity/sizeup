{
  description = "sizeup station: the whole machine as one build (NixOS), deploy/station/nixos/README.md";

  # The one input, pinned in flake.lock: every station runs exactly these versions.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs =
    { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];   # NUC, Raspberry Pi
      pc = more: nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = [ self.nixosModules.station ./machine.nix ] ++ more;
      };
      stick = note: more: (nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = [ ./stick/stick.nix ];
        specialArgs = {
          station = (pc more).config.system.build.toplevel;
          build = self.rev or self.dirtyRev or "unknown";
          inherit note;
        };
      }).config.system.build.isoImage;
      each = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      # What every station has. The commit it was built from is its version, as the hub compares it.
      nixosModules.station = {
        imports = [ ./station.nix ];
        sizeup.station.build = nixpkgs.lib.mkDefault (self.rev or self.dirtyRev or "unknown");
      };

      # The radio programs, speech-to-text and its model, one by one; and for a PC the USB stick that installs it all.
      # stick-for-tests: the same with a root shell on the serial port (test-access.nix), only for GitHub's virtual machine.
      packages = nixpkgs.lib.recursiveUpdate (each (pkgs: import ./programs.nix { inherit pkgs; })) {
        x86_64-linux = {
          stick = stick "" [ ];
          stick-for-tests = stick "TEST ONLY: not for a station, anybody can get in" [
            ./test-access.nix
            { environment.etc."sizeup-test-broken".source = (pc [ ./test-access.nix ./test-broken.nix ]).config.system.build.toplevel; }
          ];
        };
      };

      # The same for two commits that change nothing a station runs: its system, without the commit's name in it (update.py).
      runs.x86_64-linux = builtins.hashString "sha256" (builtins.unsafeDiscardStringContext
        (pc [{ sizeup.station.build = nixpkgs.lib.mkForce "any"; }]).config.system.build.toplevel.drvPath);

      # A station on a PC, as the stick installs it.
      nixosConfigurations.pc = pc [ ];

      # The station in a virtual machine: started, restarted, power cut, updated (test.nix), and Wi-Fi (test-wifi.nix).
      checks = each (pkgs: {
        station = import ./test.nix { inherit pkgs; station = self.nixosModules.station; };
        updates = import ./test-updates.nix { inherit pkgs; station = self.nixosModules.station; };
        wifi = import ./test-wifi.nix { inherit pkgs; station = self.nixosModules.station; };
      });
    };
}
