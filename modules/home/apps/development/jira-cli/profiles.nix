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
    assertions = data.assertions;
    home.packages = data.packages;
    home.sessionVariables = data.sessionVariables;
  }
