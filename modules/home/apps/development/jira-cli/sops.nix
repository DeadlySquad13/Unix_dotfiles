{
  config,
  lib,
  namespace,
  pkgs,
  ...
}: let
  enabled = import ./lib/enabled.nix {inherit config lib namespace;};
  data = import ./lib/profiles.nix {inherit config lib namespace pkgs;};
in
  lib.mkIf enabled {
    # Neither a secret value nor a literal `server`/`login` that was opted
    # into SOPS lands in the Nix store: the template only contains opaque
    # placeholders, and sops-nix substitutes them at activation.
    sops.secrets = lib.genAttrs data.secretNames (_: {
      mode = "0400";
    });

    sops.templates = lib.listToAttrs (map (profile:
      lib.nameValuePair profile.templateName {
        mode = "0600";
        content = data.renderConfig profile;
      })
    data.profileList);
  }
