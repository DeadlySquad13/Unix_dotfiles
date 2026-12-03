#!/usr/bin/env python3
"""Exercise a SOPS-provisioned scoped Jira token with the real `jira` CLI.

Scoped Atlassian API tokens must use the
``https://api.atlassian.com/ex/jira/<cloudId>`` gateway, while browser links
must use the site URL. This script builds a throwaway jira-cli config with:

    server:        https://api.atlassian.com/ex/jira/<cloudId>
    browse_server: https://<site>.atlassian.net
    login:         <jira_personal_login>
    auth_type:     basic
    installation:  Cloud

then runs ``jira`` with ``JIRA_CONFIG_FILE``, ``JIRA_API_TOKEN`` and
``JIRA_AUTH_TYPE``. It never prints the token, and removes the temporary
config (mode 0600) on exit unless ``--keep`` is given.

Usage
-----
    python3 scripts/jira-cli-try.py
    python3 scripts/jira-cli-try.py -- issue view ASDRE-49 --plain
    python3 scripts/jira-cli-try.py -- issue list --project ASDRE --plain
    python3 scripts/jira-cli-try.py --project ASDRE -- project list
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import NoReturn

DEFAULT_VAULT = Path(__file__).resolve().parent.parent / "secrets" / "secrets.yaml"
DEFAULT_SERVER_SECRET = "jira_personal_antiskuf_site_server"
DEFAULT_LOGIN_SECRET = "jira_personal_login"
# Platform-scoped token for the ds13 org; the JPD-only token is
# jira_personal_ds13_org_product_discovery_token.
DEFAULT_TOKEN_SECRET = "jira_personal_ds13_org_token"
DEFAULT_PROJECT = "ASDRE"
TIMEOUT = 30


def die(message: str) -> "NoReturn":
    print(f"jira-cli-try: {message}", file=sys.stderr)
    raise SystemExit(2)


def sops_get(vault: Path, key: str) -> str:
    try:
        proc = subprocess.run(
            ["sops", "-d", "--extract", f'["{key}"]', str(vault)],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        die("`sops` is not on PATH")
    if proc.returncode != 0:
        die(f"sops could not read `{key}`: {proc.stderr.strip()[:300]}")
    value = proc.stdout.strip()
    if not value:
        die(f"SOPS key `{key}` is empty")
    return value


def fetch_cloud_id(site: str) -> str:
    url = site.rstrip("/") + "/_edge/tenant_info"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        die(f"could not read the Cloud ID from {url}: {exc}")
    cloud_id = data.get("cloudId")
    if not cloud_id:
        die(f"{url} did not return a cloudId")
    return cloud_id


def yaml_scalar(value: str) -> str:
    # JSON strings are valid YAML scalars and handle @, :, # safely.
    return json.dumps(value)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run jira-cli against a SOPS token.")
    parser.add_argument("--vault", type=Path, default=DEFAULT_VAULT)
    parser.add_argument("--server-secret", default=DEFAULT_SERVER_SECRET)
    parser.add_argument("--login-secret", default=DEFAULT_LOGIN_SECRET)
    parser.add_argument("--token-secret", default=DEFAULT_TOKEN_SECRET)
    parser.add_argument("--site", help="Override the site URL (default: SOPS secret).")
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    parser.add_argument("--keep", action="store_true", help="Keep the temporary config.")
    parser.add_argument(
        "--proxychains",
        action="store_true",
        help="Run jira through proxychains4 (for a site reachable only via the proxy).",
    )
    parser.add_argument(
        "jira_args",
        nargs=argparse.REMAINDER,
        help="Arguments for jira; default: issue list --project <project> --plain",
    )
    args = parser.parse_args()

    jira = shutil.which("jira")
    if jira is None:
        die("`jira` is not on PATH; enable development.jira-cli or run from a profile that provides it")

    site = (args.site or sops_get(args.vault, args.server_secret)).rstrip("/")
    if not site.startswith(("http://", "https://")):
        site = "https://" + site
    login = sops_get(args.vault, args.login_secret)
    token = sops_get(args.vault, args.token_secret)
    cloud_id = fetch_cloud_id(site)
    gateway = f"https://api.atlassian.com/ex/jira/{cloud_id}"

    config = "\n".join(
        [
            f"server: {yaml_scalar(gateway)}",
            f"browse_server: {yaml_scalar(site)}",
            f"login: {yaml_scalar(login)}",
            "auth_type: basic",
            "installation: Cloud",
            f"project: {yaml_scalar(args.project)}",
            "",
        ]
    )

    workdir = tempfile.mkdtemp(prefix="jira-cli-try-")
    config_path = Path(workdir) / "config.yml"
    fd = os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(config)
    os.chmod(workdir, 0o700)

    jira_args = list(args.jira_args)
    if jira_args and jira_args[0] == "--":
        jira_args = jira_args[1:]
    if not jira_args:
        jira_args = ["issue", "list", "--project", args.project, "--plain"]

    env = dict(os.environ)
    env["JIRA_CONFIG_FILE"] = str(config_path)
    env["JIRA_API_TOKEN"] = token
    env["JIRA_AUTH_TYPE"] = "basic"

    local, _, domain = login.partition("@")
    masked = f"{local[:1]}***@{domain}" if domain else "<no @>"
    print(f"site:    {site}")
    print(f"gateway: {gateway}")
    print(f"login:   {masked}")
    print(f"config:  {config_path}")
    command = [jira, *jira_args]
    if args.proxychains:
        proxychains = shutil.which("proxychains4")
        if proxychains is None:
            die("proxychains4 is not on PATH")
        command = [proxychains, jira, *jira_args]

    prefix = "proxychains4 " if args.proxychains else ""
    print(f"command: {prefix}jira {' '.join(jira_args)}")
    print()

    try:
        return subprocess.run(command, env=env, check=False).returncode
    finally:
        if args.keep:
            print(f"\nkept {config_path}", file=sys.stderr)
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
