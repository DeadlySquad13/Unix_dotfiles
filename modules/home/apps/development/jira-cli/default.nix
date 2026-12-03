{
  config,
  lib,
  namespace,
  ...
}: let
  # One module per project under `./projects/`. Each file supplies the
  # project's preconfigured defaults and exposes
  # `development.jira-cli.projects.<NAME>` with an `enable` switch. The files
  # are plain `.nix` modules, not `default.nix`, so Snowfall does not import
  # them globally; this module imports them explicitly. Adding a new project
  # is therefore "drop a file in projects/ and enable it on the host".
  projectModules = let
    entries = builtins.readDir ./projects;
    isProjectFile = name: type: type == "regular" && lib.hasSuffix ".nix" name;
  in
    map (name: ./projects/${name}) (builtins.attrNames (lib.filterAttrs isProjectFile entries));
in
  lib.recursiveUpdate
  (lib.${namespace}.mkIfEnabled
    {
      inherit config;
      category = "development";
      name = "jira-cli";
    }
    {})
  {
    imports =
      [
        ./options.nix
        ./profiles.nix
        ./sops.nix
        ./bash.nix
      ]
      ++ projectModules;
  }
