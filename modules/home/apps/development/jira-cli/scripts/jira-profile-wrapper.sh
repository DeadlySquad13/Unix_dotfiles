# Wrapper body for a single jira-cli profile. `writeShellApplication` adds the
# shebang and shell options; the builder injects the non-secret values through
# the environment so they never need to be interpolated into escaped Nix text.
config_file=$JIRA_PROFILE_CONFIG_FILE
token_file=$JIRA_PROFILE_TOKEN_FILE
auth_type=$JIRA_PROFILE_AUTH_TYPE
use_proxychains=$JIRA_PROFILE_USE_PROXYCHAINS

unset JIRA_PROFILE_CONFIG_FILE JIRA_PROFILE_TOKEN_FILE JIRA_PROFILE_AUTH_TYPE JIRA_PROFILE_USE_PROXYCHAINS

if [[ -n "$token_file" && -r "$token_file" ]]; then
  JIRA_API_TOKEN="$(cat "$token_file")"
  export JIRA_API_TOKEN
fi
JIRA_CONFIG_FILE="$config_file"
JIRA_AUTH_TYPE="$auth_type"
export JIRA_CONFIG_FILE JIRA_AUTH_TYPE

if [[ -n "$use_proxychains" ]]; then
  exec proxychains4 jira "$@"
fi
exec jira "$@"
