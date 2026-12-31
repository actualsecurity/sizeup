# The programs a station runs beside sizeup, at the versions install-linux.sh pins (its header says why each one).
# Change a version in both files (tests/test_station_nixos.py compares them).
{ pkgs }:
let
  inherit (pkgs) lib;
in
rec {
  rtl-sdr = pkgs.rtl-sdr-blog.overrideAttrs (old: {
    version = "1.3.6";
    src = pkgs.fetchFromGitHub {
      owner = "rtlsdrblog";
      repo = "rtl-sdr-blog";
      rev = "240bd0e1e6d9f64361b6949047468958cd08aa31";
      hash = "sha256-EB/EDtX0P8N3BxuwSYpLW/dq4WekKKyrXT0A+PMGwlk=";
    };
    cmakeFlags = old.cmakeFlags ++ [ "-DDETACH_KERNEL_DRIVER=ON" ];
  });

  # 5.2.0 with our patch. nixpkgs' own patch (the build with a newer boost) stays; its wrapper goes: the supervisor
  # (sizeup/radio/trunkrecd.py) starts and watches the program itself.
  trunk-recorder =
    (pkgs.trunk-recorder.override {
      gnuradioPackages = pkgs.gnuradioPackages // {
        osmosdr = pkgs.gnuradioPackages.osmosdr.override { inherit rtl-sdr; };
      };
    }).overrideAttrs
      (old: {
        version = "5.2.0";
        src = pkgs.fetchFromGitHub {
          owner = "TrunkRecorder";
          repo = "trunk-recorder";
          rev = "7f9e21ecfa445e568371cef3153a07887c36b380";
          hash = "sha256-mKlyBnHTvy1Ywa0UNQqAqnGt3CFwx7COuJ8V2CzNT/M=";
        };
        patches = old.patches ++ [ ../trunk-recorder.patch ];
        postFixup = "";
      });

  readsb =
    (pkgs.readsb.override { inherit rtl-sdr; }).overrideAttrs
      (old: { makeFlags = old.makeFlags ++ [ "HAVE_BIASTEE=yes" ]; });

  # One build for every processor: ggml's code for each kind of CPU as libraries, the best one picked at the start
  # (install-linux.sh compiles for the machine it runs on instead).
  whisper = pkgs.stdenv.mkDerivation {
    pname = "whisper-server";
    version = "1.9.4";
    src = pkgs.fetchFromGitHub {
      owner = "ggml-org";
      repo = "whisper.cpp";
      rev = "927cfce34f31707e17f2bff35c349632fb9e2c3a";
      hash = "sha256-xAFPZnRF0U4o3H46h7q11YEn3mGt3eZk9xDtyOwIz6U=";
    };
    nativeBuildInputs = [ pkgs.cmake ];
    cmakeFlags = [
      "-DBUILD_SHARED_LIBS=ON"
      "-DGGML_NATIVE=OFF"
      "-DGGML_BACKEND_DL=ON"
      "-DGGML_CPU_ALL_VARIANTS=ON"
      "-DGGML_BACKEND_DIR=${placeholder "out"}/lib"
      "-DGGML_CCACHE=OFF"
      "-DWHISPER_BUILD_TESTS=OFF"
      "-DWHISPER_BUILD_EXAMPLES=ON"
      "-DWHISPER_BUILD_SERVER=ON"
      "-DWHISPER_SDL2=OFF"
      "-DWHISPER_CURL=OFF"
    ];
    meta.mainProgram = "whisper-server";
  };

  whisper-model = pkgs.fetchurl {
    name = "ggml-small.en-q5_1.bin";
    url = "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-small.en-q5_1.bin";
    sha256 = "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30";
  };
}
