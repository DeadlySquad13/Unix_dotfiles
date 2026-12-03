{
  pkgs,
  lib,
  namespace,
  ...
}: let
  inherit (lib) mkOption types;

  # Connection fields shared by orgs, sites and spaces. They are nullable so a
  # deeper node can tell "unset" (inherit) from an explicit value.
  connectionOptions = {
    server = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = ''
        Plaintext Jira server URL. Prefer `serverSecret` to keep the URL out of
        the Nix store. Exactly one of `server`/`serverSecret` must be set after
        inheritance.
      '';
    };

    serverSecret = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = ''
        Name of the sops-nix secret holding the server URL. Exactly one of
        `server`/`serverSecret` must be set after inheritance.
      '';
    };

    login = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = ''
        Plaintext Jira login (email for Cloud, username for Local). Prefer
        `loginSecret`. Exactly one of `login`/`loginSecret` must be set after
        inheritance.
      '';
    };

    loginSecret = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = ''
        Name of the sops-nix secret holding the Jira login. Exactly one of
        `login`/`loginSecret` must be set after inheritance.
      '';
    };

    installation = mkOption {
      type = types.nullOr (types.enum ["Cloud" "Local"]);
      default = null;
      description = ''
        Jira installation type. Resolves to `Cloud` when unset at every level.
      '';
    };

    authType = mkOption {
      type = types.nullOr (types.enum ["basic" "bearer" "mtls" "cf-access"]);
      default = null;
      description = ''
        Authentication type. `basic` for a Cloud API token; `bearer` for a
        Server/Data Center PAT. Resolves to `basic` when unset at every level.
      '';
    };

    cloudId = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = ''
        Atlassian Cloud ID. When set, API calls use
        `https://api.atlassian.com/ex/jira/<cloudId>` while `browse_server`
        keeps the site URL. Required for scoped API tokens.
      '';
    };

    insecure = mkOption {
      type = types.nullOr types.bool;
      default = null;
      description = "Skip TLS certificate verification. Resolves to `false` when unset.";
    };

    useProxychains = mkOption {
      type = types.nullOr types.bool;
      default = null;
      description = ''
        Run this profile through `proxychains4`. Resolves to `false` when
        unset; set it once per org/site when every space is proxied.
      '';
    };

    tokenSecret = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = ''
        Name of the sops-nix secret holding `JIRA_API_TOKEN`. When null after
        inheritance, no token is managed and it must come from `.netrc`, the
        keyring, or the environment.
      '';
    };
  };

  # Metadata for one Jira space (or a legacy project). `name` is the attr name.
  metadataOptions = name: typeName: {
    key = mkOption {
      type = types.str;
      default = name;
      description = "Jira key. Defaults to the attr name.";
    };

    ${typeName} = mkOption {
      type = types.enum ["classic" "next-gen"];
      default = "classic";
      description = "Jira type (`project.type` in the jira-cli config).";
    };

    epicName = mkOption {
      type = types.str;
      default = "";
      description = "Epic custom field name (`epic.name`), e.g. `Epic Link`.";
    };

    epicLink = mkOption {
      type = types.str;
      default = "";
      description = "Epic custom field id (`epic.link`).";
    };

    board = mkOption {
      type = types.str;
      default = "";
      description = "Default board name (`board`); empty means none.";
    };

    extraConfig = mkOption {
      type = types.lines;
      default = "";
      description = ''
        Raw YAML appended to the generated config, typically the
        `issue.types`/`issue.fields.custom` metadata produced by `jira init`.
      '';
    };
  };

  # org -> site -> space, mirroring Jira. Each level inherits the connection
  # fields of its parent.
  spaceNode = types.submodule ({name, ...}: {
    options = connectionOptions // metadataOptions name "spaceType";
  });

  siteNode = types.submodule ({name, ...}: {
    options =
      connectionOptions
      // {
        defaultSpace = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = ''
            Space under this site to expose as `jira-<org>-<site>`. When null,
            only the full `jira-<org>-<site>-<space>` executable is generated.
          '';
        };

        spaces = mkOption {
          type = types.attrsOf spaceNode;
          default = {};
          description = "Jira spaces on this site. The attr name is the space key unless `key` is set.";
        };
      };
  });

  orgNode = types.submodule ({name, ...}: {
    options =
      connectionOptions
      // {
        sites = mkOption {
          type = types.attrsOf siteNode;
          default = {};
          description = "Jira sites in this organization.";
        };
      };
  });

  # Legacy direct-space shape for Server/Data Center and older jira-cli. Kept
  # so existing `spaces.<space>.projects.<project>` configs keep working.
  legacyProjectNode = types.submodule ({name, ...}: {
    options = metadataOptions name "projectType";
  });

  legacySpaceNode = types.submodule ({name, ...}: {
    options =
      connectionOptions
      // {
        defaultProject = mkOption {
          type = types.nullOr types.str;
          default = null;
          description = ''
            Project under this space to expose as `jira-<space>`. When null,
            only the full `jira-<space>-<project>` executable is generated.
          '';
        };

        projects = mkOption {
          type = types.attrsOf legacyProjectNode;
          default = {};
          description = "Projects under this legacy space. The attr name is the project key unless `key` is set.";
        };
      };
  });
in {
  options.${namespace}.development.jira-cli = {
    package = mkOption {
      type = types.package;
      default = pkgs.jira-cli-go;
      defaultText = lib.literalExpression "pkgs.jira-cli-go";
      description = "jira-cli package to install.";
    };

    default = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = ''
        Profile id exported as `JIRA_CONFIG_FILE` for a bare `jira`
        invocation: `<org>-<site>-<space>` for `orgs`, `<space>-<project>`
        for legacy `spaces`. When null, every profile must be selected
        explicitly.
      '';
    };

    orgs = mkOption {
      type = types.attrsOf orgNode;
      default = {};
      description = ''
        Atlassian organizations. Each org contains `sites`, and each site
        contains `spaces`, mirroring Jira: `orgs.<org>.sites.<site>.spaces.<space>`.
        Connection fields set on an org are inherited by its sites and
        spaces; a deeper node overrides only what it sets. Profile ids are
        `<org>-<site>-<space>`.
      '';
    };

    spaces = mkOption {
      type = types.attrsOf legacySpaceNode;
      default = {};
      description = ''
        Legacy direct spaces for Server/Data Center and older jira-cli:
        `spaces.<space>.projects.<project>`. New Cloud configs should use
        `orgs` instead. Profile ids are `<space>-<project>`.
      '';
    };
  };
}
