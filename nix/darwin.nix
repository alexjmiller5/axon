# nix-darwin module: Axon as a kept-alive launchd USER agent
# (`axon watch`) holding an outbound long poll on a Soma hub
# subscription over tasks.dispatch. Each Requested task becomes an agent session
# in a new pane of the user's Rex server. Nothing reaches into this machine.
#
# Options are generic; a consumer's config supplies the hub URL, its
# subscription and how to read the job's own credential.
#
# Runs in the login session (gui/<uid>) so credentialCommand can read the login
# Keychain (ssh-descended shells cannot) and rex reaches the user's server.
self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.axon;
  exe = lib.getExe' cfg.package "axon";
  optional = name: value: lib.optionalAttrs (value != null) { ${name} = value; };

  triggerFile = pkgs.writeText "axon-triggers.json" (builtins.toJSON (
    lib.mapAttrs (_: rule: {
      inherit (rule) source;
      task_template = rule.taskTemplate;
      close_after_seconds = rule.closeAfterSeconds;
    }) cfg.triggers
  ));

  environment = {
    HOME = "/Users/${cfg.user}";
    PATH = cfg.path;
    AXON_HUB_URL = cfg.hubUrl;
    AXON_SUBSCRIPTION_ID = cfg.subscriptionId;
    AXON_STATE_DIR = cfg.stateDir;
    AXON_RUNTIME = cfg.runtime;
    AXON_CWD = cfg.cwd;
    AXON_PROMPT_FILE = cfg.promptFile;
    AXON_DUE_TASKS_ENABLED = lib.boolToString cfg.dueTasks.enable;
    AXON_LOCATION_STREAM = cfg.dueTasks.locationStream;
    AXON_DAY_START_MINUTES = toString cfg.dayStartMinutes;
  }
  // lib.optionalAttrs (cfg.credentialCommand != [ ]) {
    AXON_TOKEN_COMMAND = builtins.toJSON cfg.credentialCommand;
  }
  // lib.optionalAttrs (cfg.failureNotificationCommand != [ ]) {
    AXON_FAILURE_NOTIFICATION_COMMAND = builtins.toJSON cfg.failureNotificationCommand;
  }
  // lib.optionalAttrs (cfg.replicaSyncCommand != [ ]) {
    AXON_REPLICA_SYNC_COMMAND = builtins.toJSON cfg.replicaSyncCommand;
  }
  // lib.optionalAttrs (cfg.healthcheckUrlCommand != [ ]) {
    AXON_HEALTHCHECK_URL_COMMAND = builtins.toJSON cfg.healthcheckUrlCommand;
  }
  // lib.optionalAttrs (cfg.triggers != { }) { AXON_TRIGGER_FILE = toString triggerFile; }
  // optional "AXON_DUE_TASKS_SINCE" cfg.dueTasks.since
  // optional "AXON_TIME_ZONE" cfg.timeZone
  // {
    AXON_REX_SOCKET = cfg.rex.socket;
    AXON_REX_CODEX_SOCKET = cfg.rex.codexSocket;
    AXON_REX_SESSION = cfg.rex.session;
    AXON_REX_CREATE_SESSION = if cfg.rex.createSession then "true" else "false";
  }
  // optional "AXON_DEFAULT_AGENT" cfg.defaultAgent
  // optional "AXON_FALLBACK_AGENT" cfg.fallbackAgent
  // lib.optionalAttrs (cfg.agents != null) {
    AXON_AGENTS = builtins.toJSON (
      lib.mapAttrs (_: a: lib.filterAttrs (_: v: v != null) a) cfg.agents
    );
  }
  // lib.optionalAttrs (cfg.piCommand != null) { AXON_PI_COMMAND = builtins.toJSON cfg.piCommand; }
  // lib.optionalAttrs (cfg.minQuotaPercent != null) {
    AXON_MIN_QUOTA_PERCENT = toString cfg.minQuotaPercent;
  };

  # The CLI with this machine's settings, so `axon prompt` and `once`
  # in a shell see the same configuration as the daemon.
  wrapper = pkgs.writeShellScriptBin "axon" ''
    ${lib.concatStrings (lib.mapAttrsToList (k: v: "export ${k}=${lib.escapeShellArg v}\n") (removeAttrs environment [ "HOME" "PATH" ]))}
    exec ${exe} "$@"
  '';

  agentType = lib.types.submodule {
    options = {
      kind = lib.mkOption {
        type = lib.types.enum [ "claude" "codex" ];
        description = "Agent kind.";
      };
      model = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Model id passed as --model (null: the agent's own default).";
      };
      effort = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Reasoning effort (claude --effort, codex model_reasoning_effort).";
      };
    };
  };
in
{
  imports = [ ./manual-steps.nix ];
  options.services.axon = {
    enable = lib.mkEnableOption "opening an agent session in Rex for each Soma task marked dispatch Requested";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      description = "The installed job package.";
    };

    user = lib.mkOption {
      type = lib.types.str;
      description = "Login user whose session runs the agent, its Rex server and the agents.";
      example = "local-user";
    };

    hubUrl = lib.mkOption {
      type = lib.types.str;
      description = "HTTPS origin of the Soma hub.";
      example = "https://soma.example.workers.dev";
    };

    subscriptionId = lib.mkOption {
      type = lib.types.str;
      description = "Hub subscription on tasks.dispatch that this job consumes.";
    };

    credentialCommand = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = ''
        argv printing this job's own hub token, run in the agent's login session
        (e.g. a login-Keychain lookup). Never put the token itself in Nix.
      '';
      example = [ "/usr/bin/security" "find-generic-password" "-s" "axon" "-a" "hub" "-w" ];
    };

    failureNotificationCommand = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Optional notification command reading a task reference from stdin after a confirmed dispatch failure.";
    };

    replicaSyncCommand = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "soma" "sync" ];
      description = "Optional command run before each prompt so the agent's local data replica already holds the dispatched row. Failures are logged and delivery continues.";
    };

    healthcheckUrlCommand = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      description = "Optional command printing this service's Healthchecks-compatible base ping URL.";
    };

    runtime = lib.mkOption {
      type = lib.types.enum [ "rex" ];
      default = "rex";
      description = "Dispatcher runtime: agents open in Rex panes.";
    };

    rex = {
      socket = lib.mkOption {
        type = lib.types.str;
        default = "/Users/${cfg.user}/Library/Application Support/rex/server.sock";
        description = "Local Rex Unix socket.";
      };

      codexSocket = lib.mkOption {
        type = lib.types.str;
        default = "${cfg.stateDir}/codex.sock";
        description = "Owner-only Unix socket for the dedicated Codex app-server.";
      };

      session = lib.mkOption {
        type = lib.types.str;
        default = "Default";
        description = "Full Rex session ID or an unambiguous session label.";
      };

      createSession = lib.mkEnableOption "creating the named Rex session on its first eligible dispatch";
    };

    cwd = lib.mkOption {
      type = lib.types.str;
      default = "/Users/${cfg.user}";
      defaultText = lib.literalExpression ''"/Users/''${user}"'';
      description = "Directory each agent session starts in.";
    };

    dueTasks = {
      enable = lib.mkEnableOption "automatic AI due-task dispatch at 05:00 in the last known location timezone";
      since = lib.mkOption {
        type = lib.types.nullOr lib.types.str;
        default = null;
        description = "Earliest due date (YYYY-MM-DD) admitted to automatic dispatch. Required to enable; older backlog stays untouched.";
      };
      locationStream = lib.mkOption {
        type = lib.types.str;
        default = "location";
        description = "Soma stream carrying live OwnTracks location fixes; needs this consumer's exact streams:read grant.";
      };
    };

    triggers = lib.mkOption {
      default = { };
      description = "Persistent rules which create requested tasks. Each named rule runs independently.";
      type = lib.types.attrsOf (lib.types.submodule {
        options = {
          enable = lib.mkOption {
            type = lib.types.bool;
            default = true;
            description = "Run the rule in launchd. A disabled rule is still available for CLI inspection.";
          };
          intervalSeconds = lib.mkOption {
            type = lib.types.ints.positive;
            default = 60;
            description = "launchd interval for examining the trigger source.";
          };
          taskTemplate = lib.mkOption {
            type = lib.types.nonEmptyStr;
            description = "ID of a live Soma task holding the title, instructions and task metadata to copy.";
          };
          closeAfterSeconds = lib.mkOption {
            type = lib.types.nullOr lib.types.ints.unsigned;
            default = null;
            description = "Close the rule's agent tab this long after its task is done and the agent is idle (null: leave it open).";
          };
          source = lib.mkOption {
            type = lib.types.attrsOf lib.types.anything;
            description = "Axon source definition. See the CLI and README for disk, schedule and command formats. Do not put secrets here.";
          };
        };
      });
    };

    timeZone = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Task calendar IANA timezone (null: host local zone).";
    };

    dayStartMinutes = lib.mkOption {
      type = lib.types.ints.between 0 1439;
      default = 0;
      description = "Task logical day starts this many minutes after midnight.";
    };

    promptFile = lib.mkOption {
      type = lib.types.str;
      default = "/Users/${cfg.user}/.config/axon/prompt.md";
      defaultText = lib.literalExpression ''"/Users/''${user}/.config/axon/prompt.md"'';
      description = ''
        The prompt template ({task_id} and {title} are filled in). User state:
        absent means the built-in default; `axon prompt > <file>` starts
        a copy to edit.
      '';
    };

    agents = lib.mkOption {
      type = lib.types.nullOr (lib.types.attrsOf agentType);
      default = null;
      description = ''
        Alias table used while the hub's agents table cannot be read: an alias
        named in a task title (whole words, longest first) picks that agent.
        Replaces the built-in table (codex); null keeps it.
      '';
      example = lib.literalExpression ''{ opus = { kind = "claude"; model = "claude-opus-5-6"; }; codex = { kind = "codex"; effort = "medium"; }; }'';
    };

    defaultAgent = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Alias used while its provider has quota left (null: Claude with its configured model).";
    };

    fallbackAgent = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Alias used when the default's provider has none (null: codex).";
    };

    piCommand = lib.mkOption {
      type = lib.types.nullOr (lib.types.listOf lib.types.str);
      default = null;
      example = [ "pi" "--provider" "example" ];
      description = "Starts Pi for a task that requires a Pi agent; Axon adds --session, --model and the prompt (null: pi).";
    };

    minQuotaPercent = lib.mkOption {
      type = lib.types.nullOr lib.types.number;
      default = null;
      description = "Least effective quota percent (quota-axi) that counts as available (null: 1).";
    };

    path = lib.mkOption {
      type = lib.types.str;
      default = "/etc/profiles/per-user/${cfg.user}/bin:/run/current-system/sw/bin:/usr/bin:/bin";
      defaultText = lib.literalExpression ''"/etc/profiles/per-user/''${user}/bin:/run/current-system/sw/bin:/usr/bin:/bin"'';
      description = "PATH for the daemon; must contain rex and quota-axi (and the agents quota-axi probes).";
    };

    stateDir = lib.mkOption {
      type = lib.types.str;
      default = "/Users/${cfg.user}/.local/state/axon";
      defaultText = lib.literalExpression ''"/Users/''${user}/.local/state/axon"'';
      description = "State and the log (XDG state dir).";
    };

    label = lib.mkOption {
      type = lib.types.str;
      default = "com.alexmiller.axon";
      description = "launchd Label (immutable once shipped).";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [ {
    assertions = [ {
      assertion = !cfg.dueTasks.enable || cfg.dueTasks.since != null;
      message = "Axon automatic due tasks require dueTasks.since before activation.";
    } ] ++ lib.mapAttrsToList (name: rule: {
      assertion = builtins.match "[A-Za-z0-9][A-Za-z0-9_-]{0,63}" name != null
        && builtins.elem (rule.source.type or null) [ "disk" "schedule" "command" ];
      message = "Axon trigger ${name} requires a valid name and a disk, schedule, or command source.";
    }) cfg.triggers;

    # agent-account (on the daemon PATH) starts each Claude worker on a login
    # with usage left; accounts come from ~/.config/agent-accounts/config.json.
    environment.systemPackages = [
      wrapper
      (pkgs.writeShellScriptBin "agent-account" ''exec ${lib.getExe' cfg.package "agent-account"} "$@"'')
    ];

    system.activationScripts.postActivation.text = lib.mkAfter ''
      # launchd opens StandardOutPath before the job runs; create it as the
      # user so no parent (~/.local/state) ends up owned by root.
      /usr/bin/sudo -u ${lib.escapeShellArg cfg.user} /bin/mkdir -p ${lib.escapeShellArg cfg.stateDir}
    '';

    launchd.user.agents.axon-codex.serviceConfig = lib.mkIf (cfg.runtime == "rex") {
      Label = "${cfg.label}.codex";
      ProgramArguments = [
        (toString (pkgs.writeShellScript "axon-codex" ''
          set -eu
          umask 077
          mkdir -p ${lib.escapeShellArg (builtins.dirOf cfg.rex.codexSocket)}
          exec codex app-server --listen ${lib.escapeShellArg "unix://${cfg.rex.codexSocket}"}
        ''))
      ];
      EnvironmentVariables = {
        inherit (environment) HOME PATH;
      };
      RunAtLoad = true;
      KeepAlive = true;
      ThrottleInterval = 10;
      StandardErrorPath = "${cfg.stateDir}/codex-app-server.log";
    };

    launchd.user.agents.axon.serviceConfig = {
      Label = cfg.label;
      ProgramArguments = [ exe "watch" ];
      EnvironmentVariables = environment;
      RunAtLoad = true;
      KeepAlive = true;
      # A crashing job restarts at most every 30 s; the job itself never spins.
      ThrottleInterval = 30;
      ProcessType = "Background";
      WorkingDirectory = cfg.stateDir;
      StandardOutPath = "${cfg.stateDir}/axon.log";
      StandardErrorPath = "${cfg.stateDir}/axon.log";
    };
  } {
    launchd.user.agents = lib.mapAttrs' (name: rule:
      lib.nameValuePair "axon-trigger-${name}" {
        serviceConfig = {
          Label = "${cfg.label}.trigger.${name}";
          ProgramArguments = [ exe "trigger" "run" name ];
          EnvironmentVariables = environment;
          RunAtLoad = true;
          StartInterval = rule.intervalSeconds;
          ProcessType = "Background";
          WorkingDirectory = cfg.stateDir;
          StandardErrorPath = "${cfg.stateDir}/axon.log";
        };
      }
    ) (lib.filterAttrs (_: rule: rule.enable) cfg.triggers);
  } ]);
}
