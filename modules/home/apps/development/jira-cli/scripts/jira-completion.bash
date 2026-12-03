# jira-cli: per-profile config + token wiring.
# Profiles are PATH executables generated from
# `@NAMESPACE@.development.jira-cli`; this block only exports the
# default profile and shell-completion metadata.

@DEFAULT_CONFIG_EXPORT@
@DEFAULT_TOKEN_EXPORT@
@DEFAULT_AUTH_EXPORT@

# Complete `--profile` from the Nix-generated registry (ids only; no
# PATH scan, no secrets).
_jira_search_complete() {
  local cur prev
  cur="${COMP_WORDS[COMP_CWORD]}"
  prev="${COMP_WORDS[COMP_CWORD-1]}"

  case "$prev" in
    --profile)
      COMPREPLY=( $(compgen -W "${JIRA_PROFILES:-}" -- "$cur") )
      return 0
      ;;
  esac

  case "$cur" in
    --profile=*)
      local value="${cur#--profile=}"
      COMPREPLY=( $(compgen -W "${JIRA_PROFILES:-}" -- "$value") )
      COMPREPLY=( "${COMPREPLY[@]/#/--profile=}" )
      return 0
      ;;
    -*)
      return 0
      ;;
  esac

  if (( COMP_CWORD == 1 )); then
    COMPREPLY=( $(compgen -W "search list view comments open edit copy profiles refresh" -- "$cur") )
    return 0
  fi

  return 1
}
complete -F _jira_search_complete jira-search jira.py 2>/dev/null || true

# Subcommand completion for the generated jira-* profile wrappers.
# The cobra completion file shipped by jira-cli is command-name
# agnostic (it invokes __completeNoDesc via the first word), so one
# lazily-loaded function serves every wrapper. Registration uses the
# Nix-known executable names instead of JIRA_PROFILE_EXECUTABLES to
# avoid .bashrc vs hm-session-vars.sh ordering problems.
_jira_profile_complete() {
  if ! declare -F __start_jira >/dev/null 2>&1; then
    local completion=@JIRA_COMPLETION_FILE@
    [[ -r "$completion" ]] && . "$completion"
  fi
  __start_jira "$@"
}
@JIRA_COMPLETE_REGISTRATIONS@
