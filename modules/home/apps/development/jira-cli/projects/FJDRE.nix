{
  config,
  lib,
  namespace,
  ...
}:
# ds13 / finding-work / FJDRE
#
# FindingJob_discovery--roadmap-exploring lives on a different site in the
# same ds13 organization. Enable it on a host with:
#
#   development.jira-cli.projects.FJDRE.enable = true;
#
# After the profile is installed, run:
#
#   jira-ds13-finding-work-FJDRE-metadata
#
# and paste the printed `issue:` block into `extraConfig` below, then rebuild.
import ../mk-project.nix {
  inherit config lib namespace;

  name = "FJDRE";
  description = "the ds13/finding-work/FJDRE Jira project";

  defaults = {
    org = "ds13";
    site = "finding-work";
    key = "FJDRE";

    # Preserve the previous effective value: the old host config omitted
    # `spaceType`, which defaulted to classic. Flip to "next-gen" only after
    # confirming the project style in Jira.
    spaceType = "classic";

    # Paste `jira-ds13-finding-work-FJDRE-metadata` output here.
    extraConfig = /* yaml */ ''
      issue:
        types:
          - id: "10001"
            name: "Idea"
            handle: "Idea"
            subtask: false
        fields:
          custom:
            - name: "Idea archived on"
              key: "customfield_10070"
              schema:
                datatype: "datetime"
            - name: "Atlassian project"
              key: "customfield_10071"
              schema:
                datatype: "string"
            - name: "Atlassian project status"
              key: "customfield_10072"
              schema:
                datatype: "string"
            - name: "Insights"
              key: "customfield_10073"
              schema:
                datatype: "number"
            - name: "Comments"
              key: "customfield_10074"
              schema:
                datatype: "number"
            - name: "Linked items"
              key: "customfield_10075"
              schema:
                datatype: "number"
            - name: "Delivery progress"
              key: "customfield_10076"
              schema:
                datatype: "string"
            - name: "Design"
              key: "customfield_10032"
              schema:
                datatype: "array"
                items: "design.field.name"
            - name: "Delivery status"
              key: "customfield_10077"
              schema:
                datatype: "string"
            - name: "Impact"
              key: "customfield_10036"
              schema:
                datatype: "number"
            - name: "Product Area"
              key: "customfield_10060"
              schema:
                datatype: "array"
                items: "option"
            - name: "Category"
              key: "customfield_10062"
              schema:
                datatype: "option"
            - name: "Department"
              key: "customfield_10063"
              schema:
                datatype: "string"
            - name: "Department"
              key: "customfield_10064"
              schema:
                datatype: "string"
            - name: "Flagged"
              key: "customfield_10021"
              schema:
                datatype: "array"
                items: "option"
            - name: "Goals"
              key: "customfield_10067"
              schema:
                datatype: "array"
                items: "Goals"
            - name: "Idea archived"
              key: "customfield_10068"
              schema:
                datatype: "option"
            - name: "Idea archived by"
              key: "customfield_10069"
              schema:
                datatype: "array"
                items: "user"
            - name: "Rank"
              key: "customfield_10019"
              schema:
                datatype: "any"
            - name: "Spec ready"
              key: "customfield_10050"
              schema:
                datatype: "number"
            - name: "Designs ready"
              key: "customfield_10051"
              schema:
                datatype: "number"
            - name: "Project start"
              key: "customfield_10052"
              schema:
                datatype: "string"
            - name: "Project target"
              key: "customfield_10053"
              schema:
                datatype: "string"
            - name: "Speciality"
              key: "customfield_10054"
              schema:
                datatype: "option"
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
            - name: "Start date"
              key: "customfield_10015"
              schema:
                datatype: "date"
            - name: "Documents"
              key: "customfield_10059"
              schema:
                datatype: "string"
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
            - name: "Atlassian Project"
              key: "customfield_10167"
              schema:
                datatype: "atlas-project"
            - name: "Agent Sessions"
              key: "customfield_10200"
              schema:
                datatype: "array"
                items: "admin.customfield.type.agent.sessions.name"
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
