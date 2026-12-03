{
  pkgs,
  lib,
  namespace,
  config,
}: let
  cfg = config.${namespace}.development.jira-cli;

  # Used for generated executable names and file names, so keep it conservative.
  validId = name: builtins.match "[A-Za-z0-9_-]+" name != null;

  # Fields inherited down the org -> site -> space chain. Metadata is not
  # inherited. The legacy chain additionally inherits `defaultProject`.
  connectionFields = [
    "server"
    "serverSecret"
    "login"
    "loginSecret"
    "installation"
    "authType"
    "cloudId"
    "insecure"
    "useProxychains"
    "tokenSecret"
  ];

  legacyFields = connectionFields ++ ["defaultProject"];

  # Drop nulls so an unset child does not override an inherited value.
  setFields = fields: attrs:
    lib.filterAttrs (name: value: builtins.elem name fields && value != null) attrs;

  # Merge one node over its inherited fields. If a child switches where a
  # credential comes from (plaintext <-> sops), drop the inherited counterpart
  # so the "exactly one source" assertions stay meaningful.
  mergeNode = fields: inherited: node: let
    own = setFields fields node;
    base = inherited // own;
    afterServer =
      if own ? server
      then removeAttrs base ["serverSecret"]
      else if own ? serverSecret
      then removeAttrs base ["server"]
      else base;
  in
    if own ? login
    then removeAttrs afterServer ["loginSecret"]
    else if own ? loginSecret
    then removeAttrs afterServer ["login"]
    else afterServer;

  # Apply global defaults after inheritance.
  finalize = merged: {
    server = merged.server or null;
    serverSecret = merged.serverSecret or null;
    login = merged.login or null;
    loginSecret = merged.loginSecret or null;
    cloudId = merged.cloudId or null;
    tokenSecret = merged.tokenSecret or null;
    defaultProject = merged.defaultProject or null;
    installation =
      if (merged.installation or null) != null
      then merged.installation
      else "Cloud";
    authType =
      if (merged.authType or null) != null
      then merged.authType
      else "basic";
    insecure =
      if (merged.insecure or null) != null
      then merged.insecure
      else false;
    useProxychains =
      if (merged.useProxychains or null) != null
      then merged.useProxychains
      else false;
  };

  # org -> site -> space profiles. Profile id mirrors the path.
  orgProfiles = lib.concatMap (orgName: let
    org = cfg.orgs.${orgName};
    orgMerged = mergeNode connectionFields {} org;
  in
    lib.concatMap (siteName: let
      site = org.sites.${siteName};
      siteMerged = mergeNode connectionFields orgMerged site;
    in
      lib.mapAttrsToList (spaceName: space: let
        spaceMerged = mergeNode connectionFields siteMerged space;
        final = finalize spaceMerged;
      in {
        kind = "org";
        id = "${orgName}-${siteName}-${spaceName}";
        inherit orgName siteName spaceName;
        space = final;
        meta = {
          key = space.key;
          projectType = space.spaceType;
          inherit (space) epicName epicLink board extraConfig;
        };
        templateName = "jira-${orgName}-${siteName}-${spaceName}.yml";
      })
      site.spaces)
    (lib.attrNames org.sites))
  (lib.attrNames cfg.orgs);

  # Legacy space -> project profiles.
  legacyProfiles = lib.concatMap (spaceName: let
    space = cfg.spaces.${spaceName};
    final = finalize (mergeNode legacyFields {} space);
  in
    lib.mapAttrsToList (projectName: project: {
      kind = "legacy";
      id = "${spaceName}-${projectName}";
      inherit spaceName projectName;
      space = final;
      meta = {
        key = project.key;
        projectType = project.projectType;
        inherit (project) epicName epicLink board extraConfig;
      };
      templateName = "jira-${spaceName}-${projectName}.yml";
    })
    space.projects)
  (lib.attrNames cfg.spaces);

  profileList = orgProfiles ++ legacyProfiles;
  profiles = lib.listToAttrs (map (profile: lib.nameValuePair profile.id profile) profileList);

  defaultProfile =
    if cfg.default == null
    then null
    else profiles.${cfg.default} or null;

  # Every secret referenced by any final profile.
  secretNames = lib.unique (lib.concatMap (profile:
    lib.optional (profile.space.serverSecret != null) profile.space.serverSecret
    ++ lib.optional (profile.space.loginSecret != null) profile.space.loginSecret
    ++ lib.optional (profile.space.tokenSecret != null) profile.space.tokenSecret)
  profileList);

  # If a secret name is set, emit a sops-nix template placeholder; otherwise
  # emit the literal as a JSON/YAML scalar.
  yamlSecretOr = secret: literal:
    if secret != null
    then "\"${config.sops.placeholder.${secret}}\""
    else builtins.toJSON literal;

  # jira-cli still spells the leaf `project:`. For both org spaces and legacy
  # projects, `meta.projectType` maps to `project.type`.
  renderConfig = profile: let
    header =
      if profile.kind == "org"
      then ''
        # Organization: ${profile.orgName}
        # Site: ${profile.siteName}
        # Space: ${profile.spaceName}
      ''
      else ''
        # Space: ${profile.spaceName}
        # Project: ${profile.projectName or ""}
      '';
  in
    ''
      # Generated by Home Manager from `${namespace}.development.jira-cli`.
      ${header}# Profile id: ${profile.id}
      #
      # Rendered by sops-nix at activation. `server`/`login` may be substituted
      # from SOPS secrets, so this file is read-only; keep non-secret metadata
      # in `extraConfig` instead of editing it in place.
      installation: ${builtins.toJSON profile.space.installation}
      server: ${
        if profile.space.cloudId != null
        then builtins.toJSON "https://api.atlassian.com/ex/jira/${profile.space.cloudId}"
        else yamlSecretOr profile.space.serverSecret profile.space.server
      }
      # jira-cli uses `browse_server` for `jira open`; a scoped API token
      # forces `server` onto the api.atlassian.com gateway, so keep the site
      # URL here for browser links.
      browse_server: ${yamlSecretOr profile.space.serverSecret profile.space.server}
      login: ${yamlSecretOr profile.space.loginSecret profile.space.login}
      auth_type: ${builtins.toJSON profile.space.authType}
      project:
        key: ${builtins.toJSON profile.meta.key}
        type: ${builtins.toJSON profile.meta.projectType}
      epic:
        name: ${builtins.toJSON profile.meta.epicName}
        link: ${builtins.toJSON profile.meta.epicLink}
      board: ${builtins.toJSON profile.meta.board}
      insecure: ${lib.boolToString profile.space.insecure}
    ''
    + lib.optionalString (profile.meta.extraConfig != "") ''
      # --- profile-specific metadata (extraConfig) ---
      ${profile.meta.extraConfig}
    '';

  # One PATH executable per profile. The sops-rendered config path is baked in;
  # the token is read from its 0400 file at runtime so no secret value lands in
  # the Nix store or in an exported registry.
  profileWrapper = profile:
    pkgs.writeShellApplication {
      name = "jira-${profile.id}";
      runtimeInputs =
        [cfg.package pkgs.coreutils]
        ++ lib.optional profile.space.useProxychains pkgs.proxychains;
      runtimeEnv = {
        JIRA_PROFILE_CONFIG_FILE = toString config.sops.templates.${profile.templateName}.path;
        JIRA_PROFILE_TOKEN_FILE =
          if profile.space.tokenSecret != null
          then toString config.sops.secrets.${profile.space.tokenSecret}.path
          else "";
        JIRA_PROFILE_AUTH_TYPE = profile.space.authType;
        JIRA_PROFILE_USE_PROXYCHAINS =
          if profile.space.useProxychains
          then "1"
          else "";
      };
      text = builtins.readFile ../scripts/jira-profile-wrapper.sh;
    };

  # Read-only helper that prints the `issue:` metadata block (issue types and
  # custom fields) for `extraConfig`. It calls only the endpoints the jira-cli
  # `issue` commands need, so it does not require the `read:jira-user` or Jira
  # Software board scopes that `jira init` asks for. Connection values are read
  # from the rendered sops config so server/login/auth stay in sync with the
  # profile. Only the `issue:` subtree is printed; the token and credentials
  # never appear in the output.
  metadataHelper = profile:
    pkgs.writeShellApplication {
      name = "jira-${profile.id}-metadata";
      runtimeInputs =
        [pkgs.python3 pkgs.coreutils pkgs.yq-go]
        ++ lib.optional profile.space.useProxychains pkgs.proxychains;
      runtimeEnv = {
        JIRA_METADATA_CONFIG_FILE = toString config.sops.templates.${profile.templateName}.path;
        JIRA_METADATA_TOKEN_FILE =
          if profile.space.tokenSecret != null
          then toString config.sops.secrets.${profile.space.tokenSecret}.path
          else "";
        JIRA_METADATA_AUTH_TYPE = profile.space.authType;
        JIRA_METADATA_USE_PROXYCHAINS =
          if profile.space.useProxychains
          then "1"
          else "";
        JIRA_METADATA_SCRIPT = toString ../../../../../../scripts/jira-metadata.py;
      };
      text = builtins.readFile ../scripts/jira-metadata-helper.sh;
    };

  wrapperByName = lib.listToAttrs (map (profile:
    lib.nameValuePair "jira-${profile.id}" (profileWrapper profile))
  profileList);

  # One metadata helper per full profile. Shortcuts do not get their own
  # helper; they can reuse the target profile's `jira-<target>-metadata`.
  metadataByName = lib.listToAttrs (map (profile:
    lib.nameValuePair "jira-${profile.id}-metadata" (metadataHelper profile))
  profileList);

  # `defaultSpace` on a site -> `jira-<org>-<site>` shortcut.
  orgShortcuts = lib.concatMap (orgName: let
    org = cfg.orgs.${orgName};
  in
    lib.concatMap (siteName: let
      site = org.sites.${siteName};
    in
      lib.optional (site.defaultSpace != null) {
        id = "${orgName}-${siteName}";
        targetId = "${orgName}-${siteName}-${site.defaultSpace}";
      }) (lib.attrNames org.sites))
  (lib.attrNames cfg.orgs);

  # `defaultProject` on a legacy space -> `jira-<space>` shortcut.
  legacyShortcuts = lib.concatMap (spaceName: let
    space = cfg.spaces.${spaceName};
  in
    lib.optional (space.defaultProject != null) {
      id = spaceName;
      targetId = "${spaceName}-${space.defaultProject}";
    }) (lib.attrNames cfg.spaces);

  shortcutList = orgShortcuts ++ legacyShortcuts;

  # Shortcut id -> wrapper. Targets a profile wrapper by its id.
  shortcutWrapperByName = lib.listToAttrs (map (shortcut:
    lib.nameValuePair "jira-${shortcut.id}" (pkgs.writeShellApplication {
      name = "jira-${shortcut.id}";
      runtimeEnv = {
        JIRA_SHORTCUT_TARGET = "${wrapperByName."jira-${shortcut.targetId}"}/bin/jira-${shortcut.targetId}";
      };
      text = builtins.readFile ../scripts/jira-shortcut-wrapper.sh;
    }))
  shortcutList);

  profileIds = map (profile: profile.id) profileList;
  shortcutIds = map (shortcut: shortcut.id) shortcutList;
  profileValues = lib.unique (profileIds ++ shortcutIds);
  executableNames = map (value: "jira-${value}") profileValues;

  # Dynamic dispatcher for scripts. Accepts profile ids and shortcuts. The
  # builder passes the id -> executable registry through the environment so the
  # shell body itself stays static and ShellCheck-able.
  dispatcherTargetLines =
    lib.concatMapStrings (
      target: "${target.id}\t${target.executable}\n"
    ) (
      map (profile: {
        id = profile.id;
        executable = "${wrapperByName."jira-${profile.id}"}/bin/jira-${profile.id}";
      })
      profileList
      ++ map (shortcut: {
        id = shortcut.id;
        executable = "${shortcutWrapperByName."jira-${shortcut.id}"}/bin/jira-${shortcut.id}";
      })
      shortcutList
    );

  profileDispatcher = pkgs.writeShellApplication {
    name = "jira-profile";
    runtimeInputs = [cfg.package];
    runtimeEnv = {
      JIRA_PROFILE_TARGETS = dispatcherTargetLines;
      JIRA_PROFILE_VALUES = lib.concatStringsSep " " profileValues;
    };
    text = builtins.readFile ../scripts/jira-profile-dispatcher.sh;
  };

  defaultConfigExport = lib.optionalString (defaultProfile != null) ''
    export JIRA_CONFIG_FILE=${lib.escapeShellArg config.sops.templates.${defaultProfile.templateName}.path}
  '';

  defaultTokenExport = lib.optionalString (defaultProfile != null && defaultProfile.space.tokenSecret != null) ''
    if [[ -r ${lib.escapeShellArg config.sops.secrets.${defaultProfile.space.tokenSecret}.path} ]]; then
      export JIRA_API_TOKEN="$(cat ${lib.escapeShellArg config.sops.secrets.${defaultProfile.space.tokenSecret}.path})"
    fi
  '';

  defaultAuthExport = lib.optionalString (defaultProfile != null) ''
    export JIRA_AUTH_TYPE=${lib.escapeShellArg defaultProfile.space.authType}
  '';

  assertions = [
    {
      assertion = cfg.default == null || builtins.hasAttr cfg.default profiles;
      message = "development.jira-cli.default must name an existing profile id.";
    }
    {
      assertion = lib.all validId (profileIds ++ shortcutIds);
      message = "development.jira-cli org, site, space and project names may only contain A-Z, a-z, 0-9, `_` and `-`.";
    }
    {
      assertion = builtins.length profileIds == builtins.length (lib.unique profileIds);
      message = "development.jira-cli has colliding profile ids; space names must be unique within a site and legacy space names unique at top level.";
    }
    {
      assertion = let
        raw = profileIds ++ shortcutIds;
      in
        builtins.length raw == builtins.length (lib.unique raw);
      message = "development.jira-cli generated `jira-*` executable names collide; rename an org, site, space or project.";
    }
    {
      assertion = let
        metadataExecutables = map (profile: "jira-${profile.id}-metadata") profileList;
        all = executableNames ++ metadataExecutables;
      in
        builtins.length all == builtins.length (lib.unique all);
      message = "development.jira-cli generated `jira-*-metadata` helper names collide with a profile or shortcut executable; rename an org, site, space or project.";
    }
    {
      assertion = !(builtins.elem "profile" profileValues);
      message = "development.jira-cli: a profile named `profile` would collide with the jira-profile dispatcher.";
    }
    {
      assertion = lib.all (orgName: let
        org = cfg.orgs.${orgName};
      in
        lib.all (siteName: let
          site = org.sites.${siteName};
        in
          site.defaultSpace == null || builtins.hasAttr site.defaultSpace site.spaces)
        (lib.attrNames org.sites))
      (lib.attrNames cfg.orgs);
      message = "development.jira-cli.<org>.<site>.defaultSpace must name one of that site's spaces.";
    }
    {
      assertion = lib.all (spaceName: let
        space = cfg.spaces.${spaceName};
      in
        space.defaultProject == null || builtins.hasAttr space.defaultProject space.projects)
      (lib.attrNames cfg.spaces);
      message = "development.jira-cli.<space>.defaultProject must name one of that space's projects.";
    }
    {
      assertion = lib.all (profile:
        (profile.space.server != null) != (profile.space.serverSecret != null))
      profileList;
      message = "development.jira-cli: set exactly one of `server` or `serverSecret` per space (directly or inherited).";
    }
    {
      assertion = lib.all (profile:
        (profile.space.login != null) != (profile.space.loginSecret != null))
      profileList;
      message = "development.jira-cli: set exactly one of `login` or `loginSecret` per space (directly or inherited).";
    }
    {
      assertion = lib.all (profile:
        profile.space.cloudId
        == null
        || (profile.space.installation == "Cloud" && profile.space.authType == "basic"))
      profileList;
      message = "development.jira-cli.<space>.cloudId requires installation = \"Cloud\" and authType = \"basic\" (scoped API token gateway).";
    }
    {
      assertion = let
        bad = lib.concatMap (orgName: let
          org = cfg.orgs.${orgName};
        in
          lib.concatMap (siteName: let
            site = org.sites.${siteName};
          in
            lib.optional (site.spaces == {} && site.defaultSpace != null) "${orgName}/${siteName}")
          (lib.attrNames org.sites))
        (lib.attrNames cfg.orgs);
      in
        bad == [];
      message = "development.jira-cli: a site with `defaultSpace` must define at least one space.";
    }
  ];

  packages =
    [cfg.package]
    ++ lib.attrValues wrapperByName
    ++ lib.attrValues metadataByName
    ++ lib.attrValues shortcutWrapperByName
    ++ [profileDispatcher];

  # Expose the default profile to every shell/agent, not only Bash. The
  # token itself still comes from the secret path in `bashrcExtra`.
  sessionVariables =
    lib.optionalAttrs (defaultProfile != null) {
      JIRA_CONFIG_FILE = config.sops.templates.${defaultProfile.templateName}.path;
      JIRA_AUTH_TYPE = defaultProfile.space.authType;
      JIRA_DEFAULT_PROFILE = cfg.default;
    }
    // lib.optionalAttrs (profileIds != []) {
      JIRA_PROFILES = lib.concatStringsSep " " profileValues;
      JIRA_PROFILE_EXECUTABLES = lib.concatStringsSep " " executableNames;
    };

  completionFile = lib.escapeShellArg "${cfg.package}/share/bash-completion/completions/jira.bash";

  completionRegistrations =
    lib.concatMapStrings (exe: ''
      complete -o default -F _jira_profile_complete ${lib.escapeShellArg exe} 2>/dev/null || true
    '')
    executableNames;
in {
  inherit
    profileList
    profiles
    defaultProfile
    profileIds
    shortcutIds
    profileValues
    executableNames
    secretNames
    renderConfig
    assertions
    packages
    sessionVariables
    defaultConfigExport
    defaultTokenExport
    defaultAuthExport
    completionFile
    completionRegistrations
    ;
}
