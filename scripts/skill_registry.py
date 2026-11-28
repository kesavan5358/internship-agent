#!/usr/bin/env python3
"""Inspect and opt-in share user-level agent skills without mutating their sources.

Stdlib only. Reads ``SKILL.md`` (bounded, never through a symlink) and inspects
supporting *file names* only; it never opens auth files, keys, ``.env`` files or
any other supporting content, never executes skill text, and never calls a
subprocess, model or network. Sharing is implemented as a symlink to the
existing skill directory so the source is preserved byte for byte; nothing is
ever copied, moved, deleted or overwritten.

Trust boundaries (fail closed):

* Known user-level roots must live lexically inside ``--home`` and every
  ancestor component below the home must be a real directory, not a symlink, so
  a redirected root cannot silently point the scan elsewhere.
* The resolved skill directory must stay inside one of those validated roots
  before ``SKILL.md`` is touched; an escaping skill is refused without reading.
* ``SKILL.md`` must be a regular non-symlink file within the size bound, opened
  with ``O_NOFOLLOW`` and re-checked with ``fstat``. An oversized, unreadable,
  hard-linked or size-changing file is refused, never partially trusted.
* Supporting entries are scanned recursively for *names* only, without
  following symlinks, under hard depth/entry caps. Any nested symlink,
  unreadable entry, non-regular entry, hard-linked file or capped scan refuses
  sharing.

Commands::

    python3 scripts/skill_registry.py inventory [--project-root DIR] [--home DIR]
    python3 scripts/skill_registry.py inspect --name NAME --source-root ROOT [--home DIR]
    python3 scripts/skill_registry.py status [--home DIR]
    python3 scripts/skill_registry.py sync --name NAME --source-root ROOT --target TARGET [--apply] [--home DIR]

``sync`` is a dry run unless ``--apply`` is given, only creates a link when the
target name does not exist at all, and treats an existing link to the same
source as an idempotent no-op. Existing entries are never replaced.

Categories are conservative static heuristics, not a security proof. This tool
does not verify that a skill works with another client.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path

SCHEMA = "skill-registry/1"
MAX_ENTRIES = 2000
MAX_SKILL_BYTES = 256 * 1024
MAX_SUPPORTING_NAMES = 2000
MAX_SCAN_DEPTH = 8

# Root ids in reading order. ``shared`` (``~/.agents/skills``) is the canonical
# registry; the others are client-level discovery locations.
ROOT_IDS = ("shared", "claude", "codex", "opencode", "gemini")

CLIENT_NAMES = ("claude", "codex", "opencode", "gemini", "agy", "cursor")

SECRET_NAME_RE = re.compile(
    r"^(?:\.env(?:\..*)?|.*\.env|\.netrc|.*\.pgpass|.*\.git-credentials|\.npmrc|"
    r"\.pypirc|id_(?:rsa|dsa|ecdsa|ed25519)(?:\..*)?|"
    r".*\.(?:pem|key|p12|pfx|keystore)|credentials?(?:\..*)?|"
    r"service-account.*\.json|.*credentials.*\.json|auth\.json|tokens?\.json|"
    r"secrets?(?:\..*)?)$",
    re.IGNORECASE,
)

SCRIPT_SUFFIXES = {".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".rb", ".pl"}
SCRIPT_DIRS = {"scripts", "bin", "src", "lib"}

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_CHUNK = 64 * 1024


def skill_roots(home: Path) -> dict[str, Path]:
    """Known user-level skill roots for ``home``. Project paths are not included."""
    home = Path(home)
    return {
        "shared": home / ".agents" / "skills",
        "claude": home / ".claude" / "skills",
        "codex": home / ".codex" / "skills",
        "opencode": home / ".config" / "opencode" / "skills",
        "gemini": home / ".gemini" / "skills",
    }


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def _lexical(path: Path) -> Path:
    """Absolute path without resolving symlinks (lexical containment checks)."""
    return Path(os.path.abspath(os.path.expanduser(str(path))))


def _root_status(home: Path, root: Path) -> dict:
    """Validate a known root against the lexical home before it is scanned.

    Returns ``{"trusted": bool, "exists": bool, "reason": str | None}``. Every
    component below ``home`` must be a real directory: ``mkdir`` and scans
    follow symlinked ancestors, so a redirect is refused even when the root
    itself does not exist yet.
    """
    home_lex = _lexical(home)
    root_lex = _lexical(root)
    if not _inside(root_lex, home_lex) or root_lex == home_lex:
        return {"trusted": False, "exists": False,
                "reason": f"root {root_lex} is not lexically inside home {home_lex}"}
    current = home_lex
    for part in root_lex.relative_to(home_lex).parts:
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            return {"trusted": True, "exists": False, "reason": None}
        except OSError as exc:
            return {"trusted": False, "exists": False,
                    "reason": f"cannot lstat {current}: {exc.strerror or exc}"}
        if stat.S_ISLNK(info.st_mode):
            return {"trusted": False, "exists": False,
                    "reason": f"ancestor is a symlink: {current}"}
        if not stat.S_ISDIR(info.st_mode):
            return {"trusted": False, "exists": False,
                    "reason": f"ancestor is not a directory: {current}"}
    return {"trusted": True, "exists": True, "reason": None}


def _read_skill_md(skill_dir: Path) -> tuple[str, str | None]:
    """Return ``(text, error)``. Only a regular, bounded, non-hardlinked SKILL.md."""
    path = skill_dir / "SKILL.md"
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "", "SKILL.md missing"
    except OSError as exc:
        return "", f"SKILL.md unreadable: {exc.strerror or exc}"
    if stat.S_ISLNK(info.st_mode):
        return "", "SKILL.md is a symlink and is never read"
    if not stat.S_ISREG(info.st_mode):
        return "", "SKILL.md is not a regular file"
    if info.st_size > MAX_SKILL_BYTES:
        return "", f"SKILL.md is larger than {MAX_SKILL_BYTES} bytes"

    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError as exc:
        return "", f"SKILL.md could not be opened safely: {exc.strerror or exc}"
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            return "", "SKILL.md changed to a non-regular file while opening"
        if opened.st_nlink > 1:
            return "", "SKILL.md is hard-linked and is never trusted"
        if opened.st_size > MAX_SKILL_BYTES:
            return "", f"SKILL.md is larger than {MAX_SKILL_BYTES} bytes"
        limit = min(opened.st_size, MAX_SKILL_BYTES) + 1
        chunks: list[bytes] = []
        remaining = limit
        while remaining > 0:
            chunk = os.read(fd, min(_CHUNK, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > MAX_SKILL_BYTES:
            return "", f"SKILL.md is larger than {MAX_SKILL_BYTES} bytes"
        if len(data) != opened.st_size:
            return "", "SKILL.md changed size while reading"
        return data.decode("utf-8", errors="replace"), None
    except OSError as exc:
        return "", f"SKILL.md could not be read: {exc.strerror or exc}"
    finally:
        os.close(fd)


def _parse_frontmatter(text: str) -> tuple[dict[str, str] | None, str | None]:
    """Parse a closed, top-level YAML-ish frontmatter block; no dependencies."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, "frontmatter missing"
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() in {"---", "..."}:
            end = index
            break
    if end is None:
        return None, "frontmatter is not closed"
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t":
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip():
            return None, f"malformed frontmatter line {line!r}"
        key = key.strip()
        if key in fields:
            return None, f"duplicate frontmatter key {key!r}"
        fields[key] = value.strip().strip("'\"")
    return fields, None


def _scan_supporting(skill_dir: Path) -> dict:
    """Recursively collect *names* only, without following any symlink.

    The entry budget is consumed while iterating ``os.scandir`` and before any
    sorting or list materialisation, so a huge directory cannot force an
    unbounded list. Any symlink, unreadable entry, special file, hard-linked
    file, depth overflow or entry-cap overflow makes the tree unsafe to share.
    """
    names: list[str] = []
    symlinks: list[str] = []
    outside: list[str] = []
    unreadable: list[str] = []
    nonregular: list[str] = []
    hardlinked: list[str] = []
    truncated = False
    state = {"count": 0, "stop": False}
    root_real = Path(os.path.realpath(skill_dir))

    def walk(directory: Path, prefix: str, depth: int) -> None:
        nonlocal truncated
        if state["stop"]:
            return
        try:
            iterator = os.scandir(directory)
        except OSError:
            unreadable.append(prefix or ".")
            return
        with iterator:
            for entry in iterator:
                if state["count"] >= MAX_SUPPORTING_NAMES:
                    truncated = True
                    state["stop"] = True
                    return
                state["count"] += 1
                relative = f"{prefix}/{entry.name}" if prefix else entry.name
                try:
                    if entry.is_symlink():
                        symlinks.append(relative)
                        target = Path(os.path.realpath(entry.path))
                        if not _inside(target, root_real):
                            outside.append(relative)
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if depth + 1 >= MAX_SCAN_DEPTH:
                            truncated = True
                            state["stop"] = True
                            return
                        walk(Path(entry.path), relative, depth + 1)
                        continue
                    if entry.is_file(follow_symlinks=False):
                        if entry.stat(follow_symlinks=False).st_nlink > 1:
                            hardlinked.append(relative)
                            continue
                        names.append(relative)
                        continue
                except OSError:
                    unreadable.append(relative)
                    continue
                nonregular.append(relative)

    walk(Path(skill_dir), "", 0)
    return {
        "names": sorted(names),
        "symlinks": sorted(symlinks),
        "outside": sorted(outside),
        "unreadable": sorted(unreadable),
        "nonregular": sorted(nonregular),
        "hardlinked": sorted(hardlinked),
        "truncated": truncated,
    }


def _categories(text: str, file_names: list[str], restricted: bool, is_project: bool) -> list[str]:
    lowered = text.lower()
    found: set[str] = set()
    parts = [part for name in file_names for part in Path(name).parts]
    basenames = [Path(name).name for name in file_names]

    if any(part in SCRIPT_DIRS for part in parts) or any(
        Path(part).suffix.lower() in SCRIPT_SUFFIXES for part in parts
    ):
        found.add("scripts")
    if re.search(r"\bcli\b|command[- ]line|shell command|terminal command|run (?:the )?command", lowered):
        found.add("cli")
    if re.search(r"\bmcp\b|model context protocol", lowered):
        found.add("mcp")
    if any(re.search(rf"\b{re.escape(client)}\b", lowered) for client in CLIENT_NAMES):
        if not re.match(r"^(?:the )?claude (?:assistant|model|api)$", lowered.strip()):
            found.add("client-specific")
    if re.search(
        r"\b(?:api[- ]key|token|credential|secret|password|oauth|login|authenticat|\.env\b|ssh key)",
        lowered,
    ) or any(SECRET_NAME_RE.match(name) for name in basenames):
        found.add("auth")
    if any(SECRET_NAME_RE.match(name) for name in basenames) or restricted:
        found.add("restricted")
    if is_project:
        found.add("project")

    ordered = ["instruction"]
    for category in ("cli", "mcp", "client-specific", "auth", "scripts", "project", "restricted"):
        if category in found:
            ordered.append(category)
    return ordered


def _refused(path: Path, name: str, source_root: str | None, *, reason: str,
             escapes: bool = False, root_is_project: bool = False) -> dict:
    """Report for a skill that is refused before any content is read."""
    try:
        info = path.lstat()
        is_symlink = stat.S_ISLNK(info.st_mode)
        size = info.st_size
    except OSError:
        is_symlink, size = False, None
    return {
        "name": name,
        "declared_name": None,
        "path": str(path),
        "real_source": os.path.realpath(path),
        "source_root": source_root,
        "is_symlink": is_symlink,
        "escapes_root": escapes,
        "hash": None,
        "size": size,
        "categories": ["instruction", "restricted"] if not root_is_project else ["instruction", "project", "restricted"],
        "compatibility": "unknown",
        "shareable": False,
        "review_reasons": [reason],
        "supporting": [],
        "supporting_truncated": False,
        "read_ok": False,
        "content_executed": False,
    }


def inspect_skill(path: Path, root: Path, *, source_root: str | None = None,
                  root_is_project: bool = False, allowed_bases: list[Path] | None = None) -> dict:
    """Describe one skill directory. Never executes or trusts its content.

    ``allowed_bases`` lists validated roots a symlinked skill may legitimately
    resolve into (for user-level skills, other validated user roots); an
    escaping or redirected source is refused before ``SKILL.md`` is opened.
    Callers must validate the root first and refuse untrusted roots.
    """
    path = Path(path)
    name = path.name
    bases = [Path(os.path.realpath(base)) for base in (allowed_bases or [root])]
    real = Path(os.path.realpath(path))
    if any(real == base for base in bases):
        return _refused(path, name, source_root, reason="path resolves to the whole skill root",
                        root_is_project=root_is_project)
    escapes = not any(_inside(real, base) for base in bases)
    if escapes:
        return _refused(path, name, source_root, reason="symlink escapes declared root", escapes=True,
                        root_is_project=root_is_project)
    try:
        real_info = os.stat(real)
    except OSError as exc:
        return _refused(path, name, source_root, reason=f"source is unreadable: {exc.strerror or exc}",
                        root_is_project=root_is_project)
    if not stat.S_ISDIR(real_info.st_mode):
        return _refused(path, name, source_root, reason="source is not a directory",
                        root_is_project=root_is_project)

    scan = _scan_supporting(path)
    supporting = list(scan["names"]) + list(scan["symlinks"]) + list(scan["nonregular"]) + list(scan["hardlinked"])
    unsafe_reasons: list[str] = []
    if scan["symlinks"]:
        unsafe_reasons.append("nested symlinks are never shared: " + ", ".join(scan["symlinks"]))
    if scan["nonregular"]:
        unsafe_reasons.append("non-regular entries are never shared: " + ", ".join(scan["nonregular"]))
    if scan["hardlinked"]:
        unsafe_reasons.append("hard-linked entries are never shared: " + ", ".join(scan["hardlinked"]))
    if scan["unreadable"]:
        unsafe_reasons.append("unreadable entries block sharing: " + ", ".join(scan["unreadable"]))
    if scan["truncated"]:
        unsafe_reasons.append("supporting scan exceeded its depth or entry cap")
    if unsafe_reasons:
        report = _refused(path, name, source_root, reason="; ".join(unsafe_reasons),
                          root_is_project=root_is_project)
        report["supporting"] = sorted(supporting)
        report["supporting_truncated"] = scan["truncated"]
        report["escapes_root"] = False
        return report

    text, read_error = _read_skill_md(path)
    read_ok = read_error is None
    fields, frontmatter_error = _parse_frontmatter(text) if read_ok else (None, None)
    declared = (fields or {}).get("name") or None
    if read_ok and frontmatter_error is None and not declared:
        frontmatter_error = "frontmatter has no top-level name"
    if read_ok and frontmatter_error is None and declared != name:
        frontmatter_error = f"frontmatter name {declared!r} differs from directory name {name!r}"

    restricted = bool(scan["symlinks"] or scan["nonregular"] or scan["unreadable"]
                      or scan["hardlinked"] or scan["outside"])
    categories = _categories(text, scan["names"], restricted, root_is_project)
    if not read_ok:
        compatibility = "unknown"
    elif frontmatter_error is None and categories == ["instruction"]:
        compatibility = "instruction-only"
    else:
        compatibility = "unknown"

    reasons: list[str] = []
    if read_error:
        reasons.append(read_error)
    if frontmatter_error:
        reasons.append(f"frontmatter refused: {frontmatter_error}")
    blocking = [category for category in categories if category not in {"instruction", "project"}]
    if blocking:
        reasons.append("non-instruction dependencies need review: " + ", ".join(blocking))
    if root_is_project:
        reasons.append("project-scoped skill is inventory-only")

    shareable = (
        compatibility == "instruction-only"
        and read_ok
        and frontmatter_error is None
        and categories == ["instruction"]
        and not escapes
        and not root_is_project
    )

    digest = hashlib.sha256()
    digest.update(b"SKILL.md\0")
    digest.update(text.encode("utf-8", errors="replace"))
    for file_name in sorted(scan["names"]):
        digest.update(b"\0")
        digest.update(file_name.encode("utf-8", errors="replace"))

    try:
        stat_info = path.lstat()
        is_symlink = stat.S_ISLNK(stat_info.st_mode)
        size = stat_info.st_size
    except OSError:
        stat_info, is_symlink, size = None, False, None

    return {
        "name": name,
        "declared_name": declared,
        "path": str(path),
        "real_source": str(real),
        "source_root": source_root,
        "is_symlink": is_symlink,
        "escapes_root": escapes,
        "hash": digest.hexdigest(),
        "size": size,
        "categories": categories,
        "compatibility": compatibility,
        "shareable": shareable,
        "review_reasons": reasons,
        "supporting": sorted(scan["names"]),
        "supporting_truncated": scan["truncated"],
        "read_ok": read_ok,
        "content_executed": False,
    }


def _list_skill_dirs(root: Path) -> tuple[list[Path], bool]:
    """Bounded directory listing. The cap is applied while consuming scandir."""
    found: list[Path] = []
    truncated = False
    try:
        iterator = os.scandir(root)
    except OSError:
        return found, False
    with iterator:
        for entry in iterator:
            if len(found) >= MAX_ENTRIES:
                truncated = True
                break
            name = entry.name
            if name.startswith(".") or name == ".system":
                continue
            try:
                if not entry.is_dir(follow_symlinks=True):
                    continue
            except OSError:
                truncated = True
                continue
            found.append(Path(entry.path))
    found.sort(key=lambda item: item.name)
    return found, truncated


def inventory(home: Path, project_roots: list[Path] | None = None) -> dict:
    """Inspect known user roots plus explicitly supplied project roots (inventory only)."""
    roots = skill_roots(home)
    statuses = {root_id: _root_status(home, roots[root_id]) for root_id in ROOT_IDS}
    trusted_bases = [
        Path(os.path.realpath(roots[root_id]))
        for root_id in ROOT_IDS
        if statuses[root_id]["trusted"]
    ]
    skills: list[dict] = []
    scanned: list[dict] = []
    for root_id in ROOT_IDS:
        root = roots[root_id]
        status = statuses[root_id]
        scanned.append({
            "root": root_id, "path": str(root), "scope": "user",
            "exists": root.is_dir() and status["trusted"],
            "trusted": status["trusted"], "reason": status["reason"],
        })
        if not status["trusted"] or not root.is_dir():
            continue
        skill_dirs, _truncated = _list_skill_dirs(root)
        for skill_dir in skill_dirs:
            skills.append(inspect_skill(skill_dir, root, source_root=root_id,
                                        allowed_bases=trusted_bases))
    for index, project_root in enumerate(project_roots or []):
        project_root = Path(project_root)
        root_id = f"project-{index + 1}"
        scanned.append({"root": root_id, "path": str(project_root), "scope": "project",
                        "exists": project_root.is_dir(), "trusted": True, "reason": None})
        if not project_root.is_dir():
            continue
        skill_dirs, _truncated = _list_skill_dirs(project_root)
        for skill_dir in skill_dirs:
            skills.append(inspect_skill(skill_dir, project_root, source_root=root_id,
                                        root_is_project=True, allowed_bases=[project_root]))
    return {"schema": SCHEMA, "home": str(home), "roots": scanned, "skills": skills}


def _root_path(root_arg: str, roots: dict[str, Path]) -> Path | None:
    """Only allowlisted root ids (or paths equal to one) are accepted."""
    if root_arg in roots:
        return roots[root_arg]
    candidate = Path(root_arg).expanduser()
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    for path in roots.values():
        try:
            if path.resolve() == resolved:
                return path
        except OSError:
            continue
    return None


def _validate_name(name: str) -> str | None:
    if not name or not NAME_RE.match(name) or name in {".", ".."}:
        return "skill name must be a single safe path component ([A-Za-z0-9._-], no separators)"
    if os.sep in name or (os.altsep and os.altsep in name):
        return "skill name must not contain path separators"
    return None


def sync(home: Path, *, name: str, source_root: str, target: str, apply: bool = False) -> dict:
    """Dry-run by default. Link only explicit, instruction-only, inspected skills."""
    roots = skill_roots(home)
    actions: list[dict] = []
    conflicts: list[dict] = []

    def result() -> dict:
        return {"schema": SCHEMA, "apply": apply, "actions": actions, "conflicts": conflicts}

    error = _validate_name(name)
    if error:
        conflicts.append({"code": "invalid-name", "name": name, "message": error})
        return result()

    source_base = _root_path(source_root, roots)
    target_base = roots.get(target)
    if source_base is None:
        conflicts.append({"code": "source-root-not-allowlisted", "source_root": source_root,
                          "message": "source root must be a known user-level skill root"})
    if target_base is None:
        conflicts.append({"code": "target-not-allowlisted", "target": target,
                          "message": "target must be one of: " + ", ".join(ROOT_IDS)})
    if conflicts:
        return result()

    source_status = _root_status(home, source_base)
    target_status = _root_status(home, target_base)
    target_root_id = target
    if not source_status["trusted"]:
        conflicts.append({"code": "source-root-untrusted", "source_root": source_root,
                          "message": source_status["reason"] or "source root failed validation"})
    if not target_status["trusted"]:
        conflicts.append({"code": "target-root-untrusted", "target_root": target_root_id,
                          "message": target_status["reason"] or "target root failed validation"})
    if conflicts:
        return result()

    source = source_base / name
    if not os.path.lexists(source):
        conflicts.append({"code": "source-missing", "name": name, "source": str(source),
                          "message": "skill directory does not exist in the source root"})
        return result()
    if not os.path.isdir(source):
        conflicts.append({"code": "source-missing", "name": name, "source": str(source),
                          "message": "source is not a directory"})
        return result()
    if os.path.realpath(source) == os.path.realpath(source_base):
        conflicts.append({"code": "whole-root-link", "name": name,
                          "message": "refusing to link the whole skill root"})
        return result()

    trusted_bases = [
        Path(os.path.realpath(roots[root_id]))
        for root_id in ROOT_IDS
        if _root_status(home, roots[root_id])["trusted"]
    ]
    info = inspect_skill(source, source_base, source_root=source_root,
                         allowed_bases=trusted_bases)
    if info["escapes_root"]:
        conflicts.append({"code": "source-escape", "name": name, "source": str(source),
                          "message": "source resolves outside its allowlisted root"})
    if not info["shareable"]:
        conflicts.append({"code": "needs-review", "name": name, "source": str(source),
                          "categories": info["categories"],
                          "review_reasons": info["review_reasons"],
                          "message": "only instruction-only skills may be linked automatically"})

    target_path = target_base / name
    same_source = False
    if os.path.lexists(target_path):
        existing = None
        try:
            existing = os.readlink(target_path)
        except OSError:
            pass
        same_source = (
            existing is not None
            and os.path.realpath(target_path) == os.path.realpath(source)
        )
        if not same_source:
            conflicts.append({"code": "target-exists", "name": name, "target_path": str(target_path),
                              "existing_target": existing, "same_source": False,
                              "message": "target exists (including dangling symlinks); left untouched"})
    if conflicts:
        return result()

    action = {
        "name": name,
        "source": str(source),
        "target": str(target_path),
        "target_root": target,
        "hash": info["hash"],
        "categories": info["categories"],
        "compatibility": info["compatibility"],
        "supporting": info["supporting"],
        "applied": False,
        "action": "already-linked" if same_source else "would-link",
        "same_source": same_source,
    }
    if same_source:
        actions.append(action)
        return result()
    if apply:
        try:
            target_base.mkdir(parents=True, exist_ok=True)
            os.symlink(os.path.abspath(source), target_path)
        except FileExistsError:
            conflicts.append({"code": "target-exists", "name": name, "target_path": str(target_path),
                              "message": "target appeared during apply; left untouched"})
            return result()
        except OSError as exc:
            conflicts.append({"code": "link-failed", "name": name, "target_path": str(target_path),
                              "message": str(exc)})
            return result()
        action["action"] = "linked"
        action["applied"] = True
    actions.append(action)
    return result()


def status(home: Path, project_roots: list[Path] | None = None) -> dict:
    report = inventory(home, project_roots)
    by_compatibility: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for skill in report["skills"]:
        by_compatibility[skill["compatibility"]] = by_compatibility.get(skill["compatibility"], 0) + 1
        for category in skill["categories"]:
            by_category[category] = by_category.get(category, 0) + 1
    roots = skill_roots(home)
    targets = {}
    for root_id, root in roots.items():
        root_status = _root_status(home, root)
        count = 0
        if root_status["trusted"] and root.is_dir():
            count = len(_list_skill_dirs(root)[0])
        targets[root_id] = {
            "path": str(root),
            "exists": root.is_dir() and root_status["trusted"],
            "trusted": root_status["trusted"],
            "skills": count,
        }
    return {
        "schema": SCHEMA,
        "home": str(home),
        "compatibility": by_compatibility,
        "categories": by_category,
        "shareable": sorted(s["name"] for s in report["skills"] if s["shareable"]),
        "roots": targets,
        "verified_compatibility": False,
        "security_note": "static heuristics only; not a security proof",
    }


def _emit(payload: dict) -> int:
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0 if not payload.get("conflicts") else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and opt-in share agent skills")
    parser.add_argument("--home", type=Path, default=Path.home(),
                        help="Home whose skill roots are inspected")
    sub = parser.add_subparsers(dest="command")
    parser.set_defaults(command="inventory", project_root=[], shareable_only=False)

    inventory_parser = sub.add_parser("inventory", help="Inspect known user roots and optional project roots")
    inventory_parser.add_argument("--project-root", type=Path, action="append", default=[])
    inventory_parser.add_argument("--shareable-only", action="store_true")

    inspect_parser = sub.add_parser("inspect", help="Inspect one explicitly named skill")
    inspect_parser.add_argument("--name", required=True)
    inspect_parser.add_argument("--source-root", required=True)

    status_parser = sub.add_parser("status", help="Summarise roots, categories and shareable skills")
    status_parser.add_argument("--project-root", type=Path, action="append", default=[])

    sync_parser = sub.add_parser("sync", help="Dry-run (default) or apply one explicit symlink")
    sync_parser.add_argument("--name", required=True)
    sync_parser.add_argument("--source-root", required=True)
    sync_parser.add_argument("--target", required=True, choices=ROOT_IDS)
    sync_parser.add_argument("--apply", action="store_true")

    args = parser.parse_args(argv)
    command = args.command or "inventory"
    home = Path(args.home).expanduser()

    if command == "inventory":
        report = inventory(home, list(args.project_root))
        if args.shareable_only:
            report["skills"] = [skill for skill in report["skills"] if skill["shareable"]]
        return _emit(report)
    if command == "inspect":
        roots = skill_roots(home)
        error = _validate_name(args.name)
        if error:
            return _emit({"schema": SCHEMA, "actions": [], "conflicts": [
                {"code": "invalid-name", "name": args.name, "message": error}]})
        source_base = _root_path(args.source_root, roots)
        if source_base is None:
            return _emit({"schema": SCHEMA, "actions": [], "conflicts": [
                {"code": "source-root-not-allowlisted", "source_root": args.source_root,
                 "message": "source root must be a known user-level skill root"}]})
        root_status = _root_status(home, source_base)
        if not root_status["trusted"]:
            return _emit({"schema": SCHEMA, "actions": [], "conflicts": [
                {"code": "source-root-untrusted", "source_root": args.source_root,
                 "message": root_status["reason"] or "source root failed validation"}]})
        source = source_base / args.name
        if not os.path.isdir(source):
            return _emit({"schema": SCHEMA, "actions": [], "conflicts": [
                {"code": "source-missing", "name": args.name, "source": str(source),
                 "message": "skill directory does not exist"}]})
        trusted_bases = [
            Path(os.path.realpath(roots[root_id]))
            for root_id in ROOT_IDS
            if _root_status(home, roots[root_id])["trusted"]
        ]
        report = inspect_skill(source, source_base, source_root=args.source_root,
                               allowed_bases=trusted_bases)
        payload: dict = {"schema": SCHEMA, "skill": report}
        if not report["shareable"]:
            payload["conflicts"] = [{
                "code": "source-escape" if report["escapes_root"] else "needs-review",
                "name": report["name"],
                "review_reasons": report["review_reasons"],
                "message": "skill is refused or needs review and is not shareable",
            }]
        return _emit(payload)
    if command == "status":
        return _emit(status(home, list(args.project_root)))
    if command == "sync":
        return _emit(sync(home, name=args.name, source_root=args.source_root,
                          target=args.target, apply=args.apply))
    parser.error(f"unknown command {command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
