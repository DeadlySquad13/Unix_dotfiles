{
  config,
  lib,
  namespace,
  ...
}:
# ds13 / antiskuf / ASDRE
#
# AntiSkuf_discovery--roadmap-exploration is a Jira Product Discovery
# (team-managed) space. Enable it on a host with:
#
#   development.jira-cli.projects.ASDRE.enable = true;
#
# After the profile is installed, run:
#
#   jira-ds13-antiskuf-ASDRE-metadata
#
# and paste the printed `issue:` block into `extraConfig` below, then rebuild.
import ../mk-project.nix {
  inherit config lib namespace;

  name = "ASDRE";
  description = "the ds13/antiskuf/ASDRE Jira Product Discovery space";

  defaults = {
    org = "ds13";
    site = "antiskuf";
    key = "ASDRE";

    # JPD spaces are team-managed.
    spaceType = "next-gen";

    # Paste `jira-ds13-antiskuf-ASDRE-metadata` output here.
    extraConfig =
      /*
      yaml
      */
      ''
        issue:
          types:
            - id: "10001"
              name: "Idea"
              handle: "Idea"
              subtask: false
          fields:
            custom:
              - name: "Atlassian Project"
                key: "customfield_10192"
                schema:
                  datatype: "atlas-project"
              - name: "Impact"
                key: "customfield_10036"
                schema:
                  datatype: "number"
              - name: "Agent Sessions"
                key: "customfield_10225"
                schema:
                  datatype: "array"
                  items: "admin.customfield.type.agent.sessions.name"
              - name: "Product Area"
                key: "customfield_10060"
                schema:
                  datatype: "array"
                  items: "option"
              - name: "Goals"
                key: "customfield_10062"
                schema:
                  datatype: "array"
                  items: "Goals"
              - name: "Flagged"
                key: "customfield_10021"
                schema:
                  datatype: "array"
                  items: "option"
              - name: "Linked items"
                key: "customfield_10100"
                schema:
                  datatype: "number"
              - name: "Delivery progress"
                key: "customfield_10101"
                schema:
                  datatype: "string"
              - name: "Delivery status"
                key: "customfield_10102"
                schema:
                  datatype: "string"
              - name: "Rank"
                key: "customfield_10019"
                schema:
                  datatype: "any"
              - name: "Idea archived"
                key: "customfield_10093"
                schema:
                  datatype: "option"
              - name: "Idea archived by"
                key: "customfield_10094"
                schema:
                  datatype: "array"
                  items: "user"
              - name: "Spec ready"
                key: "customfield_10050"
                schema:
                  datatype: "number"
              - name: "Designs ready"
                key: "customfield_10051"
                schema:
                  datatype: "number"
              - name: "Idea archived on"
                key: "customfield_10095"
                schema:
                  datatype: "datetime"
              - name: "Atlassian project"
                key: "customfield_10096"
                schema:
                  datatype: "string"
              - name: "Project start"
                key: "customfield_10052"
                schema:
                  datatype: "string"
              - name: "Atlassian project status"
                key: "customfield_10097"
                schema:
                  datatype: "string"
              - name: "Project target"
                key: "customfield_10053"
                schema:
                  datatype: "string"
              - name: "Category"
                key: "customfield_10054"
                schema:
                  datatype: "option"
              - name: "Insights"
                key: "customfield_10098"
                schema:
                  datatype: "number"
              - name: "Comments"
                key: "customfield_10099"
                schema:
                  datatype: "number"
              - name: "Value"
                key: "customfield_10055"
                schema:
                  datatype: "number"
              - name: "Effort"
                key: "customfield_10056"
                schema:
                  datatype: "number"
              - name: "Idea short description"
                key: "customfield_10057"
                schema:
                  datatype: "string"
              - name: "Confidence"
                key: "customfield_10058"
                schema:
                  datatype: "number"
              - name: "Documents"
                key: "customfield_10059"
                schema:
                  datatype: "string"
              - name: "Start date"
                key: "customfield_10015"
                schema:
                  datatype: "date"
              - name: "Customer segments"
                key: "customfield_10049"
                schema:
                  datatype: "array"
                  items: "option"
              - name: "Goal"
                key: "customfield_10042"
                schema:
                  datatype: "array"
                  items: "option"
              - name: "Roadmap"
                key: "customfield_10043"
                schema:
                  datatype: "option"
              - name: "Development"
                key: "customfield_10000"
                schema:
                  datatype: "any"
              - name: "Team"
                key: "customfield_10001"
                schema:
                  datatype: "team"
              - name: "Teams"
                key: "customfield_10047"
                schema:
                  datatype: "array"
                  items: "option"
              - name: "Impact score"
                key: "customfield_10048"
                schema:
                  datatype: "number"
      '';
  };
}
