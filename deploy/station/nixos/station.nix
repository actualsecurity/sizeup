# A sizeup station as a NixOS module: the programs (programs.nix), sizeup itself, and the same services as
# deploy/station/systemd/ (their files are read here, with the places of the programs filled in: one source for both).
#
# What survives everything, on the disk and never in a build: /etc/sizeup (config.toml, station.env: the token) and
# /var/lib/sizeup (recordings, databases, the queue for the hub). Builds are public: nothing secret may get in one.
#
# A service restarts at an update only when its own text changed. The text names each program's exact build, so a change
# to sizeup alone restarts sizeup and leaves trunk-recorder (P25) and whisper running.
{ config, lib, pkgs, ... }:
let
  cfg = config.sizeup.station;
  root = ../../..;
  programs = import ./programs.nix { inherit pkgs; };
  python = pkgs.python3;                                       # the standard library only: the small daemons
  sizeupPython = python.withPackages (p: [ p.numpy ]);         # pyproject.toml's dependencies

  # sizeup itself, laid out like a release of install-linux.sh: the repo, venv/bin/python, BUILD.
  # Without what no station runs (autoupdate.py NOT_RUNTIME; tests/test_station_nixos.py compares the two): a change there
  # leaves the system the same, and nothing is restarted for it.
  notHere = [ "docs" "tests" ".github" "api" "config.example.toml" "deploy/hub" "deploy/aws" "deploy/station/nixos" "Dockerfile" ".dockerignore" ".gitignore" ];
  source = builtins.path {
    path = root;
    name = "sizeup-source";
    filter = path: _: !(lib.elem (lib.removePrefix "${toString root}/" (toString path)) notHere);
  };
  release = pkgs.runCommand "sizeup" { } ''
    cp -r --no-preserve=mode ${source} $out
    mkdir -p $out/venv/bin
    ln -s ${sizeupPython}/bin/python $out/venv/bin/python
    ln -s ${pkgs.python3.withPackages (p: [ p.pip p.setuptools p.wheel ])}/bin/python3 $out/venv/bin/build-python    # (update.py: the adapter)
    echo cp${lib.replaceStrings [ "." ] [ "" ] pkgs.python3.pythonVersion} > $out/PYTHON
    echo ${lib.escapeShellArg cfg.build} > $out/BUILD
    ${python}/bin/python3 -I -S -m compileall -q $out/sizeup
  '';

  # A file of the repo as a build of its own: it changes only when that file does.
  file = path: builtins.path { path = root + "/${path}"; name = baseNameOf path; };
  script = name: path: from: to:
    pkgs.writeTextFile { inherit name; executable = true; text = lib.replaceStrings from to (builtins.readFile (root + "/${path}")); };

  # The updater: today's rules (autoupdate.py) and what is different here (update.py), side by side in one directory.
  updater = pkgs.runCommand "sizeup-updater" { } ''
    mkdir $out
    cp ${file "sizeup/cloud/autoupdate.py"} $out/autoupdate.py
    cp ${./update.py} $out/update.py
  '';

  lib-dir = {
    "autoupdate.py" = "${updater}/update.py";
    # (the one station with the private adapter has it beside the system: update.py)
    "start-station" = script "start-station" "deploy/station/start-station"
      [ "/opt/sizeup/current" "export SIZEUP_BUILD PYTHONPATH=\"$rel\"" ]
      [ "${release}" (lib.concatStringsSep "\n" [
        "adapter=$(readlink -e \"/opt/sizeup/adapter-for/$(basename \"$rel\")\" || true)"
        "[ -z \"$adapter\" ] || export SIZEUP_ADAPTER_FILE=\"$adapter/ADAPTER.json\""
        "export SIZEUP_BUILD PYTHONPATH=\"$rel\${adapter:+:$adapter}\""
      ]) ];
    "start-whisper" = script "start-whisper" "deploy/station/start-whisper" [ ] [ ];
    "health-check" = script "health-check" "deploy/station/health-check.sh" [ ] [ ];
    "adsbd.py" = file "sizeup/radio/adsbd.py";
    "aisd.py" = file "sizeup/radio/aisd.py";
    "trunkrecd.py" = file "sizeup/radio/trunkrecd.py";
    "logread.py" = file "sizeup/cloud/logread.py";
  };
  command = pkgs.writeTextFile {
    name = "sizeup-station";
    destination = "/bin/sizeup-station";
    executable = true;
    text = builtins.readFile (root + "/deploy/station/sizeup-station");
  };

  path = lib.makeBinPath (
    [ programs.rtl-sdr programs.trunk-recorder programs.readsb programs.whisper python config.systemd.package ]
    ++ (with pkgs; [ bash chrony coreutils curl ffmpeg-headless findutils gawk git gnugrep gnused iproute2 procps usbutils util-linux ])
  );

  # Where the service files look (install-linux.sh's layout), and where it is here.
  places = {
    "/usr/bin/python3" = "${python}/bin/python3";
    "/opt/sizeup/rtl-sdr" = "${programs.rtl-sdr}";
    "/opt/sizeup/trunk-recorder" = "${programs.trunk-recorder}";
    "/opt/sizeup/current" = "${release}";
  } // lib.mapAttrs' (name: to: lib.nameValuePair "/usr/local/lib/sizeup/${name}" "${to}") lib-dir;

  # unit NAME WANTED-BY MORE: deploy/station/systemd/NAME here. MORE: lines for [Unit], such as what else restarts it.
  unit = name: wantedBy: more: {
    inherit wantedBy;
    text =
      let
        own = builtins.readFile (root + "/deploy/station/systemd/${name}");
        here = lib.replaceStrings (lib.attrNames places) (lib.attrValues places) own;
        lines = lib.filter (l: !(lib.hasPrefix "Environment=PATH=" l || lib.hasPrefix "Documentation=" l)) (lib.splitString "\n" here);
      in
      lib.replaceStrings [ "[Unit]\n" "[Service]\n" ] [ "[Unit]\n${more}" "[Service]\nEnvironment=PATH=${path}\n" ]
        (lib.concatStringsSep "\n" lines);
  };
  # (Wants, not Requires: when something there fails, on a full disk say, the radios still start)
  afterSetup = "Wants=sizeup-setup.service\nAfter=sizeup-setup.service\n";
in
{
  options.sizeup.station.build = lib.mkOption {
    type = lib.types.str;
    description = "The commit this station is built from: its version, as the hub compares it.";
  };

  config = {
    systemd.units = {
      # (the adapter's credentials, on the station that has it: files for this service only, from /etc/credstore)
      "sizeup-station.service" = let u = unit "sizeup-station.service" [ "multi-user.target" ] afterSetup; in
        u // { text = lib.replaceStrings [ "[Service]\n" ] [ "[Service]\nImportCredential=sizeup-adapter.*\nEnvironment=SIZEUP_BUILDS_PASS=1\n" ] u.text; };
      "sizeup-stt-encode.service" = unit "sizeup-stt-encode.service" [ "sizeup-station.service" ] "";
      "sizeup-trunk-recorder.service" = unit "sizeup-trunk-recorder.service" [ "multi-user.target" ] "After=sizeup-setup.service\n";
      "sizeup-whisper.service" = unit "sizeup-whisper.service" [ "multi-user.target" ]
        "After=sizeup-setup.service\nX-Restart-Triggers=${programs.whisper} ${programs.whisper-model}\n";
      "sizeup-adsb.service" = unit "sizeup-adsb.service" [ "multi-user.target" ]
        "After=sizeup-setup.service\nX-Restart-Triggers=${programs.readsb}\n";
      "sizeup-ais.service" = unit "sizeup-ais.service" [ "multi-user.target" ] "After=sizeup-setup.service\n";
      "sizeup-logread.service" = unit "sizeup-logread.service" [ "multi-user.target" ] "";
      "sizeup-health.service" = unit "sizeup-health.service" [ ] "";
      "sizeup-health.timer" = unit "sizeup-health.timer" [ "timers.target" ] "";
    };

    # The station's own files, before its services start: links where sizeup looks for its programs, a config where there
    # is none, trunk-recorder's directory from this build (setup.py). What fails is tried again every minute.
    systemd.services.sizeup-setup = {
      description = "sizeup station: its directories, config and links";
      after = [ "local-fs.target" "systemd-tmpfiles-setup.service" ];
      before = [ "sizeup-station.service" "sizeup-trunk-recorder.service" "sizeup-whisper.service" "sizeup-adsb.service" "sizeup-ais.service" ];
      wantedBy = [ "multi-user.target" ];
      startLimitIntervalSec = 0;
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        Restart = "on-failure";
        RestartSec = 60;
        ExecStart =
          "${python}/bin/python3 -I ${./setup.py} system ${release} rtl-sdr=${programs.rtl-sdr} trunk-recorder=${programs.trunk-recorder} readsb=${programs.readsb} whisper=${programs.whisper} current=${release} models/whisper.bin=${programs.whisper-model}";
      };
    };

    # Updates: update.py. Never restarted or stopped by the switch it is making itself.
    systemd.services.sizeup-update = {
      description = "sizeup station: follow the hub's build (updates)";
      after = [ "network-online.target" "sizeup-station.service" ];
      wants = [ "network-online.target" ];
      restartIfChanged = false;
      unitConfig.X-StopOnRemoval = false;
      path = [ config.nix.package config.systemd.package pkgs.coreutils pkgs.git pkgs.openssh pkgs.gnutar pkgs.util-linux pkgs.openssl ];
      environment.HOME = "/root";
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${python}/bin/python3 -I ${updater}/update.py run";
        TimeoutStartSec = "4h";
        Nice = 10;                                             # the radios come first
        CPUWeight = 20;
        IOWeight = 20;
      };
    };
    systemd.paths.sizeup-update = { wantedBy = [ "paths.target" ]; pathConfig.PathChanged = "/run/sizeup/update-wanted"; };
    # (after a start with another kernel it decides within 8 min, before good.py restarts the PC: the adapter may be to blame)
    systemd.timers.sizeup-update = {
      wantedBy = [ "timers.target" ];
      timerConfig = { OnBootSec = "4min"; OnUnitInactiveSec = "15min"; AccuracySec = "1min"; };
    };
    system.switch.enable = lib.mkForce true;                   # how update.py changes systems (left out of test machines)
    nix.settings.allowed-users = [ "root" ];                   # nothing else here installs anything
    environment.etc."sizeup-build".text = cfg.build + "\n";
    environment.etc."sizeup-release".source = release;
    environment.etc."sizeup-builds.json".source = ./builds.json;

    systemd.tmpfiles.rules = [
      "d /etc/sizeup 0750 root sizeup -"
      "d /opt/sizeup 0755 root root -"
      "d /opt/sizeup/models 0755 root root -"
      "L+ /usr/local/lib/sizeup - - - - ${pkgs.linkFarm "sizeup-lib" lib-dir}"       # (for the sizeup-station command)
      "d /var/lib/sizeup 0750 sizeup sizeup -"
      "d /var/lib/sizeup-logs 2770 sizeup-logs sizeup -"
    ];

    users.users.sizeup = {
      isSystemUser = true;
      group = "sizeup";
      extraGroups = [ "plugdev" ];
      home = "/var/lib/sizeup";
      description = "sizeup station";
    };
    users.users.sizeup-logs = {
      isSystemUser = true;
      group = "sizeup-logs";
      extraGroups = [ "systemd-journal" ];
      description = "sizeup station journal reader";
    };
    users.groups = { sizeup = { }; sizeup-logs = { }; plugdev = { }; };

    environment.systemPackages = [ command python programs.rtl-sdr pkgs.usbutils pkgs.curl pkgs.git ];
    environment.etc."systemd/journald.conf.d/sizeup.conf".source = root + "/deploy/station/systemd/journald-sizeup.conf";

    # The dongles: for the sizeup user, not for the TV drivers, and no limit on their USB memory (#269).
    services.udev.extraRules = ''
      SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2838", ENV{ID_SOFTWARE_RADIO}="1", MODE="0660", GROUP="plugdev"
      SUBSYSTEM=="usb", ATTRS{idVendor}=="0bda", ATTRS{idProduct}=="2832", ENV{ID_SOFTWARE_RADIO}="1", MODE="0660", GROUP="plugdev"
    '';
    boot.blacklistedKernelModules = [ "dvb_usb_rtl28xxu" "rtl2832" "rtl2830" "rtl2832_sdr" ];
    boot.kernelParams = [ "usbcore.usbfs_memory_mb=0" ];

    # Stations match copies of one transmission by time (#1071).
    services.chrony.enable = true;
    time.timeZone = lib.mkDefault "America/New_York";

    # Nobody sits at it: never asleep, and restarted by the hardware when the system hangs.
    systemd.targets = lib.genAttrs [ "sleep" "suspend" "hibernate" "hybrid-sleep" ] (_: { enable = false; });
    systemd.settings.Manager.RuntimeWatchdogSec = "60s";
    # A kernel that locks up panics, and a panic restarts the PC (machine.nix: panic=30). What the kernel said is kept over
    # the restart by systemd-pstore (on by itself), where the PC can keep it (UEFI). Not one oops: a dongle that crashes its
    # driver each time it is found would restart the PC for ever. Nor one program that hangs on a broken dongle: the other
    # radios go on, and the kernel's line about it reaches the hub.
    boot.kernel.sysctl = {
      "kernel.panic_on_oops" = 0;
      "kernel.softlockup_panic" = 1;
      "kernel.hardlockup_panic" = 1;
    };

    # How the last run ended, said at every start (alive.py).
    systemd.services.sizeup-alive = {
      description = "sizeup station: how the last run ended, and a sign of life every minute";
      after = [ "local-fs.target" "systemd-pstore.service" ];
      wantedBy = [ "multi-user.target" ];
      path = [ config.systemd.package ];
      serviceConfig = {
        ExecStart = "${python}/bin/python3 -I ${./alive.py}";
        KillMode = "mixed";        # the stop signal to it alone, not to the systemctl it then asks
        SyslogIdentifier = "sizeup-alive";
        StateDirectory = "sizeup-boot";
        Restart = "always";
        RestartSec = 60;
        ProtectSystem = "strict";
        PrivateNetwork = true;
      };
    };

    # A wired card that lost its address or gateway (netheal.py).
    systemd.services.sizeup-network = lib.mkIf config.networking.useNetworkd {
      description = "sizeup station: sets up a wired card afresh when it lost its address or gateway";
      after = [ "systemd-networkd.service" ];
      wantedBy = [ "multi-user.target" ];
      path = [ config.systemd.package pkgs.iproute2 ];
      startLimitIntervalSec = 0;
      serviceConfig = {
        ExecStart = "${python}/bin/python3 -I ${./netheal.py}";
        SyslogIdentifier = "sizeup-network";
        Restart = "always";
        RestartSec = 30;
        ProtectSystem = "strict";
        ProtectHome = true;
      };
    };
    networking.firewall.enable = true;                         # nothing comes in: a station only calls out
    documentation.enable = false;
  };
}
