{
  description = "NixOS configuration";

  inputs = {
    nixpkgs = {
      url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    };
    # TODO: Remove after release of Logseq
    # https://discuss.logseq.com/t/nixos-logseq-has-been-removed-due-to-lack-of-maintenance-and-blocking-the-electron-27-removal/31605/3
    nixpkgs-stable.url = "github:NixOS/nixpkgs/nixos-24.11";
    nixgl = {
      # url = "github:nix-community/nixGL";
      url = "github:tom-ainc/nixgl"; # FIX: https://github.com/nix-community/nixGL/issues/217
    };
    sops-nix = {
      url = "github:Mic92/sops-nix";
    };
    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # In order to configure macOS systems.
    darwin = {
      url = "github:lnl7/nix-darwin";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Symlinks macOS applications into the Nix store so Home Manager can manage
    # them. Provides both a darwin module and a home-manager module.
    mac-app-util = {
      url = "github:hraban/mac-app-util";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # In order to build system images and artifacts supported by nixos-generators.
    # INFO: It's archived in favor of nixpkgs but new version still doesn't have docker
    # version.
    nixos-generators = {
      url = "github:nix-community/nixos-generators";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    typenix = {
      url = "github:ryanrasti/typenix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    nixos-wsl = {
      url = "github:nix-community/nixos-wsl";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # For accessing `deploy-rs`'s utility Nix functions
    deploy-rs = {
      url = "github:serokell/deploy-rs";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    snowfall-lib = {
      url = "github:snowfallorg/lib";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Personal flakes.
    xray-config = {
      url = "github:dsOmega-StratoFrame/ConvPlatProv__NixOsAnywhereXray";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # mcp-logseq fork source, rev-pinned at the exact commit the logseq MCP
    # containers install. It is mounted into each logseq container and installed
    # with `uvx --from <dir>` (no git needed at container start — the
    # supercorp/supergateway:uvx image ships uv/python but NOT git, so a
    # `git+https://…@rev` package spec fails). Bump the pin by changing the
    # revision in this URL; the lockfile records its sha256.
    mcp-logseq = {
      url = "github:dsOmega-StratoFrame/Mcp__Logseq/b8dc2c4618402292ac5d7a4c8e050e8785f8eba8";
      flake = false;
    };

    # opencode-ssh-session plugin source, rev-pinned (v0.3.0) so the plugin is
    # built by Nix and loaded via a `file://` entry in `programs.opencode
    # .settings.plugin`. OpenCode npm-installs `config.plugin` entries that do
    # NOT start with `file://` via bun at startup, which must not happen here
    # (npm is unreachable on this network). Bump the pin by changing the
    # revision in this URL; the lockfile records its sha256.
    opencode-ssh-session = {
      url = "github:PedroKlein/opencode-ssh-session/c1c9d7c23e22daa4ea4429c071addc6141169efa";
      flake = false;
    };

    # OpenCode source (pinned to the v1.2.5 tag commit) used to vendor the
    # `@opencode-ai/plugin` SDK into the opencode-ssh-session plugin bundle:
    # a bare `import "@opencode-ai/plugin"` in a `file://` plugin is NOT
    # resolved by the OpenCode host, and Bun's fallback silently tries an npm
    # install (unreachable network here), hanging startup. The SDK's only
    # runtime dependency is `zod` (catalog version 4.1.8, vendored separately
    # in the package); `@opencode-ai/sdk` is imported as types only.
    opencode = {
      url = "github:anomalyco/opencode/62a24c2ddaf56c4234898269b1951ab11483f57a";
      flake = false;
    };

    # INFO: Requires nix version >= 2.27
    self.submodules = true;

    neovim-config-prod = {
      url = "path:modules/home/apps/general/neovim/prod/NeoVim_config";
      flake = false;
    };

    neovim-config-stage = {
      url = "path:modules/home/apps/general/neovim/stage/NeoVim_config";
      flake = false;
    };

    wsl2-config = {
      url = "path:modules/home/apps/cli-utility/Wsl2_dotfiles";
      flake = false;
    };
  };

  outputs = inputs: let
    # Snowfall injects `namespace` into embedded Home Manager configs via
    # `_module.args`, which is itself part of `config`. Any module that reads
    # the namespace while declaring its options (e.g.
    # `lib.${namespace}.mkIfEnabled`, the jira-cli project modules, or the
    # older hardcoded `lib.ds-omega` crutches) then recurses during
    # NixOS/nix-darwin evaluation. Standalone Home Manager is unaffected
    # because Snowfall passes `namespace` as a real `specialArgs` value there.
    # Provide it the same way for embedded Home Manager on both system classes.
    namespaceSpecialArgs = {namespace, ...}: {
      home-manager.extraSpecialArgs = {inherit namespace;};
    };

    # The flake body. Snowfall Lib already exports `lib`, `nixosModules`,
    # `homeModules`, `darwinModules`, `overlays` and `packages`; the explicit
    # `public` attrset below turns the agent-facing surface into an intentional
    # contract (see ADR 0006 §1 and ADR 0007).
    f = inputs.snowfall-lib.mkFlake rec {
      # You must provide our flake inputs to Snowfall Lib.
      inherit inputs;

      # The `src` must be the root of the flake. See configuration
      # in the next section for information on how you can move your
      # Nix files to a separate directory.
      src = ./.;

      # 3rd party overlays.
      overlays = with inputs; [
        # Now you can reference pkgs.nixgl.nixGLNvidia and other wrappers.
        nixgl.overlay
      ];

      # 3rd party home modules.
      # homes.modules = with inputs; [
      # ];

      # The `specialArgs` parameter passes the
      # non-default nixpkgs instances to other nix modules
      # system.hosts.x86_64-linux.specialArgs = {
      #   # To use packages from nixpkgs-stable,
      #   # we configure some parameters for it first
      #   pkgs-stable = import inputs.nixpkgs-stable {
      #   };
      # };
      homes.users."ds13@salt".specialArgs = {
        # To use packages from nixpkgs-stable,
        # we configure some parameters for it first
        pkgs-stable = import inputs.nixpkgs-stable {
          config.permittedInsecurePackages = [
            "electron-27.3.11"
          ];
        };
      };

      snowfall = {
        namespace = "ds-omega";

        meta = {
          name = "ds-omega-flake";

          title = "Unix dotfiles flake";
        };
      };

      channels-config = {
        allowUnfree = true;
        allowBroken = true;
        # permittedInsecurePackages = [
        #   "electron-27.3.11"
        # ];
        allowUnsupportedSystem = false;
        # allowUnfreePredicate = pkg: builtins.elem (lib.getName pkg) [
        #   "yEd"
        # ];
      };

      systems.modules.nixos = with inputs; [
        nixos-wsl.nixosModules.wsl
        sops-nix.nixosModules.sops
        # Enable home-manager modules.
        home-manager.nixosModules.home-manager
        namespaceSpecialArgs
      ];

      systems.modules.darwin = with inputs; [
        # Enable system modules.
        mac-app-util.darwinModules.default

        # Enable home-manager modules.
        home-manager.darwinModules.home-manager
        (
          {
            pkgs,
            config,
            inputs,
            ...
          }:
          {
            home-manager.sharedModules = [
              mac-app-util.homeManagerModules.default
            ];
          }
        )
        namespaceSpecialArgs
      ];

      inherit (inputs.snowfall-lib.snowfall.internal-lib.system) is-darwin;
      isCurrentSystemDarwin = is-darwin builtins.currentSystem;
      # TODO: Rewrite. It assumes that current system is Darwin.
      # In other words: deploySystemsMatch = true, when darwin deploying to
      # darwin, otherwise false.
      #
      # Instead of direct matching, we make a louse matching via snowfall
      # builtins. Because otherwise we wouldn't get match in a lot of cases
      # while we actually just need to check that we're not deploying from
      # Darwin to Linux and vice versa.
      deploySystemsMatch = systemToDeploy: is-darwin builtins.currentSystem && is-darwin systemToDeploy;
      # TODO: Get platform from system definition.
      systemToDeploy = "x86_64-linux";

      deploy = {
        # Timeout for profile activation.
        # This defaults to 240 seconds.
        activationTimeout = 600;

        nodes = {
          cake = {
            # Can't cross-compile when building from Darwin to NixOs,
            # see: https://github.com/serokell/deploy-rs/issues/337
            remoteBuild = !deploySystemsMatch systemToDeploy;

            hostname = "cake";
            profiles.system = {
              sshUser = "ds13";
              # The owner of the profile. For system it's always root.
              user = "root";
              interactiveSudo = true;
              path = inputs.deploy-rs.lib.x86_64-linux.activate.nixos inputs.self.nixosConfigurations.cake;
            };
          };

          MelisStoke = {
            # Storage is limited
            remoteBuild = false;

            hostname = "MelisStoke";
            profiles = {
              system = {
                # TODO: Deploy as non-root via sudo
                # sshUser = "ds13";
                # TODO: Change to Lent__MelisStoke
                sshOpts = [
                  "-i"
                  "~/.ssh/Lent__MelisStoke_bootstrap"
                ];
                sshUser = "root";
                # The owner of the profile. For system it's always root.
                user = "root";
                interactiveSudo = false;
                path = inputs.deploy-rs.lib.x86_64-linux.activate.nixos inputs.self.nixosConfigurations.MelisStoke;
              };
              # melis-stoke-system = {
              #   # sshUser = "ds13";
              #   sshUser = "root";
              #   # The owner of the profile. For system it's always root.
              #   user = "root";
              #   interactiveSudo = true;
              #   path = inputs.deploy-rs.lib.x86_64-linux.activate.nixos inputs.self.nixosConfigurations.MelisStoke;
              # };
            };
          };

          # Non-NixOS Ubuntu host: standalone Home Manager profile only.
          terra = {
            # Darwin can't build x86_64-linux closures (incl. deploy-rs's
            # activate-rs binaries); build on the target. From a matching
            # Linux host, build locally and push instead.
            remoteBuild = isCurrentSystemDarwin;

            # Canonical/main address. Override at invocation time for the LAN
            # (or any other route) with `--hostname terra-local`, e.g.
            # `make deploy-dry NODE=terra DEPLOY_HOST=terra-local`.
            hostname = "terra";

            profiles.home-manager = {
              sshUser = "terra";
              # Owner of the profile; == sshUser, so no sudo is injected.
              user = "terra";
              interactiveSudo = false;

              # Matches home-manager's own standalone generation profile.
              profilePath = "/home/terra/.local/state/nix/profiles/home-manager";

              path = inputs.deploy-rs.lib.x86_64-linux.activate.home-manager
                inputs.self.homeConfigurations."terra@terra";
            };
          };
        };
      };

      outputs-builder = _channel: {
        #   Deploy-rs checks are highly advised as they will prevent many possible mistakes.
        # Checks are always local even if build is remote.This eliminates any
        # purpose so disable it for such systems.
        #   We've defined them in outputs-builder because otherwise we get
        # errors related to missing `nixpkgs`. I guess the fact that
        # outputs-builder is a function itself, ensures lazy-loading and forces
        # to evaluate checks expression later, when nixpkgs are finally
        # available on `inputs`. See: https://github.com/snowfallorg/lib/issues/112
        # We didn't even need to use `channel.nixpkgs`.
        # TODO: Disable for specific systems: currently it won't work if at
        # least one doesn't match.
        # Use `optionalAttrs` (not `mkIf`) so Snowfall's check merge only sees
        # real derivations; `mkIf` would leak `_type`/`condition`/`content`
        # into the final `checks` output.
        checks =
          inputs.nixpkgs.lib.optionalAttrs (deploySystemsMatch systemToDeploy) (
            builtins.mapAttrs (
              system: deployLib: deployLib.deployChecks inputs.self.deploy
            ) inputs.deploy-rs.lib
          );
      };
    };
  in
    f
    // {
      # Explicit inheritance surface for agent child flakes (ADR 0006 §1,
      # ADR 0007). Child flakes consume ONLY this attrset, never incidental
      # passthrough attributes.
      public = {
        inherit (f) lib nixosModules homeModules darwinModules overlays packages;
      };
    };
}
