"""Precision editing tools: validated multi-edit with dry-run diff and atomic multi-file unified diff patching."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import BridgerError, Workspace, select_workspace
from .security import resolve_in_workspace
from .tools_fs import atomic_write_text, sha256_bytes

_HUNK_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")


def _apply_one_replacement(content: str, target: str, replacement: str, *, replace_all: bool) -> Tuple[str, int]:
    if not target:
        raise BridgerError("empty_target", "Edit target text must not be empty.", 400)
    count = content.count(target)
    if count == 0:
        raise BridgerError("target_not_found", f"Target text not found: {target[:120]!r}", 404)
    if count > 1 and not replace_all:
        raise BridgerError(
            "target_ambiguous",
            f"Target text matched {count} times; provide more surrounding context or set replace_all=True.",
            409,
        )
    updated = content.replace(target, replacement) if replace_all else content.replace(target, replacement, 1)
    return updated, (count if replace_all else 1)


def _make_unified_diff(rel_path: str, before: str, after: str, max_chars: int = 16000) -> Tuple[str, bool]:
    diff_lines = list(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            n=3,
        )
    )
    txt = "".join(diff_lines)
    if len(txt) > max_chars:
        return txt[:max_chars] + "\n... (diff truncated)", True
    return txt, False


def tool_edit_file(
    workspaces: Sequence[Workspace],
    *,
    path: str,
    edits: Optional[List[Dict[str, str]]] = None,
    target: str = "",
    replacement: str = "",
    replace_all: bool = False,
    expected_sha256: str = "",
    dry_run: bool = False,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Validate and apply one or more exact text replacements atomically (supports dry_run preview)."""
    ws = select_workspace(workspaces, workspace)
    fp, rel = resolve_in_workspace(
        ws, path, allow_root=False, allow_secrets=allow_secrets, forbid_git_dir=True
    )
    if not fp.is_file():
        raise BridgerError("file_not_found", f"File not found: {rel}", 404)

    raw_before = fp.read_bytes()
    actual_sha = sha256_bytes(raw_before)
    exp = str(expected_sha256 or "").strip().lower()
    if exp and actual_sha != exp:
        raise BridgerError(
            "hash_mismatch",
            f"File {rel} changed on disk (expected {exp[:12]}, got {actual_sha[:12]}). Re-read before editing.",
            409,
        )

    before = raw_before.decode("utf-8")
    edit_pairs: List[Tuple[str, str]] = []
    if edits:
        for item in edits:
            if not isinstance(item, dict) or "target" not in item or "replacement" not in item:
                raise BridgerError("invalid_edit_format", "Each item in 'edits' must have 'target' and 'replacement'.", 400)
            edit_pairs.append((str(item["target"]), str(item["replacement"])))
    else:
        edit_pairs.append((target, replacement))

    # Pre-validate all targets before mutating anything.
    for tgt, _ in edit_pairs:
        if not tgt:
            raise BridgerError("empty_target", "Edit target text must not be empty.", 400)
        count = before.count(tgt)
        if count == 0:
            raise BridgerError("target_not_found", f"Target text not found: {tgt[:120]!r}", 404)
        if count > 1 and not replace_all:
            raise BridgerError(
                "target_ambiguous",
                f"Target text matched {count} times; provide more surrounding context or set replace_all=True.",
                409,
            )

    after = before
    total_replacements = 0
    for tgt, rep in edit_pairs:
        after, n = _apply_one_replacement(after, tgt, rep, replace_all=bool(replace_all))
        total_replacements += n

    diff_preview, diff_trunc = _make_unified_diff(rel, before, after)
    if not dry_run:
        atomic_write_text(fp, after)

    return {
        "workspace": ws.name,
        "path": rel,
        "dry_run": bool(dry_run),
        "replacements": total_replacements,
        "sha256": sha256_bytes(after.encode("utf-8")),
        "diff": diff_preview,
        "diff_truncated": diff_trunc,
    }


@dataclass
class _Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: List[str]


@dataclass
class _FilePatch:
    old_path: str
    new_path: str
    hunks: List[_Hunk]


def _clean_patch_path(header_val: str) -> str:
    # Strip trailing timestamp/tab metadata and standard git a/ or b/ prefixes.
    part = header_val.split("\t", 1)[0].strip()
    if part.startswith('"') and part.endswith('"') and len(part) >= 2:
        part = part[1:-1]
    if part == "/dev/null":
        return "/dev/null"
    if part.startswith(("a/", "b/")):
        part = part[2:]
    return part


def _parse_unified_diff(patch_text: str) -> List[_FilePatch]:
    lines = patch_text.replace("\r\n", "\n").split("\n")
    idx = 0
    n = len(lines)
    patches: List[_FilePatch] = []

    while idx < n:
        line = lines[idx]
        if line.startswith("--- "):
            if idx + 1 >= n or not lines[idx + 1].startswith("+++ "):
                raise BridgerError("invalid_patch", f"Missing '+++' header after line {idx + 1}.", 400)
            old_p = _clean_patch_path(line[4:])
            new_p = _clean_patch_path(lines[idx + 1][4:])
            idx += 2
            hunks: List[_Hunk] = []
            while idx < n:
                cur = lines[idx]
                if cur.startswith("--- ") or cur.startswith("diff --git "):
                    break
                m = _HUNK_RE.match(cur)
                if not m:
                    idx += 1
                    continue
                old_start = int(m.group(1))
                old_count = int(m.group(2)) if m.group(2) is not None else 1
                new_start = int(m.group(3))
                new_count = int(m.group(4)) if m.group(4) is not None else 1
                idx += 1
                hunk_lines: List[str] = []
                old_seen = 0
                new_seen = 0
                while idx < n and (old_seen < old_count or new_seen < new_count):
                    hl = lines[idx]
                    if hl.startswith("\\ No newline at end of file"):
                        hunk_lines.append(hl)
                        idx += 1
                        continue
                    if not hl:
                        # Empty context line if trailing space was stripped by caller
                        hunk_lines.append(" ")
                        old_seen += 1
                        new_seen += 1
                        idx += 1
                        continue
                    tag = hl[0]
                    if tag == " ":
                        hunk_lines.append(hl)
                        old_seen += 1
                        new_seen += 1
                    elif tag == "-":
                        hunk_lines.append(hl)
                        old_seen += 1
                    elif tag == "+":
                        hunk_lines.append(hl)
                        new_seen += 1
                    else:
                        break
                    idx += 1
                # Capture trailing "\ No newline at end of file" if immediately following
                if idx < n and lines[idx].startswith("\\ No newline at end of file"):
                    hunk_lines.append(lines[idx])
                    idx += 1
                if old_seen != old_count or new_seen != new_count:
                    raise BridgerError(
                        "invalid_patch",
                        f"Malformed hunk in {new_p or old_p}: expected -{old_count}/+{new_count}, got -{old_seen}/+{new_seen}.",
                        400,
                    )
                hunks.append(_Hunk(old_start, old_count, new_start, new_count, hunk_lines))
            if not hunks:
                raise BridgerError("invalid_patch", f"No hunks found for file {new_p or old_p}.", 400)
            patches.append(_FilePatch(old_path=old_p, new_path=new_p, hunks=hunks))
        else:
            idx += 1

    if not patches:
        raise BridgerError("invalid_patch", "No valid unified diff file headers ('--- ' / '+++ ') found.", 400)
    return patches


def _apply_hunks_to_lines(orig_lines: List[str], hunks: Sequence[_Hunk], label: str) -> Tuple[List[str], int, int]:
    result = list(orig_lines)
    offset = 0
    added = 0
    removed = 0

    for h in hunks:
        expected_old = [hl[1:] for hl in h.lines if hl.startswith((" ", "-"))]
        replacement_new = [hl[1:] for hl in h.lines if hl.startswith((" ", "+"))]
        added += sum(1 for hl in h.lines if hl.startswith("+"))
        removed += sum(1 for hl in h.lines if hl.startswith("-"))

        pos = max(0, (h.old_start - 1) + offset) if h.old_start > 0 else 0

        # Allow small +/- 5 line fuzz if exact position shifted slightly.
        match_pos: Optional[int] = None
        if result[pos : pos + len(expected_old)] == expected_old:
            match_pos = pos
        else:
            for delta in range(1, 6):
                for cand in (pos - delta, pos + delta):
                    if 0 <= cand and result[cand : cand + len(expected_old)] == expected_old:
                        match_pos = cand
                        break
                if match_pos is not None:
                    break

        if match_pos is None:
            raise BridgerError(
                "patch_conflict",
                f"Hunk at line {h.old_start} failed to match context in {label}.",
                409,
            )

        result[match_pos : match_pos + len(expected_old)] = replacement_new
        offset += len(replacement_new) - len(expected_old)

    return result, added, removed


def tool_apply_patch(
    workspaces: Sequence[Workspace],
    *,
    patch: str,
    dry_run: bool = False,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Apply a multi-file unified diff atomically (validates all hunks in memory before writing)."""
    ws = select_workspace(workspaces, workspace)
    if not str(patch or "").strip():
        raise BridgerError("empty_patch", "Parameter 'patch' must not be empty.", 400)

    file_patches = _parse_unified_diff(patch)

    # Phase 1: Validate and compute all resulting file states in memory (all-or-nothing).
    planned: List[Dict[str, Any]] = []
    seen_targets: set[Path] = set()

    for fp_spec in file_patches:
        is_create = fp_spec.old_path == "/dev/null"
        is_delete = fp_spec.new_path == "/dev/null"
        if is_create and is_delete:
            raise BridgerError("invalid_patch", "Patch entry cannot have both /dev/null source and destination.", 400)

        rel_in = fp_spec.old_path if is_delete else fp_spec.new_path
        target, rel = resolve_in_workspace(
            ws, rel_in, allow_root=False, allow_secrets=allow_secrets, forbid_git_dir=True
        )
        if target in seen_targets:
            raise BridgerError("duplicate_patch_target", f"File appears more than once in patch: {rel}", 400)
        seen_targets.add(target)

        if is_create:
            if target.exists():
                raise BridgerError("patch_conflict", f"Cannot create file that already exists: {rel}", 409)
            new_lines, added, removed = _apply_hunks_to_lines([], fp_spec.hunks, rel)
            no_trailing_nl = any(hl.startswith("\\ No newline") for hl in fp_spec.hunks[-1].lines)
            new_text = "\n".join(new_lines) + ("" if (no_trailing_nl or not new_lines) else "\n")
            planned.append({
                "op": "create",
                "target": target,
                "path": rel,
                "content": new_text,
                "added": added,
                "removed": removed,
            })
        elif is_delete:
            if not target.is_file():
                raise BridgerError("file_not_found", f"Cannot delete missing file: {rel}", 404)
            orig_lines = target.read_text(encoding="utf-8").splitlines()
            new_lines, added, removed = _apply_hunks_to_lines(orig_lines, fp_spec.hunks, rel)
            if new_lines:
                raise BridgerError("patch_conflict", f"Delete patch did not remove all lines of {rel}.", 409)
            planned.append({
                "op": "delete",
                "target": target,
                "path": rel,
                "content": None,
                "added": added,
                "removed": removed,
            })
        else:
            if not target.is_file():
                raise BridgerError("file_not_found", f"Patch target file not found: {rel}", 404)
            orig_text = target.read_text(encoding="utf-8")
            had_trailing_nl = orig_text.endswith("\n")
            orig_lines = orig_text.splitlines()
            new_lines, added, removed = _apply_hunks_to_lines(orig_lines, fp_spec.hunks, rel)
            no_trailing_nl = any(hl.startswith("\\ No newline") for hl in fp_spec.hunks[-1].lines)
            keep_nl = False if no_trailing_nl else (had_trailing_nl or bool(new_lines))
            new_text = "\n".join(new_lines) + ("\n" if (keep_nl and new_lines) else "")
            planned.append({
                "op": "modify",
                "target": target,
                "path": rel,
                "content": new_text,
                "added": added,
                "removed": removed,
            })

    # Phase 2: Commit to disk only if dry_run is False.
    summary: List[Dict[str, Any]] = []
    for item in planned:
        if not dry_run:
            if item["op"] == "delete":
                item["target"].unlink()
            else:
                atomic_write_text(item["target"], item["content"])
        entry: Dict[str, Any] = {
            "path": item["path"],
            "operation": item["op"],
            "added": item["added"],
            "removed": item["removed"],
        }
        if item["content"] is not None:
            entry["sha256"] = sha256_bytes(item["content"].encode("utf-8"))
        summary.append(entry)

    return {
        "workspace": ws.name,
        "dry_run": bool(dry_run),
        "files_changed": len(summary),
        "files": summary,
    }