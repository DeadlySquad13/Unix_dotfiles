#!/usr/bin/env python3
"""Unit tests for ``jira-metadata.py`` (stdlib only, no network)."""

from __future__ import annotations

import base64
import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any, Callable

_SCRIPT = Path(__file__).with_name("jira-metadata.py")
_SPEC = importlib.util.spec_from_file_location("jira_metadata", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
jira_metadata = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = jira_metadata
_SPEC.loader.exec_module(jira_metadata)


Handler = Callable[[str, str], tuple[int, Any, str]]


def make_api(handler: Handler) -> Any:
    api = jira_metadata.Api(
        server="https://api.example.test/ex/jira/cloud-id/",
        login="user@example.test",
        token="secret",
        auth_type="basic",
    )

    def request(label: str, path: str) -> tuple[int, Any, str]:
        status, data, error = handler(label, path)
        api.attempts.append(jira_metadata.Attempt(label, path, status, error))
        return status, data, error

    api.request = request  # type: ignore[assignment]
    return api


class FetchIssueTypesTests(unittest.TestCase):
    def test_new_createmeta_wins(self) -> None:
        def handler(label: str, path: str) -> tuple[int, Any, str]:
            self.assertEqual(label, "createmeta/v3")
            self.assertIn("/rest/api/3/issue/createmeta/ASDRE/issuetypes", path)
            return 200, {"values": [
                {"id": "10001", "name": "Idea", "subtask": False},
                {"id": "10002", "name": "Task", "subtask": False},
            ]}, ""

        issue_types, source = jira_metadata.fetch_issue_types(make_api(handler), "ASDRE")
        self.assertEqual(source, "createmeta/v3")
        self.assertEqual([t["name"] for t in issue_types], ["Idea", "Task"])

    def test_legacy_createmeta_fallback_keeps_handle(self) -> None:
        def handler(label: str, path: str) -> tuple[int, Any, str]:
            if label == "createmeta/v3":
                return 404, None, "not found"
            self.assertEqual(label, "createmeta/v2")
            return 200, {"projects": [{"key": "ASDRE", "issuetypes": [
                {"id": "1", "name": "Task", "untranslatedName": "Task", "subtask": False},
            ]}]}, ""

        issue_types, source = jira_metadata.fetch_issue_types(make_api(handler), "ASDRE")
        self.assertEqual(source, "createmeta/v2")
        self.assertEqual(issue_types[0]["handle"], "Task")

    def test_project_detail_last_resort(self) -> None:
        def handler(label: str, path: str) -> tuple[int, Any, str]:
            if label in ("createmeta/v3", "createmeta/v2"):
                return 401, None, "Unauthorized"
            self.assertEqual(label, "project/v3")
            return 200, {"issueTypes": [
                {"id": "10003", "name": "Bug", "subtask": False},
            ]}, ""

        issue_types, source = jira_metadata.fetch_issue_types(make_api(handler), "ASDRE")
        self.assertEqual(source, "project/v3")
        self.assertEqual(issue_types[0]["id"], "10003")

    def test_all_endpoints_fail(self) -> None:
        def handler(label: str, path: str) -> tuple[int, Any, str]:
            return 401, None, "Unauthorized"

        with self.assertRaises(jira_metadata.MetadataError) as ctx:
            jira_metadata.fetch_issue_types(make_api(handler), "ASDRE")
        message = str(ctx.exception)
        self.assertIn("ASDRE", message)
        self.assertIn("createmeta/v3=HTTP 401", message)

    def test_duplicate_ids_are_collapsed(self) -> None:
        def handler(label: str, path: str) -> tuple[int, Any, str]:
            return 200, {"values": [
                {"id": "1", "name": "Task"},
                {"id": "1", "name": "Task duplicate"},
                {"id": "2", "name": "Bug"},
            ]}, ""

        issue_types, _ = jira_metadata.fetch_issue_types(make_api(handler), "ASDRE")
        self.assertEqual([t["id"] for t in issue_types], ["1", "2"])


class CustomFieldTests(unittest.TestCase):
    def test_custom_fields_only_and_epic_fields_excluded(self) -> None:
        def handler(label: str, path: str) -> tuple[int, Any, str]:
            self.assertEqual(label, "field/v2")
            return 200, [
                {"id": "summary", "name": "Summary", "custom": False},
                {"id": "customfield_1", "name": "Story Points", "custom": True,
                 "schema": {"type": "number"}},
                {"id": "customfield_2", "name": "Epic Link", "custom": True},
                {"id": "customfield_3", "name": "Labels", "custom": True,
                 "schema": {"type": "array", "items": "string"}},
            ], ""

        fields, source = jira_metadata.fetch_custom_fields(make_api(handler))
        self.assertEqual(source, "field/v2")
        self.assertEqual([f["name"] for f in fields], ["Story Points", "Labels"])
        self.assertEqual(fields[1]["items"], "string")

    def test_field_v3_fallback(self) -> None:
        def handler(label: str, path: str) -> tuple[int, Any, str]:
            if label == "field/v2":
                return 401, None, "Unauthorized"
            return 200, [{"id": "customfield_1", "name": "Team", "custom": True,
                          "schema": {"type": "string"}}], ""

        fields, source = jira_metadata.fetch_custom_fields(make_api(handler))
        self.assertEqual(source, "field/v3")
        self.assertEqual(fields[0]["key"], "customfield_1")

    def test_field_unavailable_is_not_fatal(self) -> None:
        def handler(label: str, path: str) -> tuple[int, Any, str]:
            return 401, None, "Unauthorized"

        fields, source = jira_metadata.fetch_custom_fields(make_api(handler))
        self.assertEqual(fields, [])
        self.assertEqual(source, "unavailable")


class AuthTests(unittest.TestCase):
    def test_basic_header(self) -> None:
        api = jira_metadata.Api("https://example.test", "u@example.test", "tok")
        expected = "Basic " + base64.b64encode(b"u@example.test:tok").decode("ascii")
        self.assertEqual(api._authorization, expected)

    def test_bearer_header(self) -> None:
        api = jira_metadata.Api(
            "https://example.test", "u@example.test", "tok", auth_type="bearer"
        )
        self.assertEqual(api._authorization, "Bearer tok")

    def test_unknown_auth_type_is_rejected(self) -> None:
        with self.assertRaises(jira_metadata.MetadataError):
            jira_metadata.Api("https://example.test", "u", "tok", auth_type="mtls")


class RenderTests(unittest.TestCase):
    def test_render_yaml(self) -> None:
        output = jira_metadata.render_yaml(
            [
                {"id": "1", "name": "Task", "handle": "Task", "subtask": False},
                {"id": "2", "name": "Sub-task", "handle": "", "subtask": True},
            ],
            [
                {"name": "Story Points", "key": "customfield_1",
                 "datatype": "number", "items": ""},
                {"name": "Labels", "key": "customfield_2",
                 "datatype": "array", "items": "string"},
            ],
        )
        self.assertEqual(
            output,
            'issue:\n'
            '  types:\n'
            '    - id: "1"\n'
            '      name: "Task"\n'
            '      handle: "Task"\n'
            '      subtask: false\n'
            '    - id: "2"\n'
            '      name: "Sub-task"\n'
            '      subtask: true\n'
            '  fields:\n'
            '    custom:\n'
            '      - name: "Story Points"\n'
            '        key: "customfield_1"\n'
            '        schema:\n'
            '          datatype: "number"\n'
            '      - name: "Labels"\n'
            '        key: "customfield_2"\n'
            '        schema:\n'
            '          datatype: "array"\n'
            '          items: "string"\n',
        )

    def test_empty_custom_fields_render_as_empty_list(self) -> None:
        output = jira_metadata.render_yaml(
            [{"id": "1", "name": "Task", "handle": "", "subtask": False}], []
        )
        self.assertIn("  fields:\n    custom: []\n", output)

    def test_special_characters_are_quoted(self) -> None:
        output = jira_metadata.render_yaml(
            [{"id": "1", "name": "A: B # C", "handle": "", "subtask": False}], []
        )
        self.assertIn('name: "A: B # C"', output)


if __name__ == "__main__":
    unittest.main(verbosity=2)
