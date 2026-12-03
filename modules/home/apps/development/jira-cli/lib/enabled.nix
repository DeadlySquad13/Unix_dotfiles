{
  config,
  lib,
  namespace,
}: let
  # Mirror `lib.${namespace}.mkIfEnabled`: the host toggles the module through
  # `lib.<namespace>.modules.development.jira-cli`, not through the generated
  # `development.jira-cli.enable` option.
  modulesCfg = config.lib.${namespace}.modules or {};
  developmentCfg = modulesCfg.development or {};
  jiraModuleCfg = developmentCfg.jira-cli or {};
  categoryEnabled = developmentCfg.enable or false;
in
  if jiraModuleCfg ? enable
  then jiraModuleCfg.enable
  else categoryEnabled
