#!/usr/bin/env python3
"""Stdlib-only unit tests for ``stignore-syncthing-e2e.py``.

No config discovery, no network: every case drives the pure comparison
functions or the offline payload loader.

Run with::

    python3 scripts/test_stignore_syncthing_e2e.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).with_name("stignore-syncthing-e2e.py")
_spec = importlib.util.spec_from_file_location("stignore_e2e", SCRIPT)
assert _spec is not None and _spec.loader is not None
e2e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(e2e)

SECRET_KEY = "regression-secret-api-key-0123456789"


def realistic_config(
    *,
    apikey: str = SECRET_KEY,
    address: str = "127.0.0.1:8384",
    tls: str = "false",
    enabled: str = "true",
) -> str:
    """Return a config.xml shaped the way Syncthing actually writes it."""
    return (
        '<configuration version="37">\n'
        f'  <gui enabled="{enabled}" tls="{tls}" '
        'debugging="false">\n'
        f"    <address>{address}</address>\n"
        f"    <apikey>{apikey}</apikey>\n"
        "    <theme>default</theme>\n"
        "  </gui>\n"
        '  <device id="DEVICE-ID" name="host">\n'
        "    <address>dynamic</address>\n"
        "  </device>\n"
        "</configuration>\n"
    )


def attribute_config(
    *,
    apikey: str = SECRET_KEY,
    address: str = "127.0.0.1:8384",
    tls: str = "false",
    enabled: str = "true",
) -> str:
    """Return a legacy config.xml that stores GUI values as attributes."""
    return (
        "<configuration>"
        f'<gui enabled="{enabled}" apikey="{apikey}" '
        f'address="{address}" tls="{tls}" />'
        "</configuration>"
    )


def expanded_for(patterns) -> list[str]:
    forms: list[str] = []
    for pattern in patterns:
        forms.extend(e2e.expected_expanded(pattern))
    return forms


def codes(report) -> list[str]:
    return [entry["code"] for entry in report.errors]


def warning_codes(report) -> list[str]:
    return [entry["code"] for entry in report.warnings]


class CompareTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_exact_match_anchored_and_unanchored_passes(self) -> None:
        patterns = ["node_modules", "/.artifact"]
        report = e2e.compare(
            patterns,
            patterns,
            expanded_for(patterns),
            str(self.root),
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.errors, [])
        self.assertEqual(report.warnings, [])
        self.assertEqual(report.counts["file_patterns"], 2)

    def test_expanded_without_modifier_prefix_passes(self) -> None:
        patterns = ["/ai-", "node_modules"]
        stripped = [
            form[len("(?i)"):] if form.startswith("(?i)") else form
            for form in expanded_for(patterns)
        ]
        report = e2e.compare(patterns, patterns, stripped, str(self.root))
        self.assertTrue(report.ok, report.errors)
        self.assertEqual(report.errors, [])

    def test_expanded_with_delete_modifier_passes(self) -> None:
        patterns = ["/ai-"]
        forms = [f"(?d){form}" for form in expanded_for(patterns)]
        report = e2e.compare(patterns, patterns, forms, str(self.root))
        self.assertTrue(report.ok, report.errors)

    def test_negated_expanded_does_not_satisfy_positive_pattern(self) -> None:
        patterns = ["/ai-"]
        forms = ["!/ai-", "(?i)/ai-/**"]
        report = e2e.compare(patterns, patterns, forms, str(self.root))
        self.assertEqual(codes(report), ["MISSING_EXPANDED"])

    def test_file_line_missing_from_api(self) -> None:
        patterns = ["node_modules", "/.artifact"]
        report = e2e.compare(
            patterns,
            ["node_modules"],
            expanded_for(patterns),
            str(self.root),
        )
        self.assertFalse(report.ok)
        self.assertIn("MISSING_FROM_API", codes(report))

    def test_api_extra_is_warning_by_default(self) -> None:
        patterns = ["node_modules"]
        report = e2e.compare(
            patterns,
            ["node_modules", "extra"],
            expanded_for(["node_modules", "extra"]),
            str(self.root),
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.errors, [])
        self.assertIn("EXTRA_IN_API", [w["code"] for w in report.warnings])

    def test_api_extra_is_error_with_strict(self) -> None:
        patterns = ["node_modules"]
        report = e2e.compare(
            patterns,
            ["node_modules", "extra"],
            expanded_for(["node_modules", "extra"]),
            str(self.root),
            strict=True,
        )
        self.assertFalse(report.ok)
        self.assertIn("EXTRA_IN_API", codes(report))

    def test_missing_dir_expansion(self) -> None:
        report = e2e.compare(
            ["/.artifact"],
            ["/.artifact"],
            ["(?i)/.artifact"],
            str(self.root),
        )
        self.assertFalse(report.ok)
        self.assertEqual(codes(report).count("MISSING_EXPANDED"), 1)
        self.assertIn("(?i)/.artifact/**", report.errors[0]["message"])

    def test_unanchored_requires_all_four_expansions(self) -> None:
        report = e2e.compare(
            ["node_modules"],
            ["node_modules"],
            ["(?i)node_modules"],
            str(self.root),
        )
        self.assertEqual(codes(report).count("MISSING_EXPANDED"), 3)
        missing = {entry["message"] for entry in report.errors}
        self.assertTrue(any("(?i)**/node_modules'" in m for m in missing))
        self.assertTrue(any("(?i)node_modules/**" in m for m in missing))
        self.assertTrue(any("(?i)**/node_modules/**" in m for m in missing))

    def test_uppercase_pattern_matches_lowercase_forms(self) -> None:
        patterns = ["Node_Modules", "/.Artifact"]
        report = e2e.compare(
            patterns,
            patterns,
            expanded_for(patterns),
            str(self.root),
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.errors, [])

    def test_comments_and_blank_lines_are_ignored(self) -> None:
        target = self.root / ".stignore"
        target.write_text(
            "// a comment\n\n  node_modules  \n"
            "// another\n  /.artifact\n",
            encoding="utf-8",
        )
        self.assertEqual(
            e2e.load_stignore(target), ["node_modules", "/.artifact"]
        )

    def test_api_comments_are_not_reported_as_extra(self) -> None:
        patterns = ["/.artifact"]
        report = e2e.compare(
            patterns,
            ["// daemon comment", "# hash comment", "", "/.artifact"],
            expanded_for(patterns),
            str(self.root),
            strict=True,
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.errors, [])
        self.assertEqual(report.warnings, [])


class AliasTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.projects = self.root / "Projects"
        (self.projects / "auto-hub" / "_scripts").mkdir(parents=True)
        alias_root = self.projects / "--professional" / "Rutube__"
        alias_root.mkdir(parents=True)
        os.symlink("../../auto-hub", alias_root / "AutoHub")
        self.logical = "/--professional/Rutube__/AutoHub/_scripts"
        self.real = "/auto-hub/_scripts"

    def test_alias_without_real_variant_errors(self) -> None:
        report = e2e.compare(
            [self.logical],
            [self.logical],
            expanded_for([self.logical]),
            str(self.projects),
        )
        self.assertFalse(report.ok)
        self.assertIn("MISSING_REAL_VARIANT", codes(report))
        message = report.errors[0]["message"]
        self.assertIn(self.logical, message)
        self.assertIn(self.real, message)

    def test_alias_with_real_variant_passes(self) -> None:
        ignore = [self.logical, self.real]
        expanded = expanded_for([self.logical, self.real])
        report = e2e.compare(
            ignore,
            ignore,
            expanded,
            str(self.projects),
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.errors, [])

    def test_alias_absent_requires_no_real_variant(self) -> None:
        pattern = "/plain/_scripts"
        (self.projects / "plain" / "_scripts").mkdir(parents=True)
        report = e2e.compare(
            [pattern],
            [pattern],
            expanded_for([pattern]),
            str(self.projects),
        )
        self.assertTrue(report.ok)
        self.assertEqual(report.errors, [])

    def test_dangling_alias_error_names_link_and_hint(self) -> None:
        target = (
            "/Users/example/Projects/--professional/Rutube__/AutoHub"
        )
        link = (
            self.projects / "--professional" / "Rutube__" / "AutoHub"
        )
        link.unlink()
        os.symlink(target, link)
        report = e2e.compare(
            [self.logical],
            [self.logical],
            expanded_for([self.logical]),
            str(self.projects),
        )
        self.assertFalse(report.ok)
        message = " ".join(
            entry["message"] for entry in report.errors
        )
        self.assertIn("is not resolved inside", message)
        self.assertIn(target, message)
        self.assertIn("use a relative target", message)

    def test_real_variant_helper(self) -> None:
        self.assertEqual(
            e2e.real_variant(self.logical, str(self.projects)),
            self.real,
        )
        self.assertIsNone(
            e2e.real_variant("/auto-hub/_scripts", str(self.projects))
        )


class SaltAbsoluteAliasTests(unittest.TestCase):
    """Salt's absolute dangling aliases remap to the local real tree."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.projects = self.root / "Projects"
        (self.projects / "auto-hub" / "_scripts").mkdir(parents=True)
        alias_root = self.projects / "--professional" / "Rutube__"
        alias_root.mkdir(parents=True)
        os.symlink(
            "/Users/example/Projects/auto-hub",
            alias_root / "AutoHub",
        )
        self.logical = "/--professional/Rutube__/AutoHub/_scripts"
        self.real = "/auto-hub/_scripts"

    def test_remapped_real_variant_present_passes(self) -> None:
        ignore = [self.logical, self.real]
        report = e2e.compare(
            ignore,
            ignore,
            expanded_for(ignore),
            str(self.projects),
        )
        self.assertTrue(report.ok, report.errors)
        self.assertEqual(report.errors, [])
        self.assertEqual(
            e2e.real_variant(self.logical, str(self.projects)),
            self.real,
        )

    def test_remapped_real_variant_missing_fails(self) -> None:
        report = e2e.compare(
            [self.logical],
            [self.logical],
            expanded_for([self.logical]),
            str(self.projects),
        )
        self.assertFalse(report.ok)
        self.assertIn("MISSING_REAL_VARIANT", codes(report))
        message = " ".join(
            entry["message"] for entry in report.errors
        )
        self.assertIn(self.real, message)


class HostConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write_config(self, text: str) -> Path:
        path = self.root / "config.xml"
        path.write_text(text, encoding="utf-8")
        return path

    def write_element_config(self, **overrides) -> Path:
        return self.write_config(realistic_config(**overrides))

    def test_parse_config_tcp_tls(self) -> None:
        path = self.write_config(
            attribute_config(address="127.0.0.1:8384", tls="true")
        )
        config = e2e.parse_config(path)
        self.assertEqual(config["api_key"], SECRET_KEY)
        self.assertEqual(config["address"], "127.0.0.1:8384")
        self.assertTrue(config["tls"])
        endpoint = e2e._endpoint(config)
        self.assertEqual(endpoint["base"], "https://127.0.0.1:8384")
        self.assertIsNone(endpoint["socket"])
        self.assertTrue(endpoint["tls"])

    def test_parse_config_element_form(self) -> None:
        path = self.write_element_config()
        config = e2e.parse_config(path)
        self.assertEqual(config["api_key"], SECRET_KEY)
        self.assertEqual(config["address"], "127.0.0.1:8384")
        self.assertFalse(config["tls"])
        self.assertTrue(config["enabled"])

    def test_parse_config_attribute_form_backward_compatible(self) -> None:
        path = self.write_config(attribute_config(address="10.0.0.5:8384"))
        config = e2e.parse_config(path)
        self.assertEqual(config["api_key"], SECRET_KEY)
        self.assertEqual(config["address"], "10.0.0.5:8384")

    def test_element_form_wins_when_both_present(self) -> None:
        text = (
            "<configuration>"
            f'<gui apikey="attr-key" address="attr:1" tls="true">'
            "<address>elem-host:8384</address>"
            "<apikey>elem-key</apikey>"
            "<tls>false</tls>"
            "</gui></configuration>"
        )
        config = e2e.parse_config(self.write_config(text))
        self.assertEqual(config["api_key"], "elem-key")
        self.assertEqual(config["address"], "elem-host:8384")
        # tls keeps attribute priority, matching the old behaviour.
        self.assertTrue(config["tls"])

    def test_missing_address_defaults_to_loopback(self) -> None:
        text = (
            "<configuration><gui enabled=\"true\">"
            "<apikey>only-key</apikey></gui></configuration>"
        )
        config = e2e.parse_config(self.write_config(text))
        self.assertEqual(config["address"], "127.0.0.1:8384")

    def test_tls_false_is_http(self) -> None:
        config = e2e.parse_config(
            self.write_element_config(tls="false")
        )
        endpoint = e2e._endpoint(config)
        self.assertEqual(endpoint["base"], "http://127.0.0.1:8384")
        self.assertFalse(endpoint["tls"])

    def test_tls_true_is_https_with_curl_k(self) -> None:
        config = e2e.parse_config(self.write_element_config(tls="true"))
        endpoint = e2e._endpoint(config)
        self.assertEqual(endpoint["base"], "https://127.0.0.1:8384")
        self.assertTrue(endpoint["tls"])
        completed = mock.Mock(returncode=0, stdout="[]", stderr="")
        with mock.patch.object(
            e2e.subprocess, "run", return_value=completed
        ) as run:
            e2e._curl_get(endpoint, "/rest/config/folders", SECRET_KEY)
        argv = run.call_args[0][0]
        self.assertIn("-k", argv)
        self.assertIn(f"X-API-Key: {SECRET_KEY}", argv)

    def test_tls_child_element_fallback(self) -> None:
        text = (
            "<configuration><gui enabled=\"true\">"
            "<address>127.0.0.1:8384</address>"
            "<apikey>key</apikey>"
            "<tls>TRUE</tls>"
            "</gui></configuration>"
        )
        config = e2e.parse_config(self.write_config(text))
        self.assertTrue(config["tls"])

    def test_unix_socket_address(self) -> None:
        path = self.write_element_config(
            address="unix:///run/user/1000/syncthing.sock"
        )
        endpoint = e2e._endpoint(e2e.parse_config(path))
        self.assertIsNone(endpoint["base"])
        self.assertEqual(
            endpoint["socket"], "/run/user/1000/syncthing.sock"
        )
        completed = mock.Mock(returncode=0, stdout="[]", stderr="")
        with mock.patch.object(
            e2e.subprocess, "run", return_value=completed
        ) as run:
            e2e._curl_get(endpoint, "/rest/config/folders", SECRET_KEY)
        argv = run.call_args[0][0]
        self.assertIn("--unix-socket", argv)
        self.assertIn("/run/user/1000/syncthing.sock", argv)

    def test_unknown_root_tag_still_finds_gui(self) -> None:
        text = (
            "<wrapper><gui enabled=\"true\">"
            "<address>127.0.0.1:8384</address>"
            "<apikey>wrapped-key</apikey></gui></wrapper>"
        )
        config = e2e.parse_config(self.write_config(text))
        self.assertEqual(config["api_key"], "wrapped-key")

    def test_gui_disabled_skip_reason(self) -> None:
        path = self.write_element_config(enabled="false")
        with self.assertRaises(RuntimeError) as ctx:
            e2e.fetch_live(e2e.DEFAULT_FOLDER_ID, str(path))
        message = str(ctx.exception)
        self.assertIn("GUI/API is disabled", message)
        self.assertNotIn("no GUI API key configured", message)

    def test_missing_gui_reason(self) -> None:
        text = "<configuration><device id=\"X\" /></configuration>"
        path = self.write_config(text)
        with self.assertRaises(RuntimeError) as ctx:
            e2e.fetch_live(e2e.DEFAULT_FOLDER_ID, str(path))
        self.assertIn("no GUI API key configured", str(ctx.exception))

    def test_missing_apikey_reason(self) -> None:
        text = (
            "<configuration><gui enabled=\"true\">"
            "<address>127.0.0.1:8384</address></gui></configuration>"
        )
        path = self.write_config(text)
        with self.assertRaises(RuntimeError) as ctx:
            e2e.fetch_live(e2e.DEFAULT_FOLDER_ID, str(path))
        self.assertIn("no GUI API key configured", str(ctx.exception))

    def test_api_key_never_rendered(self) -> None:
        config_path = self.write_element_config()
        stignore = self.root / ".stignore"
        stignore.write_text("node_modules\n", encoding="utf-8")
        folders = [
            {"id": e2e.DEFAULT_FOLDER_ID, "path": str(self.root)}
        ]
        ignores = {
            "ignore": ["node_modules"],
            "expanded": expanded_for(["node_modules"]),
        }
        seen_keys: list[str] = []

        def fake_curl(endpoint, path, api_key):
            seen_keys.append(api_key)
            if path.startswith("/rest/config/folders"):
                return folders
            return ignores

        base_argv = [
            "--config-xml",
            str(config_path),
            "--stignore",
            str(stignore),
            "--projects-root",
            str(self.root),
            "--verbose",
        ]
        for extra in (["--json"], []):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(e2e, "_curl_get", fake_curl):
                with contextlib.redirect_stdout(out):
                    with contextlib.redirect_stderr(err):
                        code = e2e.main(base_argv + extra)
            rendered = out.getvalue() + err.getvalue()
            self.assertEqual(code, e2e.EXIT_OK)
            self.assertTrue(rendered)
            self.assertNotIn(SECRET_KEY, rendered)
        # Two CLI runs, each issuing folders + ignores + two optional
        # diagnostics: the key reached the daemon every time yet never leaked
        # into the rendered report.
        self.assertEqual(len(seen_keys), 8)
        self.assertTrue(all(key == SECRET_KEY for key in seen_keys))

    def test_endpoint_wildcard_maps_to_loopback(self) -> None:
        endpoint = e2e._endpoint(
            {"address": "0.0.0.0:8384", "tls": False}
        )
        self.assertEqual(endpoint["base"], "http://127.0.0.1:8384")

    def test_endpoint_unix_socket(self) -> None:
        endpoint = e2e._endpoint(
            {"address": "unix:///run/syncthing.sock", "tls": True}
        )
        self.assertIsNone(endpoint["base"])
        self.assertEqual(endpoint["socket"], "/run/syncthing.sock")
        self.assertFalse(endpoint["tls"])

    def test_parse_paths_output_same_line(self) -> None:
        text = "Configuration file: /home/u/.config/syncthing/config.xml\n"
        self.assertEqual(
            e2e._parse_paths_output(text),
            "/home/u/.config/syncthing/config.xml",
        )

    def test_parse_paths_output_next_line(self) -> None:
        text = (
            "Configuration file:\n"
            "\t/home/u/.local/state/syncthing/config.xml\n"
            "Data directory:\n"
            "\t/home/u/.local/state/syncthing\n"
        )
        self.assertEqual(
            e2e._parse_paths_output(text),
            "/home/u/.local/state/syncthing/config.xml",
        )


class PayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_payload_file_round_trip(self) -> None:
        patterns = ["node_modules", "/.artifact"]
        payload = {
            "ignores": {
                "ignore": patterns,
                "expanded": expanded_for(patterns),
            },
            "folders": [{"id": "xtnmf-9ntus", "path": str(self.root)}],
        }
        fixture = self.root / "payload.json"
        fixture.write_text(json.dumps(payload), encoding="utf-8")

        loaded = e2e.load_payload(fixture)
        folder = e2e.folder_path_from(loaded["folders"], "xtnmf-9ntus")
        self.assertEqual(folder, str(self.root))

        ignores = loaded["ignores"]
        report = e2e.compare(
            patterns,
            ignores["ignore"],
            ignores["expanded"],
            folder,
        )
        self.assertTrue(report.ok)

    def test_raw_ignores_object_shape(self) -> None:
        payload = {
            "ignore": ["node_modules"],
            "expanded": expanded_for(["node_modules"]),
        }
        fixture = self.root / "raw.json"
        fixture.write_text(json.dumps(payload), encoding="utf-8")
        loaded = e2e.load_payload(fixture)
        self.assertEqual(loaded["folders"], [])
        self.assertEqual(loaded["ignores"]["ignore"], ["node_modules"])


class ExpandedAvailabilityTests(unittest.TestCase):
    """An empty ``expanded`` list is a state, not one error per pattern."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.stignore = self.root / ".stignore"
        self.stignore.write_text("node_modules\n", encoding="utf-8")

    def _write_payload(self, payload: dict, name: str = "payload.json"):
        fixture = self.root / name
        fixture.write_text(json.dumps(payload), encoding="utf-8")
        return fixture

    def _run(self, payload_path: Path, *extra: str):
        argv = [
            "--payload-file",
            str(payload_path),
            "--stignore",
            str(self.stignore),
            "--projects-root",
            str(self.root),
            *extra,
        ]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = e2e.main(argv)
        return code, out.getvalue()

    def _payload(self, ignores: dict, **extra) -> dict:
        return {
            "ignores": ignores,
            "folders": [
                {"id": e2e.DEFAULT_FOLDER_ID, "path": str(self.root)}
            ],
            **extra,
        }

    def test_payload_without_expanded_key_warns(self) -> None:
        payload = self._payload({"ignore": ["node_modules"]})
        fixture = self._write_payload(payload)
        code, output = self._run(fixture, "--json")
        self.assertEqual(code, e2e.EXIT_OK)
        report = json.loads(output)
        self.assertTrue(report["ok"])
        self.assertEqual(
            [entry["code"] for entry in report["warnings"]].count(
                "EXPANDED_UNAVAILABLE"
            ),
            1,
        )
        self.assertFalse(report["counts"]["expanded_available"])
        self.assertFalse(report["expanded_available"])

    def test_empty_expanded_array_is_unavailable(self) -> None:
        report = e2e.compare(
            ["node_modules"],
            ["node_modules"],
            [],
            str(self.root),
        )
        self.assertTrue(report.ok)
        self.assertEqual(
            warning_codes(report).count("EXPANDED_UNAVAILABLE"), 1
        )
        self.assertEqual(codes(report), [])

    def test_missing_from_api_still_errors_without_expanded(self) -> None:
        report = e2e.compare(
            ["node_modules", "/.artifact"],
            ["node_modules"],
            [],
            str(self.root),
        )
        self.assertFalse(report.ok)
        self.assertIn("MISSING_FROM_API", codes(report))
        self.assertIn("EXPANDED_UNAVAILABLE", warning_codes(report))

    def test_require_expanded_errors_for_missing_and_empty(self) -> None:
        variants = (
            {"ignore": ["node_modules"]},
            {"ignore": ["node_modules"], "expanded": []},
        )
        for index, ignores in enumerate(variants):
            fixture = self._write_payload(
                self._payload(ignores), f"payload-{index}.json"
            )
            code, output = self._run(
                fixture, "--require-expanded", "--json"
            )
            self.assertEqual(code, e2e.EXIT_MISMATCH)
            report = json.loads(output)
            self.assertFalse(report["ok"])
            self.assertEqual(
                [entry["code"] for entry in report["errors"]].count(
                    "EXPANDED_UNAVAILABLE"
                ),
                1,
            )
            self.assertNotIn(
                "EXPANDED_UNAVAILABLE",
                [entry["code"] for entry in report["warnings"]],
            )

    def test_partial_expanded_still_errors(self) -> None:
        report = e2e.compare(
            ["/.artifact"],
            ["/.artifact"],
            ["(?i)/.artifact"],
            str(self.root),
        )
        self.assertFalse(report.ok)
        self.assertEqual(codes(report).count("MISSING_EXPANDED"), 1)
        self.assertNotIn("EXPANDED_UNAVAILABLE", warning_codes(report))

    def test_real_variant_still_checked_without_expanded(self) -> None:
        projects = self.root / "Projects"
        (projects / "auto-hub" / "_scripts").mkdir(parents=True)
        alias_root = projects / "--professional" / "Rutube__"
        alias_root.mkdir(parents=True)
        os.symlink("../../auto-hub", alias_root / "AutoHub")
        logical = "/--professional/Rutube__/AutoHub/_scripts"
        report = e2e.compare([logical], [logical], [], str(projects))
        self.assertFalse(report.ok)
        self.assertIn("MISSING_REAL_VARIANT", codes(report))
        self.assertNotIn("MISSING_EXPANDED", codes(report))
        self.assertIn("EXPANDED_UNAVAILABLE", warning_codes(report))

    def test_warning_hint_depends_on_folder_state(self) -> None:
        cases = (
            ("paused", "folder is paused; resume it and re-run"),
            (
                "idle",
                "daemon may not have reloaded .stignore; "
                "trigger a rescan or restart Syncthing",
            ),
            (
                None,
                "daemon may not have reloaded .stignore; "
                "trigger a rescan or restart Syncthing",
            ),
        )
        for state, hint in cases:
            report = e2e.compare(
                ["node_modules"],
                ["node_modules"],
                [],
                str(self.root),
                version="2.0.0",
                folder_state=state,
            )
            message = next(
                entry["message"]
                for entry in report.warnings
                if entry["code"] == "EXPANDED_UNAVAILABLE"
            )
            self.assertIn(hint, message)
            self.assertIn("2.0.0", message)
            self.assertIn("ignore=1", message)

    def test_json_reports_expanded_available_when_present(self) -> None:
        patterns = ["node_modules"]
        payload = self._payload(
            {
                "ignore": patterns,
                "expanded": expanded_for(patterns),
            }
        )
        fixture = self._write_payload(payload)
        code, output = self._run(fixture, "--json")
        self.assertEqual(code, e2e.EXIT_OK)
        report = json.loads(output)
        self.assertTrue(report["counts"]["expanded_available"])
        self.assertTrue(report["expanded_available"])


if __name__ == "__main__":
    unittest.main()
