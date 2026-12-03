{
  config,
  lib,
  namespace,
  name,
  description,
  defaults,
  kind ? "org",
}:
# Shared implementation for the per-project modules under `./projects/`.
#
# Each project module supplies `name`, a description, and the project's
# preconfigured defaults. This file defines the option surface and, when the
# project is enabled on a host, injects the corresponding space into
# `development.jira-cli.orgs.<org>.sites.<site>.spaces.<key>` (Cloud) or
# `development.jira-cli.spaces.<space>.projects.<key>` (legacy Server/Data
# Center) depending on `kind`.
#
# Keeping the option definitions here means adding a project is a small,
# declarative file under `projects/` instead of a copy of the option schema.
let
  cfg = config.${namespace}.development.jira-cli;
  project = cfg.projects.${name};

  isLegacy = kind == "legacy";

  # Mirror `lib.${namespace}.mkIfEnabled`: the host toggles the module through
  # `lib.<namespace>.modules.development.jira-cli`, not through the generated
  # `development.jira-cli.enable` option.
  jiraEnabled = import ./lib/enabled.nix {inherit config lib namespace;};

  inherit (lib) mkEnableOption mkOption types;
in {
  options.${namespace}.development.jira-cli.projects.${name} =
    {
      enable = mkEnableOption description;

      key = mkOption {
        type = types.str;
        default = defaults.key;
        description = "Jira project/space key. Also used as the leaf attr name.";
      };

      spaceType = mkOption {
        type = types.enum ["classic" "next-gen"];
        default = defaults.spaceType or "classic";
        description = "Jira project type (`project.type` in the jira-cli config). Legacy nodes expose it as `projectType`.";
      };

      epicName = mkOption {
        type = types.str;
        default = defaults.epicName or "";
        description = "Epic custom field id for `epic.name` (classic projects usually need this).";
      };

      epicLink = mkOption {
        type = types.str;
        default = defaults.epicLink or "";
        description = "Epic Link custom field id for `epic.link` (classic projects usually need this).";
      };

      board = mkOption {
        type = types.str;
        default = defaults.board or "";
        description = "Default board name (`board`); empty means none.";
      };

      extraConfig = mkOption {
        type = types.lines;
        default = defaults.extraConfig or "";
        description = ''
          Raw YAML appended to the generated profile config, normally the
          `issue.types`/`issue.fields.custom` block printed by
          `jira-<profile-id>-metadata`.
        '';
      };
    }
    // (
      if isLegacy
      then {
        space = mkOption {
          type = types.str;
          default = defaults.space;
          description = "Legacy space key for this project (`development.jira-cli.spaces.<space>`).";
        };
      }
      else {
        org = mkOption {
          type = types.str;
          default = defaults.org;
          description = "Atlassian org key for this project (`development.jira-cli.orgs.<org>`).";
        };

        site = mkOption {
          type = types.str;
          default = defaults.site;
          description = "Site key for this project (`development.jira-cli.orgs.<org>.sites.<site>`).";
        };
      }
    );

  config = lib.mkIf (jiraEnabled && project.enable) (
    if isLegacy
    then {
      ${namespace}.development.jira-cli.spaces.${project.space}.projects.${project.key} = {
        key = project.key;
        projectType = project.spaceType;
        inherit (project) epicName epicLink board extraConfig;
      };
    }
    else {
      ${namespace}.development.jira-cli.orgs.${project.org}.sites.${project.site}.spaces.${project.key} = {
        key = project.key;
        inherit (project) spaceType epicName epicLink board extraConfig;
      };
    }
  );
}
