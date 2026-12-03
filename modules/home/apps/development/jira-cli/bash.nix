{
  config,
  lib,
  namespace,
  pkgs,
  ...
}: let
  enabled = import ./lib/enabled.nix {inherit config lib namespace;};
  data = import ./lib/profiles.nix {inherit config lib namespace pkgs;};

  completion =
    lib.replaceStrings
    [
      "@DEFAULT_CONFIG_EXPORT@"
      "@DEFAULT_TOKEN_EXPORT@"
      "@DEFAULT_AUTH_EXPORT@"
      "@JIRA_COMPLETION_FILE@"
      "@JIRA_COMPLETE_REGISTRATIONS@"
      "@NAMESPACE@"
    ]
    [
      data.defaultConfigExport
      data.defaultTokenExport
      data.defaultAuthExport
      data.completionFile
      data.completionRegistrations
      namespace
    ]
    (builtins.readFile ./scripts/jira-completion.bash);
in
  lib.mkIf enabled {
    programs.bash.bashrcExtra = completion;
  }
