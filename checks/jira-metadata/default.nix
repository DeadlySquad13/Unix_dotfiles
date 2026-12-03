{
  pkgs,
  ...
}:
# Runs the stdlib-only metadata helper tests in the Nix sandbox. The tests
# monkeypatch the HTTP layer, so the check does not need network access.
pkgs.runCommand "test-jira-metadata" {
  nativeBuildInputs = [pkgs.python3];
} ''
  set -euo pipefail

  cp ${../../scripts/jira-metadata.py} ./jira-metadata.py
  cp ${../../scripts/test_jira_metadata.py} ./test_jira_metadata.py

  python3 -m py_compile jira-metadata.py test_jira_metadata.py
  python3 test_jira_metadata.py

  mkdir -p "$out"
  touch "$out/ok"
''
