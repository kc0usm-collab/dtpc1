# DECtalk PC speech-dispatcher modules, one per firmware release.
#
# Build from the folder that build.sh makes (it holds a real copy of the
# add-on's _dtpc1 package, so this folder is self-contained):
#   nix build --impure --expr 'with import <nixpkgs> {}; callPackage ./package.nix {}'
{ lib, stdenvNoCC, python3, runtimeShell }:

stdenvNoCC.mkDerivation {
  pname = "dtpc1-speechd";
  version = "0.8.2";
  src = lib.cleanSource ./.;

  dontBuild = true;
  dontPatchELF = true;   # libunicorn finds its libatomic through $ORIGIN

  installPhase = ''
    runHook preInstall
    share=$out/share/dtpc1-speechd
    mkdir -p $share $out/libexec/speech-dispatcher-modules \
      $out/etc/speech-dispatcher/modules
    cp -r _dtpc1 $share/
    install -m644 sd_dtpc1 $share/sd_dtpc1
    cp modules/*.conf $out/etc/speech-dispatcher/modules/
    cp speechd-addmodule.txt $share/
    cat > $out/libexec/speech-dispatcher-modules/sd_dtpc1 <<EOF
    #!${runtimeShell}
    exec ${python3}/bin/python3 -I $share/sd_dtpc1 "\$@"
    EOF
    chmod 755 $out/libexec/speech-dispatcher-modules/sd_dtpc1
    runHook postInstall
  '';

  meta = {
    description = "DECtalk PC card emulation as speech-dispatcher output modules";
    platforms = [ "x86_64-linux" ];
  };
}
