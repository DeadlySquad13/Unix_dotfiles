# Read-only metadata helper body. `writeShellApplication` adds the shebang and
# shell options; the builder injects the non-secret values through the
# environment. The token is read from its 0400 file at runtime only.
config_file=$JIRA_METADATA_CONFIG_FILE
token_file=$JIRA_METADATA_TOKEN_FILE
auth_type=$JIRA_METADATA_AUTH_TYPE
use_proxychains=$JIRA_METADATA_USE_PROXYCHAINS
metadata_script=$JIRA_METADATA_SCRIPT

unset JIRA_METADATA_CONFIG_FILE JIRA_METADATA_TOKEN_FILE JIRA_METADATA_AUTH_TYPE JIRA_METADATA_USE_PROXYCHAINS JIRA_METADATA_SCRIPT

if [[ -n "$token_file" && -r "$token_file" ]]; then
  JIRA_API_TOKEN="$(cat "$token_file")"
  export JIRA_API_TOKEN
fi
JIRA_CONFIG_FILE="$config_file"
JIRA_AUTH_TYPE="$auth_type"
export JIRA_CONFIG_FILE JIRA_AUTH_TYPE

if [[ ! -r "$config_file" ]]; then
  printf 'jira: cannot read %s; is the sops template rendered?\n' "$config_file" >&2
  exit 1
fi

server=$(yq -r '.server // ""' "$config_file")
login=$(yq -r '.login // ""' "$config_file")
project=$(yq -r '.project.key // ""' "$config_file")
insecure=$(yq -r '.insecure // false' "$config_file")

# A missing/placeholder sops template would make the HTTP calls fail
# with a confusing error; fail fast instead.
if [[ -z "$server" || -z "$login" || -z "$project" ]]; then
  printf 'jira: missing server/login/project in %s; is the sops template rendered?\n' "$config_file" >&2
  exit 1
fi
case "$auth_type" in
  basic | bearer) ;;
  mtls)
    printf 'jira: the metadata helper cannot drive mTLS cert prompts; run "jira init" manually.\n' >&2
    exit 1
    ;;
  cf-access)
    printf 'jira: the metadata helper cannot complete the Cloudflare Access flow; use jira.py or jira-cli interactively.\n' >&2
    exit 1
    ;;
  *)
    printf 'jira: unsupported auth type %s in %s\n' "$auth_type" "$config_file" >&2
    exit 1
    ;;
esac

args=(
  --server "$server"
  --login "$login"
  --project "$project"
  --auth-type "$auth_type"
)
if [[ "$insecure" == "true" ]]; then
  args+=(--insecure)
fi
if [[ "${JIRA_METADATA_DIAGNOSE:-}" == "1" ]]; then
  args+=(--diagnose)
fi

# Paste-ready block: `extraConfig` is appended at top level, so the
# `issue:` key must be included for the metadata to nest correctly.
if [[ -n "$use_proxychains" ]]; then
  exec proxychains4 python3 "$metadata_script" "${args[@]}"
fi
exec python3 "$metadata_script" "${args[@]}"
