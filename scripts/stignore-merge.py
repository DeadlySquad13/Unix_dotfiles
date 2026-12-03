#!/usr/bin/env python3
"""Non-destructively merge ignore patterns into a Syncthing ``.stignore``.

Why this exists
---------------
The Home Manager Syncthing module pushes ``settings.folders.<name>`` verbatim
to ``/rest/config/folders``. Syncthing's folder config has no
``ignorePatterns`` field: ignores live in ``<folder>/.stignore`` and are
managed through ``/rest/db/ignores``. The NixOS module writes that endpoint
explicitly; the Home Manager module does not, so every declared
``ignorePatterns`` entry is silently dropped. This helper writes the file
directly for both hosts (``writeMode = "home.file"`` and ``"activation"``).

Contract
--------
* Existing lines are preserved byte-for-byte, in order (comments and blank
  lines included). Nothing is ever removed or reordered.
* Only patterns that are not already present as an exact line (``grep -Fx``
  semantics) are appended, in the order requested. A shorter line is never
  treated as covering a longer pattern (or vice versa): membership is exact.
* Appended lines reuse the newline style already present in the file (CRLF
  when the existing content contains CRLF, LF otherwise). Existing lines are
  never rewritten.
* Writes are atomic (temp file in the same directory + ``os.replace``,
  mode ``0644``); no partial file is observable.
* Idempotent: a second run appends nothing.
* A missing parent directory means the synced folder does not exist yet on a
  fresh host: print ``SKIP`` and exit ``0`` so a home-manager switch is not
  failed. This applies to ``--check`` too, which is diagnostic otherwise.

Symlink semantics
-----------------
Syncthing syncs symlinks but never follows them: it indexes the *real* tree
under the synced folder, not the alias path a symlink points to. The project
taxonomy is a symlink graph (``Projects/auto-hub`` is real;
``Projects/--professional/Rutube__/AutoHub -> ../../auto-hub`` is a link), so
an ignore pattern anchored on the alias
(``/--professional/.../AutoHub/_scripts``) matches nothing and the real
``auto-hub/_scripts`` keeps syncing. With
``--projects-root`` every root-anchored pattern is expanded to its real
location as well (see :func:`expand_alias_patterns`). Only the parent of each
entry is resolved, because the entry itself is usually a store symlink that
must stay ignored, not dereferenced.

Modes
-----
* default     create/merge the file
* ``--dry-run`` print what would be appended, write nothing
* ``--check`` exit ``0`` if every requested pattern is present, ``1`` if any
  is missing; write nothing

Run the unit tests with::

    python3 scripts/test_stignore_merge.py
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

PROG = "stignore-merge"

EXIT_OK = 0
EXIT_MISSING = 1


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
    # activation writer is a standalone store file).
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


def _offending_symlink(
    abs_path: str, root: str
) -> tuple[str, str] | None:
    """Return the first dangling/escaping symlink above ``abs_path``.

    The pair is ``(logical, real)``: the symlink path as it appears under
    ``root`` and the target ``realpath`` resolves it to. ``None`` means every
    symlink component stays inside ``root`` (or there is none).
    """
    parent = os.path.dirname(os.path.normpath(abs_path))
    relative = os.path.relpath(parent, root)
    if relative in (".", "..") or relative.startswith(".." + os.sep):
        return None
    current = root
    for part in relative.split(os.sep):
        current = os.path.join(current, part)
        if not os.path.islink(current):
            continue
        real = os.path.realpath(current)
        if not os.path.exists(current) or not _is_within(real, root):
            return current, real
    return None


def classify_parent(abs_path: str, root: str) -> str:
    """Return 'inside' | 'missing-alias' | 'escapes' for the parent chain."""
    root = os.path.realpath(root)
    parent_real = os.path.realpath(os.path.dirname(abs_path))
    if _is_within(parent_real, root):
        return "inside"
    offending = _offending_symlink(abs_path, root)
    if offending is None:
        # No symlink component: the parent may simply not exist yet.
        return "inside"
    logical, _real = offending
    if not os.path.exists(logical):
        return "missing-alias"
    return "escapes"


class AliasAnalysis:
    """Alias expansion counts plus deduplicated warnings."""

    def __init__(
        self,
        expanded: list[str],
        *,
        logical: int,
        real: int,
        base: int,
        missing: int,
        warnings: list[str],
    ) -> None:
        self.expanded = expanded
        self.logical = logical
        self.real = real
        self.base = base
        self.missing = missing
        self.warnings = warnings

    def summary(self, file_path: str) -> str:
        return (
            f"stignore: {self.logical} logical, {self.real} real "
            f"({self.base} base), file={file_path}"
        )


def _display_path(path: str, root: str) -> str:
    if _is_within(path, root):
        return "/" + os.path.relpath(path, root).replace(os.sep, "/")
    return path


def analyze_alias_patterns(
    patterns: list[str], projects_root: str
) -> AliasAnalysis:
    """Expand ``patterns`` and report alias counts for stderr diagnostics."""
    root = os.path.realpath(projects_root)
    _take_remap_warnings()  # drop records left by direct helper calls
    expanded = expand_alias_patterns(patterns, projects_root)
    remaps = _take_remap_warnings()
    original = list(dict.fromkeys(patterns))
    original_set = set(original)
    logical_patterns = [p for p in original if p.startswith("/")]
    base_patterns = [p for p in original if not p.startswith("/")]
    real_variants = [p for p in expanded if p not in original_set]

    missing = 0
    seen: set[tuple[str, str]] = set()
    warnings: list[str] = [
        f"alias remapped: {target} -> {local}"
        for target, local in remaps
    ]
    for pattern in logical_patterns:
        relative = pattern.lstrip("/")
        # A parent that already resolves (including a successful remap) needs
        # no diagnostic; only genuinely unresolvable aliases warn here.
        if resolve_relative(root, os.path.dirname(relative)) is not None:
            continue
        abs_path = os.path.normpath(os.path.join(root, relative))
        missing += 1
        parent = os.path.dirname(abs_path)
        offending = _offending_symlink(abs_path, root)
        key = offending if offending is not None else (
            parent,
            os.path.realpath(parent),
        )
        if key in seen:
            continue
        seen.add(key)
        warnings.append(
            "alias does not resolve inside "
            f"{root}: {_display_path(parent, root)} -> "
            f"{os.path.realpath(parent)}"
        )

    return AliasAnalysis(
        expanded,
        logical=len(logical_patterns),
        real=len(real_variants),
        base=len(base_patterns),
        missing=missing,
        warnings=warnings,
    )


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
    # Keep in sync with the other copy in scripts/ (no runtime import: the
    # activation writer is a standalone store file).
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


def _read_existing(path: Path) -> str:
    """Return the current file text, preserving newlines, or ``""``."""
    try:
        # ``newline=""`` disables universal-newline translation so a host's
        # existing bytes are carried over untouched.
        with path.open("r", encoding="utf-8", newline="") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""


def _existing_lines(text: str) -> list[str]:
    """Split into logical lines for exact-line membership checks.

    ``str.splitlines`` drops the line terminator (including CRLF), so a CRLF
    file is compared against patterns using the same exact-line, no-terminator
    semantics as ``grep -Fx``.
    """
    return text.splitlines()


def _newline_for(text: str) -> str:
    """Pick the newline style to append with.

    A missing/empty file (fresh creation) defaults to LF. An existing file that
    uses CRLF keeps CRLF; existing bytes are never converted.
    """
    return "\r\n" if "\r\n" in text else "\n"


def _atomic_write(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` atomically with mode 0644."""
    parent = path.parent
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}-", dir=str(parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def merge(
    path: Path,
    patterns: list[str],
    *,
    dry_run: bool = False,
    check: bool = False,
) -> int:
    """Apply the merge contract and return a process exit code."""
    parent = path.parent
    if not parent.is_dir():
        # The synced folder does not exist yet on a fresh host. Creating it is
        # a no-op by design, so `--check` must not fail either: a host-manager
        # switch would otherwise abort before the folder is created.
        print(f"{PROG}: SKIP {path} (parent directory does not exist)")
        return EXIT_OK

    raw = _read_existing(path)
    present = set(_existing_lines(raw))

    missing: list[str] = []
    queued = set(present)
    for pattern in patterns:
        if pattern in queued:
            continue
        queued.add(pattern)
        missing.append(pattern)

    if check:
        for pattern in missing:
            print(f"{PROG}: MISSING {pattern}")
        return EXIT_MISSING if missing else EXIT_OK

    if not missing:
        if dry_run:
            print(f"{PROG}: WOULD APPEND nothing ({path} is up to date)")
        else:
            print(f"{PROG}: {path} is up to date")
        return EXIT_OK

    if dry_run:
        for pattern in missing:
            print(f"{PROG}: WOULD APPEND {pattern}")
        return EXIT_OK

    newline = _newline_for(raw)
    separator = "" if raw == "" or raw.endswith("\n") else newline
    content = raw + separator + newline.join(missing) + newline
    _atomic_write(path, content)
    print(f"{PROG}: appended {len(missing)} pattern(s) to {path}")
    return EXIT_OK


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Non-destructively merge patterns into a .stignore file.",
    )
    parser.add_argument(
        "--file", required=True, help="Path of the .stignore file."
    )
    parser.add_argument(
        "--projects-root",
        default=None,
        metavar="PATH",
        help=(
            "Synced projects root. When set, root-anchored --pattern values "
            "also get a real-location variant for symlinked project dirs."
        ),
    )
    parser.add_argument(
        "--pattern",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Pattern to ensure is present; repeat for each pattern.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress the alias summary and warnings (errors still print).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be appended; write nothing.",
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="Exit 0 if every pattern is present, 1 if any is missing.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    patterns = args.pattern
    if args.projects_root is not None:
        analysis = analyze_alias_patterns(patterns, args.projects_root)
        patterns = analysis.expanded
        if not args.quiet:
            print(analysis.summary(args.file), file=sys.stderr)
            for message in analysis.warnings:
                print(
                    f"stignore: WARNING {message}", file=sys.stderr
                )
    return merge(
        Path(args.file),
        patterns,
        dry_run=args.dry_run,
        check=args.check,
    )


if __name__ == "__main__":
    sys.exit(main())
