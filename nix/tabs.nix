# home-manager module: settings for Axon's tab commands (deliver, waiting,
# rex-hook), read from ~/.config/axon/tabs.json. On a Mac without the Axon
# daemon, `standalone` also installs the command and closes waiting tabs.
# `helpers` installs the Rex tab helpers and agent hooks on any Mac.
self:
{ config, lib, pkgs, ... }:

let
  cfg = config.programs.axon-tabs;
  # One wrapper per command: the package's other programs belong to other modules.
  wrap = name: pkgs.writeShellScriptBin name ''exec ${lib.getExe' cfg.package name} "$@"'';
in
{
  options.programs.axon-tabs = {
    enable = lib.mkEnableOption "settings for Axon's conversation tabs";
    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "axon.packages.\${system}.default";
    };
    settings = lib.mkOption {
      type = lib.types.attrsOf (lib.types.oneOf [ lib.types.str lib.types.number (lib.types.listOf lib.types.str) ]);
      default = { };
      example = { rex_reopen_session = "Agents"; claude_command = [ "claude" ]; close_after = 900; };
      description = ''
        rex_reopen_session (Rex session a closed conversation reopens in),
        claude_command (how Claude is started), rex_review_session and
        rex_wait_session (where waiting tabs park), close_after (seconds a
        waiting Claude tab stays open; 0 never closes).
      '';
    };
    standalone = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "This Mac runs no Axon daemon: install `axon` and close waiting tabs from a launchd job.";
    };
    helpers = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        Install `rex-tab-title`, `rex-close` and the agent hooks
        `axon-rex-session-start` and `axon-rex-title-stop`, and title Rex tabs
        after the running command in interactive zsh.
      '';
    };
    piExtension = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
      default = "${cfg.package}/share/axon/pi/axon.ts";
      defaultText = lib.literalExpression ''"''${cfg.package}/share/axon/pi/axon.ts"'';
      description = "Path of the Pi extension, for the module that links Pi's extensions.";
    };
    path = lib.mkOption {
      type = lib.types.str;
      default = "/etc/profiles/per-user/${config.home.username}/bin:/run/current-system/sw/bin:/usr/bin:/bin";
      description = "PATH of the standalone job; must contain rex.";
    };
    label = lib.mkOption {
      type = lib.types.str;
      default = "com.alexmiller.axon.tabs";
      description = "launchd Label of the standalone job.";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    { xdg.configFile."axon/tabs.json".text = builtins.toJSON cfg.settings; }
    (lib.mkIf cfg.helpers {
      home.packages = map wrap [ "rex-tab-title" "rex-close" "axon-rex-session-start" "axon-rex-title-stop" ];
      programs.zsh.initContent = "source ${cfg.package}/share/axon/rex-title.zsh";
    })
    (lib.mkIf cfg.standalone {
      home.packages = [ (wrap "axon") ];
      launchd.agents.axon-tabs = {
        enable = true;
        config = {
          Label = cfg.label;
          ProgramArguments = [ (lib.getExe' cfg.package "axon") "sweep" ];
          StartInterval = 60;
          EnvironmentVariables.PATH = cfg.path;
          StandardErrorPath = "${config.home.homeDirectory}/Library/Logs/axon-tabs.log";
        };
      };
    })
  ]);
}
