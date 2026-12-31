# The Rex tab helpers, agent hooks, zsh tab titler and Pi extension: plain
# scripts beside the Python package, joined into the default package.
{ lib, python3, stdenvNoCC, makeWrapper }:

stdenvNoCC.mkDerivation {
  pname = "axon-rex-helpers";
  version = "0";
  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [ ../scripts ../pi/axon.ts ];
  };
  nativeBuildInputs = [ makeWrapper ];
  installPhase = ''
    runHook preInstall
    share=$out/share/axon
    mkdir -p $out/bin $share/pi
    cp scripts/rex-tab-title.py scripts/rex-close.py scripts/rex-title.zsh $share/
    cp pi/axon.ts $share/pi/
    makeWrapper ${lib.getExe python3} $out/bin/rex-tab-title --add-flags $share/rex-tab-title.py
    makeWrapper ${lib.getExe python3} $out/bin/rex-close --add-flags $share/rex-close.py
    # Claude and Codex hooks: axon-rex-session-start <agent>, axon-rex-title-stop [prompt]
    install -m755 scripts/rex-session-start.sh $out/bin/axon-rex-session-start
    install -m755 scripts/rex-title-stop.sh $out/bin/axon-rex-title-stop
    substituteInPlace $out/bin/axon-rex-title-stop --replace-fail 'exec python3' 'exec ${lib.getExe python3}'
    runHook postInstall
  '';
  meta.platforms = lib.platforms.unix;
}
