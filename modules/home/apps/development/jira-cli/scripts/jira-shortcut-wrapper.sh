# Shortcut wrapper body. The builder injects the target profile executable;
# unset it before exec so the target sees the same environment as before.
target=$JIRA_SHORTCUT_TARGET
unset JIRA_SHORTCUT_TARGET
exec "$target" "$@"
