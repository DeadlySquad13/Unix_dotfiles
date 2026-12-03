#!/usr/bin/env python3
"""Fetch jira-cli ``issue`` metadata without running ``jira init``.

Why
---
``jira init`` does much more than read the create screen: it resolves
``/myself`` (``read:jira-user``), lists every project, asks the Agile board API
(``/rest/agile/1.0/board``, which needs Jira Software scopes and does not exist
for Jira Product Discovery spaces), then reads create metadata. A scoped token
that can run ``jira issue list`` may still fail any of those extra calls with a
``401 Unauthorized``. The failure is reported as one generic "unexpected
response", so it is hard to know which endpoint denied the token.

This helper only calls the endpoints needed to populate ``issue.types`` and
``issue.fields.custom``. It tries the current Cloud create-meta endpoint first,
then the legacy ``createmeta``, then the project detail endpoint as a last
resort. Custom fields come from ``/field``; if that call is denied the helper
still emits usable issue types.

It never prints the token, the ``Authorization`` header, or a response body.

Usage
-----
The Nix ``jira-<profile>-metadata`` wrapper already exports ``JIRA_API_TOKEN``
and reads server/login/project/auth type from the rendered profile config::

    jira-ds13-antiskuf-ASDRE-metadata

Manual use (the values normally come from the profile config)::

    JIRA_API_TOKEN=... python3 scripts/jira-metadata.py \
      --server https://api.atlassian.com/ex/jira/<cloudId> \
      --login you@example.com --project ASDRE

``--diagnose`` prints per-endpoint HTTP statuses to stderr. It is safe to paste
into a bug report: it contains no secret material.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

DEFAULT_TIMEOUT = 30
MAX_ISSUE_TYPES = 50

EPIC_NAME = "epic name"
EPIC_LINK = "epic link"


class MetadataError(RuntimeError):
    """The REST API did not return enough metadata to write a config."""


def _brief(body: str, limit: int = 300) -> str:
    """Return only Atlassian error fields, never the whole response body."""
    try:
        data = json.loads(body)
    except ValueError:
        return body.strip()[:limit]
    if isinstance(data, dict):
        picked = {k: data[k] for k in ("errorMessages", "errors", "message") if k in data}
        if picked:
            return json.dumps(picked)[:limit]
    return body.strip()[:limit]


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _yaml_scalar(value: str) -> str:
    """JSON strings are valid YAML scalars and handle @, :, # safely."""
    return json.dumps(value)


def _auth_header(auth_type: str, login: str, token: str) -> str:
    if auth_type == "bearer":
        return f"Bearer {token}"
    if auth_type == "basic":
        raw = f"{login}:{token}".encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")
    raise MetadataError(
        f"unsupported auth type {auth_type!r}; this helper handles basic and bearer only"
    )


@dataclass
class Attempt:
    label: str
    path: str
    status: int
    error: str = ""


@dataclass
class Api:
    server: str
    login: str
    token: str
    auth_type: str = "basic"
    insecure: bool = False
    timeout: int = DEFAULT_TIMEOUT
    attempts: list[Attempt] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.server = self.server.rstrip("/")
        self.auth_type = self.auth_type.lower()
        if not self.server:
            raise MetadataError("server URL is empty")
        if not self.token:
            raise MetadataError(
                "JIRA_API_TOKEN is empty; is the token secret exported by the profile wrapper?"
            )
        self._context = None
        if self.insecure:
            self._context = ssl.create_default_context()
            self._context.check_hostname = False
            self._context.verify_mode = ssl.CERT_NONE
        self._authorization = _auth_header(self.auth_type, self.login, self.token)

    def request(self, label: str, path: str) -> tuple[int, Any, str]:
        url = self.server + path
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("Authorization", self._authorization)
        req.add_header("User-Agent", "jira-metadata/1")
        try:
            with urllib.request.urlopen(
                req, timeout=self.timeout, context=self._context
            ) as resp:
                status = resp.status
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            status = exc.code
            body = exc.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self.attempts.append(Attempt(label, path, 0, str(exc)))
            return 0, None, str(exc)

        error = "" if 200 <= status < 300 else _brief(body)
        self.attempts.append(Attempt(label, path, status, error))
        if not 200 <= status < 300:
            return status, None, error
        try:
            return status, json.loads(body), ""
        except ValueError:
            return status, None, "response was not JSON"


def _issue_type_from(raw: dict[str, Any]) -> dict[str, Any] | None:
    issue_id = str(raw.get("id") or "").strip()
    name = str(raw.get("name") or "").strip()
    if not issue_id or not name:
        return None
    handle = str(raw.get("untranslatedName") or raw.get("handle") or "").strip()
    return {
        "id": issue_id,
        "name": name,
        "handle": handle,
        "subtask": bool(raw.get("subtask", False)),
    }


def _dedupe_types(candidates: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for raw in candidates:
        issue_type = _issue_type_from(raw)
        if issue_type is None or issue_type["id"] in seen:
            continue
        seen.add(issue_type["id"])
        out.append(issue_type)
        if len(out) >= MAX_ISSUE_TYPES:
            break
    return out


def _types_from_new_createmeta(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        values = data.get("values") or data.get("issueTypes") or []
        if isinstance(values, list):
            return _dedupe_types(values)
    return []


def _types_from_legacy_createmeta(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        projects = data.get("projects") or []
        if isinstance(projects, list) and projects:
            issue_types = projects[0].get("issuetypes") or []
            if isinstance(issue_types, list):
                return _dedupe_types(issue_types)
    return []


def _types_from_project(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict):
        issue_types = data.get("issueTypes") or []
        if isinstance(issue_types, list):
            return _dedupe_types(issue_types)
    return []


def fetch_issue_types(api: Api, project: str) -> tuple[list[dict[str, Any]], str]:
    """Return issue types and the endpoint label that served them."""
    encoded = _quote(project)
    candidates: Sequence[tuple[str, str, Any]] = (
        (
            "createmeta/v3",
            f"/rest/api/3/issue/createmeta/{encoded}/issuetypes?maxResults={MAX_ISSUE_TYPES}",
            _types_from_new_createmeta,
        ),
        (
            "createmeta/v2",
            f"/rest/api/2/issue/createmeta?projectKeys={encoded}&expand=projects.issuetypes.fields",
            _types_from_legacy_createmeta,
        ),
        (
            "project/v3",
            f"/rest/api/3/project/{encoded}?expand=issueTypes",
            _types_from_project,
        ),
        (
            "project/v2",
            f"/rest/api/2/project/{encoded}?expand=issueTypes",
            _types_from_project,
        ),
    )
    for label, path, parser in candidates:
        status, data, _ = api.request(label, path)
        if status == 0 or not 200 <= status < 300:
            continue
        issue_types = parser(data)
        if issue_types:
            return issue_types, label
    tried = ", ".join(
        f"{attempt.label}=HTTP {attempt.status or 'network'}" for attempt in api.attempts
    )
    raise MetadataError(
        f"could not read issue types for project {project!r}; tried {tried or 'nothing'}"
    )


def _custom_field_from(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not raw.get("custom"):
        return None
    name = str(raw.get("name") or "").strip()
    key = str(raw.get("id") or "").strip()
    if not name or not key:
        return None
    if name.lower() in (EPIC_NAME, EPIC_LINK):
        return None
    schema = raw.get("schema") or {}
    if not isinstance(schema, dict):
        schema = {}
    return {
        "name": name,
        "key": key,
        "datatype": str(schema.get("type") or "").strip(),
        "items": str(schema.get("items") or "").strip(),
    }


def fetch_custom_fields(api: Api) -> tuple[list[dict[str, Any]], str]:
    """Return custom fields and the endpoint label that served them."""
    for label, path in (
        ("field/v2", "/rest/api/2/field"),
        ("field/v3", "/rest/api/3/field"),
    ):
        status, data, _ = api.request(label, path)
        if status == 0 or not 200 <= status < 300 or not isinstance(data, list):
            continue
        fields = [field for field in map(_custom_field_from, data) if field is not None]
        return fields, label
    return [], "unavailable"


def render_yaml(
    issue_types: Sequence[dict[str, Any]],
    custom_fields: Sequence[dict[str, Any]],
) -> str:
    lines = ["issue:", "  types:"]
    for issue_type in issue_types:
        lines.append(f"    - id: {_yaml_scalar(issue_type['id'])}")
        lines.append(f"      name: {_yaml_scalar(issue_type['name'])}")
        if issue_type.get("handle"):
            lines.append(f"      handle: {_yaml_scalar(issue_type['handle'])}")
        lines.append(f"      subtask: {'true' if issue_type.get('subtask') else 'false'}")

    lines.append("  fields:")
    if custom_fields:
        lines.append("    custom:")
        for custom in custom_fields:
            lines.append(f"      - name: {_yaml_scalar(custom['name'])}")
            lines.append(f"        key: {_yaml_scalar(custom['key'])}")
            lines.append("        schema:")
            lines.append(f"          datatype: {_yaml_scalar(custom['datatype'])}")
            if custom.get("items"):
                lines.append(f"          items: {_yaml_scalar(custom['items'])}")
    else:
        lines.append("    custom: []")
    lines.append("")
    return "\n".join(lines)


def _print_diagnostics(api: Api, issue_types_source: str, fields_source: str) -> None:
    print("jira-metadata: endpoint results", file=sys.stderr)
    for attempt in api.attempts:
        suffix = f"  {attempt.error}" if attempt.error else ""
        print(
            f"  {attempt.label:<16} HTTP {attempt.status or 'network'}{suffix}",
            file=sys.stderr,
        )
    print(f"  issue types <- {issue_types_source}", file=sys.stderr)
    print(f"  custom fields <- {fields_source}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch jira-cli issue metadata.")
    parser.add_argument("--server", required=True, help="Jira API base URL (gateway for scoped tokens).")
    parser.add_argument("--login", default="", help="Login email (basic auth only).")
    parser.add_argument("--project", required=True, help="Jira project/space key, e.g. ASDRE.")
    parser.add_argument(
        "--auth-type",
        default="basic",
        choices=("basic", "bearer"),
        help="Authentication type (default: basic).",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Skip TLS certificate verification.",
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Print per-endpoint HTTP statuses to stderr.",
    )
    args = parser.parse_args(argv)

    token = os.environ.get("JIRA_API_TOKEN", "").strip()
    if not token:
        print(
            "jira-metadata: JIRA_API_TOKEN is not set; use the generated "
            "jira-<profile>-metadata wrapper",
            file=sys.stderr,
        )
        return 2

    try:
        api = Api(
            server=args.server,
            login=args.login,
            token=token,
            auth_type=args.auth_type,
            insecure=args.insecure,
        )
    except MetadataError as exc:
        print(f"jira-metadata: {exc}", file=sys.stderr)
        return 2

    try:
        issue_types, types_source = fetch_issue_types(api, args.project)
    except MetadataError as exc:
        print(f"jira-metadata: {exc}", file=sys.stderr)
        if args.diagnose and api.attempts:
            _print_diagnostics(api, "unavailable", "unavailable")
        print(
            "jira-metadata: the token needs at least `read:jira-work` for the "
            "project. `read:jira-user` is only needed by `jira init`, not here.",
            file=sys.stderr,
        )
        if "api.atlassian.com" not in api.server:
            print(
                "jira-metadata: for a scoped Cloud token the server must be the "
                "https://api.atlassian.com/ex/jira/<cloudId> gateway; check "
                "`cloudId` in the profile.",
                file=sys.stderr,
            )
        print(
            "jira-metadata: also verify the token is not expired/revoked.",
            file=sys.stderr,
        )
        return 1

    custom_fields, fields_source = fetch_custom_fields(api)
    if fields_source == "unavailable":
        print(
            "jira-metadata: warning: /field was not readable; issue types are "
            "still usable, but custom fields are empty.",
            file=sys.stderr,
        )

    if args.diagnose or fields_source == "unavailable" or types_source != "createmeta/v3":
        _print_diagnostics(api, types_source, fields_source)

    sys.stdout.write(render_yaml(issue_types, custom_fields))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
