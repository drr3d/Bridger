"""Filesystem tools: directory tree, batch file reads with SHA-256, atomic writes, and safe file ops."""
from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
import struct
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .config import BridgerError, Workspace, select_workspace
from .security import (
    is_secret_path,
    load_ignore_patterns,
    matches_ignore_patterns,
    resolve_in_workspace,
    should_ignore_dir,
)

MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024
MAX_BATCH_FILES = 15
MAX_LINES_PER_READ = 500


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write_text(target: Path, content: str) -> None:
    """Write UTF-8 text atomically via temp file + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".bridger_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def detect_image_dimensions(raw: bytes) -> Optional[Dict[str, Any]]:
    """Inspect PNG, GIF, JPEG, or WEBP headers without external libraries."""
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", raw[16:24])
        return {"format": "png", "width": w, "height": h}
    if len(raw) >= 10 and raw[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", raw[6:10])
        return {"format": "gif", "width": w, "height": h}
    if len(raw) >= 30 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        chunk = raw[12:16]
        if chunk == b"VP8X" and len(raw) >= 30:
            w = 1 + int.from_bytes(raw[24:27], "little")
            h = 1 + int.from_bytes(raw[27:30], "little")
            return {"format": "webp", "width": w, "height": h}
        return {"format": "webp"}
    if len(raw) >= 4 and raw[:2] == b"\xff\xd8":
        i = 2
        n = len(raw)
        while i + 9 < n:
            if raw[i] != 0xFF:
                i += 1
                continue
            marker = raw[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                h, w = struct.unpack(">HH", raw[i + 5 : i + 9])
                return {"format": "jpeg", "width": w, "height": h}
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                i += 2
            else:
                if i + 4 > n:
                    break
                seg_len = struct.unpack(">H", raw[i + 2 : i + 4])[0]
                if seg_len < 2:
                    break
                i += 2 + seg_len
        return {"format": "jpeg"}
    return None


def iter_workspace_files(
    root_dir: Path,
    workspace_root: Path,
    *,
    max_depth: int = 4,
    include_hidden: bool = False,
    extra_ignores: Sequence[str] = (),
) -> Iterable[Path]:
    """Depth-bounded directory walk pruning noise dirs, escaping symlinks, and .bridgerignore patterns."""
    root_res = root_dir.resolve()
    ws_res = workspace_root.resolve()
    stack: List[Tuple[Path, int]] = [(root_res, 0)]

    while stack:
        cur, depth = stack.pop()
        try:
            entries = sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError:
            continue
        subdirs: List[Tuple[Path, int]] = []
        for entry in entries:
            if entry.is_symlink():
                try:
                    entry.resolve().relative_to(ws_res)
                except ValueError:
                    continue
            name = entry.name
            if not include_hidden and name.startswith(".") and name not in (".github", ".gitignore", ".bridgerignore"):
                if entry.is_dir() and should_ignore_dir(name):
                    continue
                if entry.is_dir():
                    continue
            try:
                rel_posix = entry.relative_to(ws_res).as_posix()
            except ValueError:
                continue
            if extra_ignores and matches_ignore_patterns(rel_posix, name, extra_ignores):
                continue
            if entry.is_dir():
                if should_ignore_dir(name):
                    continue
                yield entry
                if depth + 1 < max_depth:
                    subdirs.append((entry, depth + 1))
            else:
                yield entry
        for sub in reversed(subdirs):
            stack.append(sub)


def tool_tree(
    workspaces: Sequence[Workspace],
    *,
    path: str = "",
    depth: int = 4,
    glob: str = "",
    max_results: int = 300,
    include_hidden: bool = False,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """List workspace files and directories with sizes and types."""
    ws = select_workspace(workspaces, workspace)
    target, rel_base = resolve_in_workspace(ws, path, allow_root=True, allow_secrets=allow_secrets)
    if not target.is_dir():
        raise BridgerError("not_a_directory", f"Not a directory: {rel_base or '.'}", 400)

    max_d = max(1, min(10, int(depth or 4)))
    limit = max(1, min(1000, int(max_results or 300)))
    pat = str(glob or "").strip()
    ignores = load_ignore_patterns(ws.root)

    items: List[Dict[str, Any]] = []
    truncated = False
    for entry in iter_workspace_files(
        target,
        ws.root,
        max_depth=max_d,
        include_hidden=bool(include_hidden),
        extra_ignores=ignores,
    ):
        rel = entry.relative_to(ws.root).as_posix()
        if not allow_secrets and is_secret_path(rel):
            continue
        if pat and not fnmatch.fnmatch(entry.name, pat) and not fnmatch.fnmatch(rel, pat):
            continue
        is_dir = entry.is_dir()
        size = None
        if not is_dir:
            try:
                size = entry.stat().st_size
            except OSError:
                size = None
        items.append({
            "path": rel + ("/" if is_dir else ""),
            "type": "dir" if is_dir else "file",
            "size": size,
        })
        if len(items) >= limit:
            truncated = True
            break

    return {
        "workspace": ws.name,
        "base": rel_base or ".",
        "count": len(items),
        "truncated": truncated,
        "items": items,
    }


def _read_one_file(
    ws: Workspace,
    spec: Dict[str, Any],
    *,
    include_hash: bool,
    allow_secrets: bool,
) -> Dict[str, Any]:
    raw_path = str(spec.get("path") or "").strip()
    if not raw_path:
        return {"ok": False, "path": "", "code": "path_required", "error": "File entry requires 'path'."}
    try:
        target, rel = resolve_in_workspace(ws, raw_path, allow_root=False, allow_secrets=allow_secrets)
    except BridgerError as exc:
        return {"ok": False, "path": raw_path, "code": exc.code, "error": exc.message}

    if not target.is_file():
        return {"ok": False, "path": rel, "code": "file_not_found", "error": f"File not found: {rel}"}

    size = target.stat().st_size
    if size > MAX_TEXT_FILE_BYTES:
        return {
            "ok": False,
            "path": rel,
            "code": "file_too_large",
            "size": size,
            "error": f"File exceeds {MAX_TEXT_FILE_BYTES // (1024 * 1024)} MB limit ({size} bytes).",
        }

    raw = target.read_bytes()
    digest = sha256_bytes(raw) if include_hash else None
    if b"\x00" in raw[:4096]:
        img = detect_image_dimensions(raw)
        res: Dict[str, Any] = {
            "ok": True,
            "path": rel,
            "binary": True,
            "size": size,
            "image": img,
        }
        if digest:
            res["sha256"] = digest
        return res

    text = raw.decode("utf-8", "replace")
    lines = text.splitlines()
    total = len(lines)
    start = max(1, int(spec.get("start_line") or 1))
    default_end = start + 249
    end = min(total, max(start, int(spec.get("end_line") or default_end))) if total > 0 else 0
    if total > 0 and (end - start + 1) > MAX_LINES_PER_READ:
        end = start + MAX_LINES_PER_READ - 1
    numbered = [f"{i}: {lines[i - 1]}" for i in range(start, min(end, total) + 1)] if total > 0 else []

    out: Dict[str, Any] = {
        "ok": True,
        "path": rel,
        "binary": False,
        "size": size,
        "total_lines": total,
        "start_line": start if total else 0,
        "end_line": min(end, total) if total else 0,
        "truncated": bool(total and end < total),
        "content": "\n".join(numbered),
    }
    if digest:
        out["sha256"] = digest
    return out


def tool_read_files(
    workspaces: Sequence[Workspace],
    *,
    files: Sequence[Any],
    include_hash: bool = True,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Read 1 to 15 files in a single batch call with line numbers and SHA-256 hashes."""
    ws = select_workspace(workspaces, workspace)
    if not files:
        raise BridgerError("files_required", "Parameter 'files' must contain at least one file entry.", 400)
    if len(files) > MAX_BATCH_FILES:
        raise BridgerError(
            "too_many_files",
            f"At most {MAX_BATCH_FILES} files may be read in a single call.",
            400,
        )

    results: List[Dict[str, Any]] = []
    for item in files:
        if isinstance(item, str):
            spec: Dict[str, Any] = {"path": item}
        elif isinstance(item, dict):
            spec = item
        else:
            results.append({"ok": False, "path": "", "code": "invalid_entry", "error": "Each item must be a path or object."})
            continue
        results.append(_read_one_file(ws, spec, include_hash=bool(include_hash), allow_secrets=allow_secrets))

    return {
        "workspace": ws.name,
        "count": len(results),
        "files": results,
    }


def tool_write_file(
    workspaces: Sequence[Workspace],
    *,
    path: str,
    content: str,
    overwrite: bool = False,
    append: bool = False,
    expected_sha256: str = "",
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Atomically write or append UTF-8 text to a file with optional SHA-256 optimistic locking."""
    ws = select_workspace(workspaces, workspace)
    target, rel = resolve_in_workspace(
        ws, path, allow_root=False, allow_secrets=allow_secrets, forbid_git_dir=True
    )
    if append and overwrite:
        raise BridgerError("mode_conflict", "Cannot use append=True and overwrite=True together.", 400)

    exists = target.exists()
    if exists and target.is_dir():
        raise BridgerError("target_is_directory", f"Target path is a directory: {rel}", 409)
    if exists and not overwrite and not append:
        raise BridgerError(
            "file_exists",
            f"File already exists ({rel}); pass overwrite=True or append=True.",
            409,
        )

    exp = str(expected_sha256 or "").strip().lower()
    if exp:
        if not exists:
            raise BridgerError("hash_mismatch", f"Expected existing file with sha256={exp}, but {rel} does not exist.", 409)
        actual = sha256_bytes(target.read_bytes())
        if actual != exp:
            raise BridgerError(
                "hash_mismatch",
                f"File {rel} changed on disk (expected {exp[:12]}, got {actual[:12]}). Re-read before writing.",
                409,
            )

    if append and exists:
        final_text = target.read_text(encoding="utf-8") + content
    else:
        final_text = content

    atomic_write_text(target, final_text)
    raw_written = final_text.encode("utf-8")
    return {
        "workspace": ws.name,
        "path": rel,
        "bytes_written": len(raw_written),
        "sha256": sha256_bytes(raw_written),
    }


def tool_file_ops(
    workspaces: Sequence[Workspace],
    *,
    action: str,
    path: str,
    destination: str = "",
    overwrite: bool = False,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Perform safe single-target file operations: stat, mkdir, move, copy, delete."""
    ws = select_workspace(workspaces, workspace)
    act = str(action or "").strip().lower()

    if act == "stat":
        target, rel = resolve_in_workspace(ws, path, allow_root=True, allow_secrets=allow_secrets)
        if not target.exists():
            return {"workspace": ws.name, "path": rel or ".", "exists": False}
        st = target.stat()
        info: Dict[str, Any] = {
            "workspace": ws.name,
            "path": rel or ".",
            "exists": True,
            "type": "dir" if target.is_dir() else "file",
            "size": st.st_size,
            "mtime": round(st.st_mtime, 3),
        }
        if target.is_file() and st.st_size <= MAX_TEXT_FILE_BYTES:
            info["sha256"] = sha256_bytes(target.read_bytes())
        return info

    if act == "mkdir":
        dp, rel = resolve_in_workspace(ws, path, allow_root=False, allow_secrets=allow_secrets, forbid_git_dir=True)
        dp.mkdir(parents=True, exist_ok=True)
        return {"workspace": ws.name, "path": rel, "created": True}

    if act in ("move", "rename", "copy"):
        src, rel_src = resolve_in_workspace(ws, path, allow_root=False, allow_secrets=allow_secrets, forbid_git_dir=True)
        dst, rel_dst = resolve_in_workspace(
            ws, destination, allow_root=False, allow_secrets=allow_secrets, forbid_git_dir=True
        )
        if not src.exists():
            raise BridgerError("file_not_found", f"Source not found: {rel_src}", 404)
        if src.is_dir():
            raise BridgerError("directory_op_blocked", f"Only single-file {act} is allowed.", 403)
        if src == dst:
            return {"workspace": ws.name, "from": rel_src, "to": rel_dst, "changed": False}
        if dst.exists():
            if dst.is_dir():
                raise BridgerError("target_is_directory", f"Destination is a directory: {rel_dst}", 409)
            if not overwrite:
                raise BridgerError("file_exists", f"Destination exists ({rel_dst}); set overwrite=True.", 409)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if act == "copy":
            shutil.copy2(src, dst)
        else:
            os.replace(src, dst)
        return {"workspace": ws.name, "action": act, "from": rel_src, "to": rel_dst, "changed": True}

    if act == "delete":
        fp, rel = resolve_in_workspace(ws, path, allow_root=False, allow_secrets=allow_secrets, forbid_git_dir=True)
        if not fp.exists():
            raise BridgerError("file_not_found", f"File not found: {rel}", 404)
        if fp.is_dir():
            raise BridgerError("directory_delete_blocked", "Recursive directory deletion is blocked; delete single files only.", 403)
        fp.unlink()
        return {"workspace": ws.name, "path": rel, "deleted": True}

    raise BridgerError("unknown_action", f"Unknown file_ops action {action!r}. Use stat, mkdir, move, copy, or delete.", 400)