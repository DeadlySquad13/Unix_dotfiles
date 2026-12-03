{
  pkgs,
  lib,
  namespace,
  config,
  ...
}:
lib.${namespace}.mkIfEnabled {
  inherit config;
  category = "cli-utility";
  name = "glow";
}
{
  # The pinned Home Manager (26.05, rev 5bd3589...) has no `programs.glow`,
  # so install the package directly. This is the fallback renderer used by
  # the `jira-search` preview (`JIRA_PREVIEW_MODE=fallback`).
  home.packages = [pkgs.glow];
}
