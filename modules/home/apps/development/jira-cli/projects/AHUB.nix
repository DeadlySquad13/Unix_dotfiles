{
  config,
  lib,
  namespace,
  ...
}:
# creamsoda / rutube / AHUB
#
# The work Jira is a Server/Data Center instance, so this project uses the
# legacy `spaces.<space>.projects.<key>` shape (profile id `rutube-AHUB`)
# rather than the Atlassian Cloud `orgs.<org>.sites.<site>.spaces.<key>`
# hierarchy. Enable it on a host with:
#
#   development.jira-cli.projects.AHUB.enable = true;
#
# The large metadata block lives in `AHUB-metadata.yaml` and is interpolated
# into `extraConfig`. Refresh it with:
#
#   jira-rutube-AHUB-metadata
#
# then replace the contents of `AHUB-metadata.yaml` and rebuild.
import ../mk-project.nix {
  inherit config lib namespace;

  kind = "legacy";

  name = "AHUB";
  description = "the rutube/AHUB Jira Server project";

  defaults = {
    space = "rutube";
    key = "AHUB";

    # The work Jira project is a classic (company-managed) project.
    spaceType = "classic";

    # The generated metadata block stays in its own file. Interpolating it
    # here lets us prepend project-specific YAML options without editing
    # `AHUB-metadata.yaml`.
    extraConfig = ''
      # Add extra YAML options here; they are emitted before the generated
      # metadata block. Avoid duplicating keys that already exist below.

      ${builtins.readFile ./AHUB-metadata.yaml}
    '';
  };
}
