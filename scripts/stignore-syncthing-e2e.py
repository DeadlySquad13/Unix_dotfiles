#!/usr/bin/env python3
"""Compare generated ``.stignore`` rules with Syncthing's live ignore state.

Why this exists
---------------
The activation writer (``stignore-merge.py``) appends patterns to
``<folder>/.stignore``, and the Syncthing daemon parses that file into an
internal, case-folded pattern list exposed by ``GET /rest/db/ignores``.
Nothing in the repository proved that the *daemon* sees the same rules the
writer wrote. This check closes that loop end to end:

* every non-comment ``.stignore`` line must appear in the API ``ignore`` list;
* every pattern must expand to the forms Syncthing derives from it;
* every root-anchored pattern that resolves through a symlinked project dir
  must also cover its *real* location (Syncthing syncs symlinks but never
  follows them, so an alias-only rule ignores nothing).

It is strictly read-only: only ``GET`` requests are issued, through ``curl``.

Offline mode
------------
``--payload-file`` bypasses config discovery and the network entirely. The
file may be a recorded ``/rest/db/ignores`` object or
``{"ignores": {...}, "folders": [...]}``. This is what the unit tests and the
Makefile demo use; the live mode is meant for ``@creamsoda`` and ``@salt``.

Run the unit tests with::

    python3 scripts/test_stignore_syncthing_e2e.py
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

PROG = "stignore-syncthing-e2e"
DEFAULT_FOLDER_ID = "xtnmf-9ntus"

EXIT_OK = 0
EXIT_MISMATCH = 1
EXIT_USAGE = 2


# ---------------------------------------------------------------------------
# Alias expansion (duplicated on purpose)
# ---------------------------------------------------------------------------
def _is_within(child: str, root: str) -> bool:
    """Return True when ``child`` is ``root`` or below it."""
    try:
        return os.path.commonpath([root, child]) == root
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Absolute (foreign-root) alias remapping
# ---------------------------------------------------------------------------
_REMAP_WARNINGS: list[tuple[str, str]] = []
_REMAP_NOTED: set[tuple[str, str]] = set()


def _note_remap(target: str, local: str) -> None:
    """Record one applied remap, deduplicated by ``(target, local)``."""
    entry = (target, local)
    if entry in _REMAP_NOTED:
        return
    _REMAP_NOTED.add(entry)
    _REMAP_WARNINGS.append(entry)


def _take_remap_warnings() -> list[tuple[str, str]]:
    """Return and clear the remaps recorded since the last call."""
    global _REMAP_WARNINGS
    remaps = list(_REMAP_WARNINGS)
    _REMAP_WARNINGS = []
    return remaps


def remap_alias_target(target: str, projects_root: str) -> str | None:
    """Map a dangling absolute alias target under a like-named root.

    ``/Users/<user>/Projects/<suffix>`` is remapped to
    ``<projects_root>/<suffix>`` when ``basename(projects_root)`` matches the
    last ``Projects`` component and the local path exists. Falls back to
    ``<projects_root>/basename(target)`` only when no such component exists.
    The result must exist and stay inside ``projects_root``.
    """
    # Keep in sync with the other copies in scripts/ (no runtime import: the
    # comparison check is a standalone store file).
    if not os.path.isabs(target):
        return None
    root = os.path.realpath(projects_root)
    stripped = target.rstrip("/")
    if not stripped:
        return None
    parts = stripped.split("/")
    root_name = os.path.basename(root)
    index = None
    for position in range(len(parts) - 1, -1, -1):
        if parts[position] == root_name:
            index = position
            break
    if index is not None:
        suffix = parts[index + 1:]
        candidate = os.path.join(root, *suffix) if suffix else root
        candidates = [candidate]
    else:
        basename = os.path.basename(stripped)
        candidates = [os.path.join(root, basename)] if basename else []
    for candidate in candidates:
        candidate = os.path.normpath(candidate)
        if not _is_within(candidate, root):
            continue
        if not os.path.exists(candidate):
            continue
        local = os.path.realpath(candidate)
        if not _is_within(local, root):
            continue
        _note_remap(stripped, local)
        return local
    return None


def resolve_symlink_component(path: str, projects_root: str) -> str | None:
    """Resolve one symlink ``path`` to a real path inside the projects root.

    ``path`` is returned unchanged when it is not a symlink. Relative targets
    resolve against the link's directory; a dangling absolute target is
    remapped with :func:`remap_alias_target`. ``None`` means the link is
    dangling/unresolvable or the result escapes the root.
    """
    if not os.path.islink(path):
        return path
    root = os.path.realpath(projects_root)
    target = os.readlink(path)
    if os.path.isabs(target):
        if os.path.exists(path):
            resolved = os.path.realpath(path)
        else:
            resolved = remap_alias_target(target, projects_root)
        if resolved is None:
            return None
    else:
        candidate = os.path.normpath(
            os.path.join(os.path.dirname(path), target)
        )
        if os.path.exists(candidate):
            resolved = os.path.realpath(candidate)
        else:
            resolved = remap_alias_target(target, projects_root)
            if resolved is None:
                return None
    if not _is_within(resolved, root):
        return None
    return resolved


def resolve_relative(root: str, relative: str) -> str | None:
    """Resolve ``relative`` under ``root``, following symlink components.

    Each component is walked in turn; a symlink component is resolved with
    :func:`resolve_symlink_component` and the walk continues from the resolved
    location, so nested aliases are followed. ``None`` means a component is
    dangling/unresolvable or escapes ``root``.
    """
    # Keep in sync with the other copies in scripts/.
    root = os.path.realpath(root)
    current = root
    parts = [
        part
        for part in relative.strip("/").split("/")
        if part not in ("", ".")
    ]
    for part in parts:
        if part == "..":
            return None
        candidate = os.path.join(current, part)
        resolved = resolve_symlink_component(candidate, root)
        if resolved is None:
            return None
        current = resolved
    if not _is_within(current, root):
        return None
    return current


def expand_alias_patterns(
    patterns: list[str], projects_root: str
) -> list[str]:
    """Return patterns plus real-location variants for symlinked dirs.

    ``projects_root`` is the Syncthing folder root. For every pattern that
    starts with ``/``, the parent of the referenced path is resolved with
    ``realpath``; if that lands elsewhere inside the root, the real
    root-anchored variant is appended right after the logical pattern. The
    entry itself is never resolved (it is usually a store symlink that must
    remain ignored as a link). Patterns whose real location escapes the root
    are skipped. The result keeps first occurrence order and is idempotent.
    """
    # Keep in sync with scripts/stignore-merge.py::expand_alias_patterns.
    # No runtime import: the activation writer is a standalone store file.
    root = os.path.realpath(projects_root)
    expanded: list[str] = []
    seen: set[str] = set()

    def add(pattern: str) -> None:
        if pattern in seen:
            return
        seen.add(pattern)
        expanded.append(pattern)

    for pattern in patterns:
        add(pattern)
        if not pattern.startswith("/"):
            continue
        relative = pattern.lstrip("/")
        parent = resolve_relative(root, os.path.dirname(relative))
        if parent is None:
            continue
        abs_path = os.path.normpath(os.path.join(root, relative))
        real_path = os.path.normpath(
            os.path.join(parent, os.path.basename(relative))
        )
        if real_path == abs_path:
            continue
        if not _is_within(real_path, root):
            continue
        relative_real = os.path.relpath(real_path, root).replace(os.sep, "/")
        add("/" + relative_real)

    return expanded


def real_variant(pattern: str, projects_root: str) -> str | None:
    """Return the real-location variant of ``pattern``, or ``None``."""
    for candidate in expand_alias_patterns([pattern], projects_root):
        if candidate != pattern:
            return candidate
    return None


def _has_symlink_ancestor(pattern: str, projects_root: str) -> bool:
    """True when a directory above the entry is a symlink on this host."""
    if not pattern.startswith("/"):
        return False
    root = os.path.realpath(projects_root)
    parts = pattern.lstrip("/").split("/")
    current = root
    for part in parts[:-1]:
        current = os.path.join(current, part)
        if os.path.islink(current):
            return True
    return False


def _unresolved_alias(
    pattern: str, projects_root: str
) -> tuple[str, str] | None:
    """Return the first dangling/absolute alias above ``pattern``."""
    if not pattern.startswith("/"):
        return None
    root = os.path.realpath(projects_root)
    abs_path = os.path.normpath(os.path.join(root, pattern.lstrip("/")))
    parent = os.path.dirname(abs_path)
    relative = os.path.relpath(parent, root)
    if relative in (".", "..") or relative.startswith(".." + os.sep):
        return None
    current = root
    for part in relative.split(os.sep):
        current = os.path.join(current, part)
        if not os.path.islink(current):
            continue
        target = os.readlink(current)
        if os.path.isabs(target) or not os.path.exists(current):
            return current, target
    return None


# ---------------------------------------------------------------------------
# Pure comparison
# ---------------------------------------------------------------------------
def clean_ignore_lines(lines: list[str]) -> list[str]:
    """Drop blanks, ``//`` comments and ``#`` comments from ignore lines."""
    cleaned: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "#")):
            continue
        cleaned.append(stripped)
    return cleaned


def load_stignore(path: str | os.PathLike[str]) -> list[str]:
    """Read ``.stignore`` lines, dropping blanks and comments."""
    text = Path(path).read_text(encoding="utf-8")
    return clean_ignore_lines(text.splitlines())


def expected_expanded(pattern: str) -> list[str]:
    """Return the expanded forms Syncthing derives from ``pattern``.

    Syncthing case-folds every pattern and prefixes ``(?i)``. Root-anchored
    patterns keep their anchor; unanchored patterns match at any depth, which
    adds the leading ``**/`` variants. A directory match also adds ``/**``.
    """
    lowered = pattern.lower()
    if lowered.startswith("/"):
        return [
            f"(?i){lowered}",
            f"(?i){lowered}/**",
        ]
    return [
        f"(?i){lowered}",
        f"(?i)**/{lowered}",
        f"(?i){lowered}/**",
        f"(?i)**/{lowered}/**",
    ]


# Modifiers Syncthing may prepend to an expanded form. ``(?i)`` is emitted by
# some versions and omitted by others; ``(?d)`` enables deletion of ignored
# files in an otherwise empty directory. ``!`` is a negation and is
# deliberately NOT stripped: it changes the meaning of the pattern.
_EXPANDED_MODIFIERS = ("(?i)", "(?d)")


def normalize_expanded(form: str) -> str:
    """Strip optional modifiers and case-fold an expanded form for comparison.

    Different Syncthing versions return ``(?i)/ai-`` or plain ``/ai-`` for the
    same pattern. Comparing the normalised form keeps the check version
    independent without weakening it: the path and ``/**`` shape still have to
    match, and a negated form never satisfies a positive one.
    """
    value = form.strip()
    changed = True
    while changed:
        changed = False
        for prefix in _EXPANDED_MODIFIERS:
            if value.startswith(prefix):
                value = value[len(prefix):]
                changed = True
    return value.lower()


class Report:
    """Comparison result; ``ok`` is false when any error was recorded."""

    def __init__(self) -> None:
        self.ok = True
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.folder: dict = {}
        self.counts: dict = {}
        self.version: str | None = None
        self.folder_state: str | None = None
        self.expanded_available = False

    def error(
        self, code: str, message: str, pattern: str | None = None
    ) -> None:
        entry = {"code": code, "message": message}
        if pattern is not None:
            entry["pattern"] = pattern
        self.errors.append(entry)
        self.ok = False

    def warn(
        self, code: str, message: str, pattern: str | None = None
    ) -> None:
        entry = {"code": code, "message": message}
        if pattern is not None:
            entry["pattern"] = pattern
        self.warnings.append(entry)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "folder": self.folder,
            "counts": self.counts,
            "version": self.version,
            "folder_state": self.folder_state,
            "expanded_available": self.expanded_available,
        }


def _expanded_hint(folder_state: str | None) -> str:
    """Return the operator hint for an unavailable ``expanded`` list."""
    if (folder_state or "").lower() == "paused":
        return "folder is paused; resume it and re-run"
    return (
        "daemon may not have reloaded .stignore; "
        "trigger a rescan or restart Syncthing"
    )


def compare(
    patterns: list[str],
    api_ignore: list[str],
    api_expanded: list[str],
    projects_root: str,
    *,
    strict: bool = False,
    require_expanded: bool = False,
    version: str | None = None,
    folder_state: str | None = None,
) -> Report:
    """Compare the file patterns with the daemon's parsed ignore state."""
    report = Report()
    report.version = version
    report.folder_state = folder_state
    # The daemon may echo comments back; normalise both sides identically so a
    # commented manual entry is never reported as EXTRA_IN_API.
    api_ignore = clean_ignore_lines(api_ignore)
    api_ignore_set = set(api_ignore)
    # Expanded forms differ across versions only by optional modifiers; compare
    # the normalised shape so both ``(?i)/ai-`` and ``/ai-`` pass.
    api_expanded_norm = {normalize_expanded(form) for form in api_expanded}
    expanded_available = bool(api_expanded)
    report.expanded_available = expanded_available
    file_set = set(patterns)

    # Rule 1: the file and the daemon's raw ignore list agree.
    for pattern in patterns:
        if pattern not in api_ignore_set:
            report.error(
                "MISSING_FROM_API",
                f"{pattern!r} is in .stignore but not in the daemon's "
                "ignore list",
                pattern,
            )
    seen_extra: set[str] = set()
    for entry in api_ignore:
        if entry in file_set or entry in seen_extra:
            continue
        seen_extra.add(entry)
        message = (
            f"{entry!r} is in the daemon's ignore list but not in "
            ".stignore"
        )
        if strict:
            report.error("EXTRA_IN_API", message, entry)
        else:
            report.warn("EXTRA_IN_API", message, entry)

    # Rule 2: every pattern has its expanded forms. The daemon can return an
    # empty ``expanded`` list while ``ignore`` is populated (paused folder or
    # stale parse); that is a single warning by default, not one error per
    # pattern. ``--require-expanded`` makes it fatal for fixture checks.
    if api_ignore and not expanded_available:
        hint = _expanded_hint(folder_state)
        message = (
            "expanded ignore forms are unavailable for this folder "
            f"(version={version or 'unknown'}, "
            f"state={folder_state or 'unknown'}, "
            f"ignore={len(api_ignore)}); {hint}"
        )
        if require_expanded:
            report.error("EXPANDED_UNAVAILABLE", message)
        else:
            report.warn("EXPANDED_UNAVAILABLE", message)
    if expanded_available:
        matched = [
            pattern
            for pattern in patterns
            if any(
                normalize_expanded(form) in api_expanded_norm
                for form in expected_expanded(pattern)
            )
        ]
        if patterns and not matched:
            report.warn(
                "EXPANDED_FORMAT_MISMATCH",
                "no pattern matched the daemon's expanded forms; "
                f"sample={api_expanded[:5]!r}",
            )
        for pattern in patterns:
            for form in expected_expanded(pattern):
                if normalize_expanded(form) not in api_expanded_norm:
                    report.error(
                        "MISSING_EXPANDED",
                        f"expected expanded form {form!r} for pattern "
                        f"{pattern!r}",
                        pattern,
                    )

    # Rule 3: alias coverage. The real location must be ignored too.
    for pattern in patterns:
        if not pattern.startswith("/"):
            continue
        real = real_variant(pattern, projects_root)
        if real is None:
            continue
        missing_in: list[str] = []
        if real not in api_ignore_set:
            missing_in.append("ignore")
        if expanded_available and any(
            normalize_expanded(form) not in api_expanded_norm
            for form in expected_expanded(real)
        ):
            missing_in.append("expanded")
        if missing_in:
            report.error(
                "MISSING_REAL_VARIANT",
                f"logical {pattern!r} resolves to real path {real!r}; "
                f"missing from API {', '.join(missing_in)}",
                pattern,
            )

    # Rule 4: a symlink ancestor proves the boundary must be expanded, even
    # when the real location escapes the synced root.
    for pattern in patterns:
        if not pattern.startswith("/"):
            continue
        if not _has_symlink_ancestor(pattern, projects_root):
            continue
        if real_variant(pattern, projects_root) is None:
            alias = _unresolved_alias(pattern, projects_root)
            if alias is not None:
                link_path, target = alias
                message = (
                    f"alias {link_path} -> {target} is not resolved inside "
                    f"{projects_root}; fix the taxonomy symlink "
                    "(use a relative target)"
                )
            else:
                message = (
                    f"{pattern!r} passes through a symlink but no real "
                    "variant inside the projects root could be derived; "
                    "the ignore boundary is incomplete"
                )
            report.error("MISSING_REAL_VARIANT", message, pattern)

    report.counts = {
        "file_patterns": len(patterns),
        "api_ignore": len(api_ignore),
        "api_expanded": len(api_expanded),
        "expanded_available": expanded_available,
        "errors": len(report.errors),
        "warnings": len(report.warnings),
    }
    return report


# ---------------------------------------------------------------------------
# Payload + config handling
# ---------------------------------------------------------------------------
def load_payload(path: str | os.PathLike[str]) -> dict:
    """Load a recorded payload in either supported shape."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("payload must be a JSON object")
    if "ignores" in data:
        ignores = data.get("ignores") or {}
        folders = data.get("folders") or []
    else:
        ignores = data
        folders = []
    if not isinstance(ignores, dict):
        raise ValueError("payload 'ignores' must be an object")
    if not isinstance(folders, list):
        raise ValueError("payload 'folders' must be a list")
    system_status = data.get("system_status")
    db_status = data.get("db_status")
    version = data.get("version")
    if not version and isinstance(system_status, dict):
        version = system_status.get("version")
    folder_state = data.get("folder_state")
    if not folder_state and isinstance(db_status, dict):
        folder_state = db_status.get("state")
    return {
        "ignores": ignores,
        "folders": folders,
        "version": version,
        "folder_state": folder_state,
    }


def folder_path_from(folders: list, folder_id: str) -> str | None:
    """Return the folder path for ``folder_id`` when the API listed it."""
    for folder in folders:
        if isinstance(folder, dict) and folder.get("id") == folder_id:
            path = folder.get("path")
            if isinstance(path, str) and path:
                return path
    return None


def _config_candidates() -> list[str]:
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        return [
            os.path.join(
                home,
                "Library",
                "Application Support",
                "Syncthing",
                "config.xml",
            )
        ]
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        home, ".config"
    )
    candidates = [
        os.path.join(xdg, "syncthing", "config.xml"),
        os.path.join(home, ".config", "syncthing", "config.xml"),
        os.path.join(home, ".local", "state", "syncthing", "config.xml"),
        os.path.join(home, ".local", "share", "syncthing", "config.xml"),
    ]
    unique: list[str] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique


def _parse_paths_output(text: str) -> str | None:
    """Extract the config path from ``syncthing --paths`` output.

    Both ``Configuration file: /path`` and a label followed by the path on the
    next line are accepted.
    """
    lines = text.splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.lower().startswith("configuration file:"):
            continue
        remainder = stripped.split(":", 1)[1].strip()
        if remainder:
            return remainder
        for following in lines[index + 1:]:
            candidate = following.strip()
            if candidate:
                return candidate
    return None


def _config_from_syncthing_paths() -> str | None:
    binary = shutil.which("syncthing")
    if binary is None:
        return None
    try:
        completed = subprocess.run(
            [binary, "--paths"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_paths_output(completed.stdout)


def find_config_xml() -> str | None:
    """Locate ``config.xml`` per host, then fall back to ``--paths``."""
    for candidate in _config_candidates():
        if os.path.isfile(candidate):
            return candidate
    from_paths = _config_from_syncthing_paths()
    if from_paths and os.path.isfile(from_paths):
        return from_paths
    return None


def _child_text(gui, tag: str, attr: str | None = None) -> str:
    """Return ``gui/<tag>`` text, falling back to the same-named attribute.

    Syncthing writes ``<apikey>`` and ``<address>`` as child elements of
    ``<gui>``; older or hand-edited files may still use attributes. The
    element wins when both carry a value.
    """
    element = gui.find(tag)
    if element is not None:
        text = (element.text or "").strip()
        if text:
            return text
    return (gui.get(attr or tag) or "").strip()


def _find_gui(root):
    """Return the ``<gui>`` element, tolerating an unknown root tag."""
    gui = root.find("gui")
    if gui is None:
        gui = root.find(".//gui")
    return gui


def parse_config(path: str | os.PathLike[str]) -> dict:
    """Parse the GUI API key, address, and TLS flag from ``config.xml``."""
    root = ET.parse(path).getroot()
    gui = _find_gui(root)
    if gui is None:
        raise RuntimeError(f"{path}: no GUI API key configured")
    address = _child_text(gui, "address") or "127.0.0.1:8384"
    tls_attr = (gui.get("tls") or "").strip()
    tls = (tls_attr or _child_text(gui, "tls")).lower() == "true"
    enabled_attr = gui.get("enabled")
    if enabled_attr is None:
        enabled = True
    else:
        enabled = enabled_attr.strip().lower() != "false"
    return {
        "api_key": _child_text(gui, "apikey"),
        "address": address,
        "tls": tls,
        "enabled": enabled,
    }


def _endpoint(config: dict) -> dict:
    """Turn a GUI address into a curl target (TCP base URL or unix socket)."""
    address = config["address"].strip()
    if address.startswith("unix://"):
        socket_path = address[len("unix://"):]
        if not socket_path.startswith("/"):
            socket_path = "/" + socket_path
        return {"base": None, "socket": socket_path, "tls": False}

    if not address:
        address = "127.0.0.1:8384"
    if address.startswith("0.0.0.0"):
        address = "127.0.0.1" + address[len("0.0.0.0"):]
    elif address.startswith("[::]"):
        address = "127.0.0.1" + address[len("[::]"):]
    if ":" not in address:
        address = address + ":8384"
    scheme = "https" if config["tls"] else "http"
    return {
        "base": f"{scheme}://{address}",
        "socket": None,
        "tls": config["tls"],
    }


def _curl_get(endpoint: dict, path: str, api_key: str) -> object:
    """Issue a single read-only GET through curl and parse JSON."""
    command = ["curl", "-sS", "--fail"]
    if endpoint["tls"]:
        command.append("-k")
    if endpoint["socket"]:
        command += ["--unix-socket", endpoint["socket"]]
        url = "http://localhost" + path
    else:
        url = endpoint["base"] + path
    command += ["-H", f"X-API-Key: {api_key}", url]

    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode != 0:
        detail = completed.stderr.strip()
        raise RuntimeError(detail or f"curl exited {completed.returncode}")
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON from {path}: {exc}") from exc


def _optional_get(endpoint: dict, path: str, api_key: str) -> object | None:
    """GET ``path`` best-effort; diagnostics must never abort the check."""
    try:
        return _curl_get(endpoint, path, api_key)
    except (OSError, RuntimeError):
        return None


def fetch_live(
    folder_id: str, config_path: str, *, verbose: bool = False
) -> dict:
    """GET the folder list and the parsed ignore state from the daemon."""
    config = parse_config(config_path)
    if not config.get("enabled", True):
        raise RuntimeError(
            f"{config_path}: the Syncthing GUI/API is disabled "
            '(gui enabled="false")'
        )
    if not config["api_key"]:
        raise RuntimeError(f"{config_path}: no GUI API key configured")
    endpoint = _endpoint(config)
    if verbose:
        target = endpoint["socket"] or endpoint["base"]
        print(f"{PROG}: config {config_path} -> {target}", file=sys.stderr)

    folders = _curl_get(endpoint, "/rest/config/folders", config["api_key"])
    if not isinstance(folders, list):
        raise RuntimeError("/rest/config/folders did not return a list")
    if not any(
        isinstance(folder, dict) and folder.get("id") == folder_id
        for folder in folders
    ):
        raise RuntimeError(f"folder {folder_id!r} is not configured")

    query = urllib.parse.urlencode({"folder": folder_id})
    ignores = _curl_get(
        endpoint,
        "/rest/db/ignores?" + query,
        config["api_key"],
    )
    if not isinstance(ignores, dict):
        raise RuntimeError("/rest/db/ignores did not return an object")
    status = _optional_get(
        endpoint, "/rest/system/status", config["api_key"]
    )
    db_status = _optional_get(
        endpoint,
        "/rest/db/status?" + query,
        config["api_key"],
    )
    version = status.get("version") if isinstance(status, dict) else None
    folder_state = (
        db_status.get("state") if isinstance(db_status, dict) else None
    )
    return {
        "ignores": ignores,
        "folders": folders,
        "config": config,
        "system_status": status if isinstance(status, dict) else {},
        "db_status": db_status if isinstance(db_status, dict) else {},
        "version": version,
        "folder_state": folder_state,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "Compare generated .stignore rules with Syncthing's live "
            "/rest/db/ignores response (GET only)."
        ),
    )
    parser.add_argument(
        "--folder-id", default=DEFAULT_FOLDER_ID, help="Syncthing folder id."
    )
    parser.add_argument(
        "--stignore",
        default=None,
        metavar="PATH",
        help="Path of .stignore (default: <folder path>/.stignore).",
    )
    parser.add_argument(
        "--projects-root",
        default=None,
        metavar="PATH",
        help="Synced projects root (default: folder path from the API).",
    )
    parser.add_argument(
        "--config-xml",
        default=None,
        metavar="PATH",
        help="Syncthing config.xml (default: auto-detect per host).",
    )
    parser.add_argument(
        "--payload-file",
        default=None,
        metavar="PATH",
        help="Offline mode: recorded ignores payload; no config or network.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat extra patterns in the API as errors.",
    )
    parser.add_argument(
        "--require-expanded",
        action="store_true",
        help=(
            "Treat an unavailable API 'expanded' list as an error "
            "(default: warning)."
        ),
    )
    parser.add_argument(
        "--json", action="store_true", help="Print a machine-readable report."
    )
    parser.add_argument(
        "--require-live",
        action="store_true",
        help="Missing config/daemon is an error (default: SKIP, exit 0).",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="Print connection details."
    )
    return parser.parse_args(argv)


def _fail(message: str, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": message}))
    else:
        print(f"{PROG}: ERROR {message}", file=sys.stderr)
    return EXIT_USAGE


def _skip(reason: str, require_live: bool, as_json: bool) -> int:
    if require_live:
        return _fail(reason, as_json)
    if as_json:
        print(json.dumps({"ok": True, "skip": True, "reason": reason}))
    else:
        print(f"SKIP: {reason}")
    return EXIT_OK


def _format_entry(level: str, entry: dict) -> str:
    text = f"{level} {entry['code']}: {entry['message']}"
    if entry.get("pattern") is not None:
        text += f" (pattern {entry['pattern']!r})"
    return text


def _print_human(report: Report) -> None:
    for warning in report.warnings:
        print(_format_entry("WARNING", warning))
    for error in report.errors:
        print(_format_entry("ERROR", error))
    folder = report.folder
    print(f"folder {folder.get('id', '?')}: {folder.get('path', '?')}")
    counts = report.counts
    print(
        "patterns={file_patterns} api_ignore={api_ignore} "
        "api_expanded={api_expanded} "
        "expanded_available={expanded_available} errors={errors} "
        "warnings={warnings}".format(**counts)
    )
    print("PASS" if report.ok else "FAIL")


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    if args.payload_file:
        try:
            payload = load_payload(args.payload_file)
        except (OSError, ValueError) as exc:
            return _fail(f"cannot load payload: {exc}", args.json)
    else:
        config_path = args.config_xml or find_config_xml()
        if config_path is None:
            return _skip(
                "no Syncthing config.xml found",
                args.require_live,
                args.json,
            )
        try:
            payload = fetch_live(
                args.folder_id, config_path, verbose=args.verbose
            )
        except Exception as exc:  # noqa: BLE001 - any live failure is a SKIP
            return _skip(
                f"Syncthing daemon unreachable: {exc}",
                args.require_live,
                args.json,
            )

    ignores = payload.get("ignores") or {}
    folders = payload.get("folders") or []
    folder_path = folder_path_from(folders, args.folder_id)

    stignore_path = args.stignore or (
        os.path.join(folder_path, ".stignore") if folder_path else None
    )
    projects_root = args.projects_root or folder_path

    if stignore_path is None:
        return _fail(
            "cannot determine .stignore path; pass --stignore", args.json
        )
    if projects_root is None:
        return _fail(
            "cannot determine projects root; pass --projects-root",
            args.json,
        )

    try:
        patterns = load_stignore(stignore_path)
    except OSError as exc:
        return _fail(f"cannot read {stignore_path}: {exc}", args.json)

    report = compare(
        patterns,
        list(ignores.get("ignore") or []),
        list(ignores.get("expanded") or []),
        projects_root,
        strict=args.strict,
        require_expanded=args.require_expanded,
        version=payload.get("version"),
        folder_state=payload.get("folder_state"),
    )
    report.folder = {
        "id": args.folder_id,
        "path": folder_path or projects_root,
    }

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        if args.verbose:
            print(f"{PROG}: .stignore {stignore_path}", file=sys.stderr)
            print(
                f"{PROG}: projects root {projects_root}", file=sys.stderr
            )
        _print_human(report)

    return EXIT_OK if report.ok else EXIT_MISMATCH


if __name__ == "__main__":
    sys.exit(main())
