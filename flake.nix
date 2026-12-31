{
  description = "Axon: opens an agent session in a Rex tab for each Soma task marked dispatch Requested (always-on Mac, outbound long poll)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { self, nixpkgs, uv2nix, pyproject-nix, pyproject-build-systems }:
    let
      inherit (nixpkgs) lib;
      systems = [ "aarch64-darwin" "x86_64-darwin" "aarch64-linux" "x86_64-linux" ];
      forAllSystems = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      # Load the uv workspace (pyproject.toml + uv.lock) and build an overlay of
      # all locked dependencies. Prefer prebuilt wheels (matters on darwin).
      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };
      overlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };

      # Per-package build fixups go here if a dep doesn't build cleanly.
      pyprojectOverrides = _final: _prev: { };

      mkPythonSet = pkgs:
        (pkgs.callPackage pyproject-nix.build.packages { python = pkgs.python313; }).overrideScope (
          lib.composeManyExtensions [
            pyproject-build-systems.overlays.default
            overlay
            pyprojectOverrides
          ]
        );
    in
    {
      # The job as a self-contained venv in the store - the Mac runs THIS (via
      # the darwin module), never a repo checkout. rex and quota-axi are NOT
      # bundled: they must be the user's own installs (the running Rex server's
      # client, the agents' quota), found on the daemon's PATH.
      packages = forAllSystems (pkgs: rec {
        axon = pkgs.symlinkJoin {
          name = "axon";
          paths = [
            ((mkPythonSet pkgs).mkVirtualEnv "axon-env" workspace.deps.default)
            (pkgs.callPackage ./nix/helpers.nix { })
          ];
          meta.mainProgram = "axon";
        };
        default = axon;
      });

      darwinModules.default = import ./nix/darwin.nix self;
      homeModules.agent-accounts = import ./nix/home.nix self;
      homeModules.tabs = import ./nix/tabs.nix self;

      checks = forAllSystems (pkgs: {
        cli = pkgs.runCommand "axon-cli" { } ''
          ${self.packages.${pkgs.stdenv.hostPlatform.system}.default}/bin/axon --help
          touch $out
        '';
        # The tabs module with every switch on, against stand-in home-manager
        # options: one wrapper per command, and each wrapper runs.
        tabs-module =
          let
            stub = type: default: lib.mkOption { inherit type default; };
            config = (lib.evalModules {
              specialArgs = { inherit pkgs; };
              modules = [
                self.homeModules.tabs
                {
                  options = with lib.types; {
                    home.username = stub str "user";
                    home.homeDirectory = stub str "/Users/user";
                    home.packages = stub (listOf package) [ ];
                    xdg.configFile = stub (attrsOf anything) { };
                    launchd.agents = stub (attrsOf anything) { };
                    programs.zsh.initContent = stub lines "";
                  };
                  config.programs.axon-tabs = { enable = true; standalone = true; helpers = true; };
                }
              ];
            }).config;
            names = "axon axon-rex-session-start axon-rex-title-stop rex-close rex-tab-title";
          in
          pkgs.runCommand "axon-tabs-module" { nativeBuildInputs = [ pkgs.zsh ]; } ''
            export PATH=${lib.makeBinPath config.home.packages}:$PATH
            test "$(ls ${lib.concatMapStringsSep " " (p: "${p}/bin") config.home.packages} | grep -v : | sort | xargs)" = "${names}"
            axon --help >/dev/null
            rex-tab-title --help >/dev/null
            rex-close --help >/dev/null
            test -z "$(echo '{}' | axon-rex-session-start claude)"
            test -z "$(echo '{}' | axon-rex-title-stop)"
            zsh -n ${pkgs.writeText "zshrc" config.programs.zsh.initContent}
            test -f ${config.programs.axon-tabs.piExtension}
            touch $out
          '';
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [ pkgs.uv pkgs.ruff pkgs.just pkgs.python313 ];
        };
      });

      formatter = forAllSystems (pkgs: pkgs.nixpkgs-fmt);
    };
}
