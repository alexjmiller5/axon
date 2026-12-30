# Human steps nix cannot perform. Published to the host's `manual.steps` option
# when the consuming configuration declares one (a manual renderer); no-op otherwise.
{ config, lib, options, ... }:
let cfg = config.services.axon;
in
{
  config = lib.optionalAttrs (options ? manual.steps) {
    manual.steps = lib.mkIf cfg.enable {
      axon-credential = {
        title = "Axon hub credential";
        owner = "axon";
        desktop = true;
        body = ''
          Enroll the job's own Soma profile headless:
          `soma login --profile <profile> --name "Axon <host>" --start <state>`,
          approve the printed link, then `soma login --claim <state> --wait`.
          Store the token where `credentialCommand` reads it (for a login-Keychain
          lookup: from the desktop session, since SSH sessions cannot write the
          Keychain, pipe
          `add-generic-password -U -T /usr/bin/security -s <service> -a <account> -w <token>`
          into `security -i` on stdin). Then
          `launchctl kickstart -k gui/$(id -u)/${cfg.label}` and check
          `${cfg.stateDir}/axon.log` for a `watching` line without
          `hub` warnings. The profile must advertise the Axon
          task-creation policy before enabling persistent triggers.
        '';
        verify = lib.mkIf (cfg.credentialCommand != [ ]) "${lib.escapeShellArgs cfg.credentialCommand} >/dev/null";
        redo = "On a replacement Mac (enroll a new token, revoke the old one at <hub>/login/devices).";
      };
    };
  };
}
