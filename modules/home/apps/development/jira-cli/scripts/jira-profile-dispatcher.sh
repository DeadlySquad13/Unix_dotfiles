# Dispatcher body. `writeShellApplication` adds the shebang and shell options.
# The builder passes the id -> executable registry as newline-separated
# `id<TAB>executable` pairs plus the space-separated display list.
if (( $# < 1 )); then
  printf 'usage: jira-profile <profile-id|shortcut> [jira args...]\n' >&2
  exit 2
fi

profile="$1"
shift

targets=$JIRA_PROFILE_TARGETS
available=$JIRA_PROFILE_VALUES
unset JIRA_PROFILE_TARGETS JIRA_PROFILE_VALUES

while IFS=$'\t' read -r target_id target_executable; do
  if [[ "$profile" == "$target_id" ]]; then
    exec "$target_executable" "$@"
  fi
done <<< "$targets"

printf 'jira: unknown profile %s\n' "$profile" >&2
printf 'available profiles: %s\n' "$available" >&2
exit 2
