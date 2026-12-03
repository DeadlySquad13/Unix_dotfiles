#!/usr/bin/env python3
"""Read-only probe for the personal Jira site.

Why
---
We do not yet know whether the personal site is Atlassian Cloud (email + API
token, ``basic``) or Jira Data Center/Server (PAT, ``bearer``), nor which
projects under the ``ds13`` organization are Jira Product Discovery (JPD)
spaces. This script answers those questions empirically instead of guessing.

What it does
------------
* Resolves the server/login/token from the SOPS vault (``secrets/secrets.yaml``)
  or from ``JIRA_SERVER``/``JIRA_LOGIN``/``JIRA_TOKEN``.
* Tests ``basic`` and ``bearer`` against ``/rest/api/3/myself`` and
  ``/rest/api/3/project/search``.
* Reads ``/rest/api/3/serverInfo`` to report Cloud vs Data Center.
* Lists projects with ``key``/``name``/``projectTypeKey``/``style`` and their
  issue types, flagging likely JPD spaces (``product*`` type or an ``Idea``
  issue type).
* Checks the v3 search endpoint (``/rest/api/3/search/jql``) and the legacy
  fallback (``/rest/api/3/search``) for one issue per project.

Safety
------
* Only ``GET`` requests.
* The token and the ``Authorization`` header are never printed.
* Stdlib-only, so it runs on the host without the pixi/projen environment.

If the site is only reachable through a proxy, run the whole probe under
``proxychains4`` (it preloads libproxychains into Python)::

    proxychains4 python3 scripts/jira-probe.py

Usage
-----
    python3 scripts/jira-probe.py
    python3 scripts/jira-probe.py --project ABC --project XYZ
    python3 scripts/jira-probe.py --json > /tmp/jira-probe.json

Exit codes: 0 probe completed, 2 configuration/decryption failure.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, NoReturn

DESCRIPTION = "Read-only probe for the personal Jira site."

DEFAULT_VAULT = Path(__file__).resolve().parent.parent / "secrets" / "secrets.yaml"

DEFAULT_SERVER_SECRET = "jira_personal_antiskuf_site_server"
DEFAULT_LOGIN_SECRET = "jira_personal_login"
DEFAULT_TOKEN_SECRET = "jira_personal_ds13_org_token"

TIMEOUT = 30
MAX_PROJECTS = 500


def die(message: str) -> "NoReturn":
    print(f"jira-probe: {message}", file=sys.stderr)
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
        die("`sops` is not on PATH; install it or export JIRA_SERVER/JIRA_LOGIN/JIRA_TOKEN")
    if proc.returncode != 0:
        die(f"sops could not read `{key}` from {vault}: {proc.stderr.strip()[:300]}")
    value = proc.stdout.strip()
    if not value:
        die(f"SOPS key `{key}` is empty")
    return value


def load_credentials(args: argparse.Namespace) -> tuple[str, str, str]:
    server = os.environ.get("JIRA_SERVER") or sops_get(args.vault, args.server_secret)
    login = os.environ.get("JIRA_LOGIN") or sops_get(args.vault, args.login_secret)
    token = os.environ.get("JIRA_TOKEN") or sops_get(args.vault, args.token_secret)
    if not server.startswith(("http://", "https://")):
        server = "https://" + server
    return server.rstrip("/"), login, token


def auth_header(scheme: str, login: str, token: str) -> str:
    if scheme == "basic":
        raw = f"{login}:{token}".encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")
    return "Bearer " + token


def fetch_cloud_id(server: str, context: ssl.SSLContext | None = None) -> str | None:
    """Read the public Cloud ID from the site's _edge/tenant_info endpoint."""
    url = server.rstrip("/") + "/_edge/tenant_info"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT, context=context) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        return data.get("cloudId")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def token_kind(token: str) -> str:
    """Classify by well-known prefix without revealing the secret."""
    if token.startswith("ATATT"):
        return "atlassian-api-token"
    if token.startswith("eyJ"):
        return "jwt-oauth-token"
    if token.startswith("ATBB"):
        return "atlassian-oauth-token"
    return "unknown"


def brief(body: str, limit: int = 300) -> str:
    """Return only Atlassian error fields, never a full response body."""
    try:
        data = json.loads(body)
    except ValueError:
        return body.strip()[:limit]
    if isinstance(data, dict):
        picked = {k: data[k] for k in ("errorMessages", "errors", "message") if k in data}
        if picked:
            return json.dumps(picked)[:limit]
    return body.strip()[:limit]


class Client:
    def __init__(
        self, server: str, login: str, token: str, context: ssl.SSLContext | None = None
    ) -> None:
        self.server = server
        self.login = login
        self.token = token
        self.context = context
        self.scheme: str | None = None
        self.last_error_headers: dict[str, str] = {}

    def get(self, path: str, scheme: str | None = None) -> tuple[int, str]:
        scheme = scheme or self.scheme or "basic"
        req = urllib.request.Request(self.server + path)
        req.add_header("Accept", "application/json")
        req.add_header("Authorization", auth_header(scheme, self.login, self.token))
        req.add_header("User-Agent", "jira-probe/1")
        self.last_error_headers = {}
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=self.context) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            self.last_error_headers = {
                key: value
                for key, value in exc.headers.items()
                if key.lower() in ("www-authenticate", "x-seraph-loginreason")
            }
            return exc.code, exc.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return 0, str(exc)

    def json_get(self, path: str) -> tuple[int, Any, str]:
        code, body = self.get(path)
        if code != 200:
            return code, None, brief(body)
        try:
            return code, json.loads(body), ""
        except ValueError:
            return code, None, "response was not JSON"


def pick_scheme(
    client: Client,
) -> tuple[str | None, dict[str, dict[str, int]], dict[str, dict[str, str]]]:
    """Find the auth scheme the site accepts, without assuming /myself scope."""
    results: dict[str, dict[str, int]] = {}
    headers: dict[str, dict[str, str]] = {}
    # Only /myself is a reliable auth signal. Several Jira endpoints
    # (project/search, and on some sites user/search) answer anonymously with
    # 200, so they must not decide whether the credentials were accepted.
    auth_probes = ("myself",)
    probes = {
        "myself": "/rest/api/3/myself",
        "user_search": "/rest/api/3/user/search?query=a&maxResults=1",
        "project_search": "/rest/api/3/project/search?maxResults=1",
    }
    for scheme in ("basic", "bearer"):
        results[scheme] = {}
        for name, path in probes.items():
            code, _ = client.get(path, scheme=scheme)
            results[scheme][name] = code
            if code in (401, 403) and client.last_error_headers:
                headers[f"{scheme}:{name}"] = client.last_error_headers
    for scheme in ("basic", "bearer"):
        if any(
            200 <= results[scheme].get(name, 0) < 300 for name in auth_probes
        ):
            return scheme, results, headers
    return None, results, headers


def list_projects(client: Client) -> tuple[list[dict[str, Any]], str]:
    projects: list[dict[str, Any]] = []
    start = 0
    while start < MAX_PROJECTS:
        code, body = client.get(
            f"/rest/api/3/project/search?startAt={start}&maxResults=50"
        )
        if code != 200:
            return projects, f"HTTP {code}: {brief(body)}"
        try:
            data = json.loads(body)
        except ValueError:
            return projects, "project/search was not JSON"
        values = data.get("values") or []
        projects.extend(values)
        if data.get("isLast", True) or not values:
            break
        start += len(values)
    return projects, ""


def project_diagnostics(client: Client) -> dict[str, Any]:
    """Show what the different project endpoints return, including totals."""
    paths = {
        "search": "/rest/api/3/project/search?startAt=0&maxResults=50",
        "all": "/rest/api/3/project",
        "recent": "/rest/api/3/project/recent",
    }
    out: dict[str, Any] = {}
    for name, path in paths.items():
        code, body = client.get(path)
        entry: dict[str, Any] = {"status": code}
        if code == 200:
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            if isinstance(data, dict):
                for field in ("startAt", "maxResults", "total", "isLast"):
                    if field in data:
                        entry[field] = data[field]
                entry["values"] = len(data.get("values") or [])
            elif isinstance(data, list):
                entry["values"] = len(data)
        else:
            entry["error"] = brief(body)
        out[name] = entry
    return out


def project_detail(client: Client, key: str) -> tuple[int, dict[str, Any] | None, str]:
    quoted = urllib.parse.quote(key, safe="")
    return client.json_get(f"/rest/api/3/project/{quoted}")


def probe_search(client: Client, key: str) -> dict[str, Any]:
    jql = urllib.parse.quote(f'project = "{key}" ORDER BY created DESC')
    fields = "key,summary,status,issuetype"
    paths = {
        "v3_search_jql": f"/rest/api/3/search/jql?jql={jql}&maxResults=1&fields={fields}",
        "v3_search_legacy": f"/rest/api/3/search?jql={jql}&maxResults=1&fields={fields}",
    }
    out: dict[str, Any] = {}
    for name, path in paths.items():
        code, data, error = client.json_get(path)
        entry: dict[str, Any] = {"status": code}
        if code == 200 and isinstance(data, dict):
            issues = data.get("issues") or []
            entry["issues"] = len(issues)
            if issues:
                first = issues[0]
                entry["first"] = {
                    "key": first.get("key"),
                    "type": ((first.get("fields") or {}).get("issuetype") or {}).get("name"),
                    "status": ((first.get("fields") or {}).get("status") or {}).get("name"),
                }
        elif error:
            entry["error"] = error
        out[name] = entry
    return out


def looks_like_jpd(project: dict[str, Any], issue_types: list[str]) -> bool:
    type_key = str(project.get("projectTypeKey") or "").lower()
    return "product" in type_key or "idea" in {name.lower() for name in issue_types}


def main() -> int:
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("--vault", type=Path, default=DEFAULT_VAULT)
    parser.add_argument(
        "--server",
        help="Override the server URL, e.g. to test another site with the same token.",
    )
    parser.add_argument("--server-secret", default=DEFAULT_SERVER_SECRET)
    parser.add_argument("--login-secret", default=DEFAULT_LOGIN_SECRET)
    parser.add_argument("--token-secret", default=DEFAULT_TOKEN_SECRET)
    parser.add_argument(
        "--project",
        action="append",
        default=[],
        help="Only detail/search these project keys (repeatable).",
    )
    parser.add_argument(
        "--issue",
        action="append",
        default=[],
        help="Fetch these issue keys directly, e.g. --issue ASDRE-49 (repeatable).",
    )
    parser.add_argument(
        "--debug-auth",
        action="store_true",
        help="Print masked login and token length/fingerprint (never the token).",
    )
    parser.add_argument("--max-detail", type=int, default=40)
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Skip TLS verification (only for a self-signed Data Center instance).",
    )
    parser.add_argument("--json", action="store_true", help="Emit a machine-readable summary.")
    args = parser.parse_args()

    server, login, token = load_credentials(args)
    if args.server:
        server = args.server.rstrip("/")
        if not server.startswith(("http://", "https://")):
            server = "https://" + server

    context = None
    if args.insecure:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    site = server
    gateway: str | None = None
    cloud_id: str | None = None

    client = Client(server, login, token, context=context)
    scheme, auth_results, auth_headers = pick_scheme(client)
    host = urllib.parse.urlparse(site).hostname or ""
    if scheme is None and host.endswith(".atlassian.net"):
        # Scoped API tokens must use the api.atlassian.com/ex/jira/<cloudId>
        # gateway, not the site URL. Try that before giving up.
        cloud_id = fetch_cloud_id(site, context)
        if cloud_id:
            gateway = f"https://api.atlassian.com/ex/jira/{cloud_id}"
            client.server = gateway
            scheme, auth_results, auth_headers = pick_scheme(client)
    if scheme is None:
        print(
            "No authenticated scheme worked; continuing with basic for diagnostics.",
            file=sys.stderr,
        )
        print(json.dumps(auth_results, indent=2), file=sys.stderr)
        print(
            "A 401 here is a credentials/account mismatch (or an org API-token "
            "policy), not a missing scope (which is normally 403).",
            file=sys.stderr,
        )
    client.scheme = scheme or "basic"

    info_code, info, info_error = client.json_get("/rest/api/3/serverInfo")
    me_code, me, me_error = client.json_get("/rest/api/3/myself")

    projects, projects_error = list_projects(client)
    project_endpoints = project_diagnostics(client)

    wanted = set(args.project)
    detail: dict[str, Any] = {}
    for project in projects[: args.max_detail]:
        key = project.get("key")
        if not key:
            continue
        code, data, error = project_detail(client, key)
        issue_types = []
        if code == 200 and isinstance(data, dict):
            issue_types = [t.get("name") for t in data.get("issueTypes") or [] if t.get("name")]
        detail[key] = {
            "status": code,
            "issue_types": issue_types,
            "jpd": looks_like_jpd(project, [t for t in issue_types if t]),
            "error": error or None,
        }
    for key in wanted - set(detail):
        code, data, error = project_detail(client, key)
        issue_types = []
        if code == 200 and isinstance(data, dict):
            issue_types = [t.get("name") for t in data.get("issueTypes") or [] if t.get("name")]
        detail[key] = {
            "status": code,
            "issue_types": issue_types,
            "jpd": "idea" in {t.lower() for t in issue_types},
            "error": error or None,
        }

    search_keys = wanted or [
        key for key, value in detail.items() if value.get("jpd")
    ][:5] or [p.get("key") for p in projects[:3] if p.get("key")]
    search = {key: probe_search(client, key) for key in search_keys if key}

    issue_results: dict[str, Any] = {}
    for issue_key in args.issue:
        quoted = urllib.parse.quote(issue_key, safe="")
        code, data, error = client.json_get(f"/rest/api/3/issue/{quoted}")
        fields = (data or {}).get("fields") if isinstance(data, dict) else {}
        issue_results[issue_key] = {
            "status": code,
            "summary": (fields or {}).get("summary"),
            "type": ((fields or {}).get("issuetype") or {}).get("name"),
            "project": ((fields or {}).get("project") or {}).get("key"),
            "error": error or None,
        }

    summary = {
        "site": site,
        "gateway": gateway,
        "cloud_id": cloud_id,
        "server": client.server,
        "server_host": urllib.parse.urlparse(client.server).netloc,
        "auth_scheme": scheme,
        "auth_probe": auth_results,
        "auth_error_headers": auth_headers,
        "server_info": {
            "status": info_code,
            "deployment_type": (info or {}).get("deploymentType") if isinstance(info, dict) else None,
            "version": (info or {}).get("version") if isinstance(info, dict) else None,
            "base_url": (info or {}).get("baseUrl") if isinstance(info, dict) else None,
            "error": info_error or None,
        },
        "myself": {
            "status": me_code,
            "display_name": (me or {}).get("displayName") if isinstance(me, dict) else None,
            "account_id": (me or {}).get("accountId") if isinstance(me, dict) else None,
            "active": (me or {}).get("active") if isinstance(me, dict) else None,
            "time_zone": (me or {}).get("timeZone") if isinstance(me, dict) else None,
            "error": me_error or None,
        },
        "projects": [
            {
                "key": p.get("key"),
                "name": p.get("name"),
                "project_type_key": p.get("projectTypeKey"),
                "style": p.get("style"),
                "simplified": p.get("simplified"),
            }
            for p in projects
        ],
        "projects_error": projects_error or None,
        "project_endpoints": project_endpoints,
        "detail": detail,
        "search": search,
        "issues": issue_results,
    }

    if args.debug_auth:
        local, _, domain = login.partition("@")
        masked = f"{local[:1]}***@{domain}" if domain else f"<no @; len={len(login)}>"
        flags = []
        if token != token.strip():
            flags.append("surrounding-whitespace")
        if token[:1] in "\"'":
            flags.append("leading-quote")
        if token[-1:] in "\"'":
            flags.append("trailing-quote")
        if any(ch.isspace() for ch in token):
            flags.append("internal-whitespace")
        summary["debug_auth"] = {
            "login_masked": masked,
            "login_len": len(login),
            "token_len": len(token),
            "token_kind": token_kind(token),
            "token_sha256_8": hashlib.sha256(token.encode("utf-8")).hexdigest()[:8],
            "flags": flags,
        }

    if args.json:
        json.dump(summary, sys.stdout, indent=2)
        print()
        return 0

    print(f"site:        {site}")
    if gateway:
        print(f"gateway:     {gateway}")
    print(f"server:      {client.server}")
    print(f"auth:        {scheme or 'none'}  (probe {auth_results})")
    if auth_headers:
        print(f"auth errors: {json.dumps(auth_headers)}")
    si = summary["server_info"]
    print(
        f"serverInfo:  HTTP {si['status']}  deploymentType={si['deployment_type']}  "
        f"version={si['version']}  baseUrl={si['base_url']}"
        + (f"  error={si['error']}" if si["error"] else "")
    )
    me = summary["myself"]
    print(
        f"myself:      HTTP {me['status']}  displayName={me['display_name']}  "
        f"accountId={me['account_id']}  active={me['active']}"
        + (f"  error={me['error']}" if me["error"] else "")
    )
    print()
    print(f"projects ({len(projects)}):")
    for p in summary["projects"]:
        d = detail.get(p["key"], {})
        flag = " JPD" if d.get("jpd") else ""
        print(
            f"  {p['key']:<12} {p['name']:<40} "
            f"type={p['project_type_key']} style={p['style']} "
            f"simplified={p['simplified']}{flag}"
        )
    if projects_error:
        print(f"  ! {projects_error}")
    print("project endpoints:")
    for name, entry in project_endpoints.items():
        fields = " ".join(
            f"{k}={v}" for k, v in entry.items() if k not in ("status", "error")
        )
        error = f"  error={entry['error']}" if entry.get("error") else ""
        print(f"  {name:<7} HTTP {entry['status']} {fields}{error}")
    if not projects:
        print(
            "  ! no projects visible on this site; if you expected some, the token "
            "may be scoped to another site/org. Re-run with --server https://<site>."
        )
    print()
    if args.debug_auth:
        d = summary["debug_auth"]
        print()
        print(
            f"credentials: login={d['login_masked']} login_len={d['login_len']} "
            f"token_len={d['token_len']} token_kind={d['token_kind']} "
            f"token_sha256_8={d['token_sha256_8']} flags={d['flags'] or '-'}"
        )
    print()
    print("issue types / search:")
    for key, d in detail.items():
        print(
            f"  {key}: HTTP {d.get('status')} "
            f"types={', '.join(d.get('issue_types') or []) or '-'}"
        )
        for name, entry in search.get(key, {}).items():
            first = entry.get("first")
            tail = ""
            if first:
                tail = f" first={first['key']} type={first['type']} status={first['status']}"
            print(f"      {name}: HTTP {entry['status']} issues={entry.get('issues', '?')}{tail}")
    if issue_results:
        print()
        print("direct issue reads:")
        for key, d in issue_results.items():
            print(
                f"  {key}: HTTP {d['status']} project={d['project']} "
                f"type={d['type']} summary={d['summary']}"
                + (f"  error={d['error']}" if d["error"] else "")
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
