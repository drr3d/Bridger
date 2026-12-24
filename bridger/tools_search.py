"""Code search and intelligence tools: ripgrep/Python search, AST & regex symbol outlines, and references."""
from __future__ import annotations

import ast
import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .config import BridgerError, Workspace, select_workspace
from .security import (
    IGNORED_DIRS,
    is_secret_path,
    load_ignore_patterns,
    matches_ignore_patterns,
    resolve_in_workspace,
)
from .tools_fs import iter_workspace_files

_MAX_SEARCH_FILE_BYTES = 1024 * 1024


def _run_rg(
    ws: Workspace,
    target: Path,
    *,
    pattern: str,
    is_regex: bool,
    case_insensitive: bool,
    glob_pat: str,
    context_lines: int,
    max_results: int,
    allow_secrets: bool,
) -> Optional[Tuple[List[Dict[str, Any]], bool]]:
    rg_bin = shutil.which("rg")
    if not rg_bin:
        return None
    cmd = [rg_bin, "--json", "--no-messages", "--max-filesize", "1M"]
    if not is_regex:
        cmd.append("--fixed-strings")
    if case_insensitive:
        cmd.append("--ignore-case")
    if context_lines > 0:
        cmd.extend(["--context", str(context_lines)])
    for d in sorted(IGNORED_DIRS):
        cmd.extend(["--glob", f"!{d}/**"])
    cmd.extend(["--glob", "!.venv*/**"])
    for pat in load_ignore_patterns(ws.root):
        cmd.extend(["--glob", f"!{pat}"])
        cmd.extend(["--glob", f"!{pat}/**"])
    if glob_pat:
        cmd.extend(["--glob", glob_pat])
    cmd.extend(["--", pattern, str(target)])

    kwargs: Dict[str, Any] = {}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        res = subprocess.run(
            cmd,
            cwd=str(ws.root),
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            **kwargs,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    if res.returncode == 2:
        stderr_txt = (res.stderr or "").strip()
        if "regex" in stderr_txt.lower():
            raise BridgerError("invalid_regex", f"Invalid regex pattern: {stderr_txt}", 400)
        return None
    if res.returncode not in (0, 1):
        return None

    hits: List[Dict[str, Any]] = []
    truncated = False
    for raw_line in (res.stdout or "").splitlines():
        if not raw_line.strip():
            continue
        try:
            ev = json.loads(raw_line)
        except ValueError:
            continue
        if ev.get("type") != "match":
            continue
        data = ev.get("data") or {}
        path_txt = ((data.get("path") or {}).get("text") or "").strip()
        if not path_txt:
            continue
        try:
            fp = Path(path_txt)
            fp = (ws.root / fp).resolve() if not fp.is_absolute() else fp.resolve()
            rel = fp.relative_to(ws.root).as_posix()
        except (OSError, ValueError):
            continue
        if not allow_secrets and is_secret_path(rel):
            continue
        line_no = int(data.get("line_number") or 0)
        line_txt = ((data.get("lines") or {}).get("text") or "").rstrip("\r\n")
        entry: Dict[str, Any] = {"path": rel, "line": line_no, "text": line_txt[:400]}
        if context_lines > 0 and fp.is_file():
            try:
                all_lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
                lo = max(0, line_no - 1 - context_lines)
                hi = min(len(all_lines), line_no + context_lines)
                entry["context"] = [f"{j + 1}: {all_lines[j][:300]}" for j in range(lo, hi)]
            except OSError:
                pass
        hits.append(entry)
        if len(hits) >= max_results:
            truncated = True
            break
    return hits, truncated


def tool_search(
    workspaces: Sequence[Workspace],
    *,
    pattern: str,
    path: str = "",
    glob: str = "",
    is_regex: bool = False,
    case_insensitive: bool = False,
    context_lines: int = 0,
    max_results: int = 150,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Search code across a workspace using ripgrep when available, with a Python fallback."""
    if not str(pattern or ""):
        raise BridgerError("pattern_required", "Parameter 'pattern' is required.", 400)
    ws = select_workspace(workspaces, workspace)
    target, rel_base = resolve_in_workspace(ws, path, allow_root=True, allow_secrets=allow_secrets)
    limit = max(1, min(300, int(max_results or 150)))
    ctx = max(0, min(5, int(context_lines or 0)))
    glob_pat = str(glob or "").strip()

    rg_res = _run_rg(
        ws,
        target,
        pattern=pattern,
        is_regex=bool(is_regex),
        case_insensitive=bool(case_insensitive),
        glob_pat=glob_pat,
        context_lines=ctx,
        max_results=limit,
        allow_secrets=allow_secrets,
    )
    if rg_res is not None:
        hits, truncated = rg_res
        return {
            "workspace": ws.name,
            "base": rel_base or ".",
            "pattern": pattern,
            "engine": "rg",
            "count": len(hits),
            "truncated": truncated,
            "matches": hits,
        }

    flags = re.M | (re.I if case_insensitive else 0)
    try:
        rx = re.compile(pattern if is_regex else re.escape(pattern), flags)
    except re.error as exc:
        raise BridgerError("invalid_regex", f"Invalid regex pattern: {exc}", 400) from None

    ignores = load_ignore_patterns(ws.root)
    if target.is_file():
        file_iter: Iterable[Path] = [target]
    else:
        file_iter = (
            p
            for p in iter_workspace_files(target, ws.root, max_depth=12, include_hidden=False, extra_ignores=ignores)
            if p.is_file()
        )

    hits = []
    truncated = False
    for fp in file_iter:
        rel = fp.relative_to(ws.root).as_posix()
        if not allow_secrets and is_secret_path(rel):
            continue
        if ignores and matches_ignore_patterns(rel, fp.name, ignores):
            continue
        if glob_pat and not fnmatch.fnmatch(fp.name, glob_pat) and not fnmatch.fnmatch(rel, glob_pat):
            continue
        try:
            if fp.stat().st_size > _MAX_SEARCH_FILE_BYTES:
                continue
            raw = fp.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:1024]:
            continue
        lines = raw.decode("utf-8", "replace").splitlines()
        for idx_line, line_txt in enumerate(lines):
            if rx.search(line_txt):
                entry = {"path": rel, "line": idx_line + 1, "text": line_txt[:400]}
                if ctx > 0:
                    lo = max(0, idx_line - ctx)
                    hi = min(len(lines), idx_line + ctx + 1)
                    entry["context"] = [f"{j + 1}: {lines[j][:300]}" for j in range(lo, hi)]
                hits.append(entry)
                if len(hits) >= limit:
                    truncated = True
                    break
        if truncated:
            break

    return {
        "workspace": ws.name,
        "base": rel_base or ".",
        "pattern": pattern,
        "engine": "python",
        "count": len(hits),
        "truncated": truncated,
        "matches": hits,
    }


def _extract_python_symbols(text: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    tree = ast.parse(text)
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []

    def _visit_body(nodes: Sequence[ast.stmt], parent: str = "") -> None:
        for node in nodes:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                prefix = "." * (node.level or 0) + mod
                names = ", ".join(a.name for a in node.names[:6])
                imports.append(f"{prefix}: {names}" if prefix else names)
            elif isinstance(node, ast.ClassDef):
                symbols.append({
                    "kind": "class",
                    "name": node.name,
                    "parent": parent or None,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                })
                _visit_body(node.body, parent=node.name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = "method" if parent else "function"
                symbols.append({
                    "kind": kind,
                    "name": node.name,
                    "parent": parent or None,
                    "async": isinstance(node, ast.AsyncFunctionDef),
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                })

    _visit_body(tree.body)
    return symbols, imports


_REGEX_SYMBOL_SPECS: Dict[str, List[Tuple[str, re.Pattern[str]]]] = {
    "js": [
        ("class", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")),
        ("interface", re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)")),
        ("type", re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*=")),
        ("function", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s+([A-Za-z_$][\w$]*)")),
        ("function", re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>")),
    ],
    "go": [
        ("struct", re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+struct\b")),
        ("interface", re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+interface\b")),
        ("method", re.compile(r"^\s*func\s*\([^)]+\)\s+([A-Za-z_]\w*)\s*\(")),
        ("function", re.compile(r"^\s*func\s+([A-Za-z_]\w*)\s*\(")),
    ],
    "rust": [
        ("struct", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_]\w*)")),
        ("enum", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_]\w*)")),
        ("trait", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?trait\s+([A-Za-z_]\w*)")),
        ("impl", re.compile(r"^\s*impl(?:<[^>]+>)?\s+([A-Za-z_][\w:<>]*)")),
        ("function", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)")),
    ],
    "c_like": [
        ("class", re.compile(r"^\s*(?:public|private|protected|internal|final|abstract|\s)*\b(?:class|struct|interface|enum)\s+([A-Za-z_]\w*)")),
        ("function", re.compile(r"^\s*(?:[A-Za-z_][\w:*&<>\[\]]+\s+)+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{")),
    ],
}

_EXT_TO_LANG = {
    ".js": "js",
    ".mjs": "js",
    ".cjs": "js",
    ".jsx": "js",
    ".ts": "js",
    ".tsx": "js",
    ".go": "go",
    ".rs": "rust",
    ".java": "c_like",
    ".cs": "c_like",
    ".c": "c_like",
    ".h": "c_like",
    ".cpp": "c_like",
    ".hpp": "c_like",
    ".cc": "c_like",
}


def _extract_regex_symbols(text: str, lang: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    specs = _REGEX_SYMBOL_SPECS.get(lang, [])
    symbols: List[Dict[str, Any]] = []
    imports: List[str] = []
    for idx, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if lang == "js" and stripped.startswith("import "):
            imports.append(stripped[:140])
        elif lang == "rust" and stripped.startswith("use "):
            imports.append(stripped[:140])
        elif lang == "c_like" and stripped.startswith(("#include ", "import ")):
            imports.append(stripped[:140])
        for sym_kind, rx in specs:
            m = rx.match(line)
            if m:
                symbols.append({
                    "kind": sym_kind,
                    "name": m.group(1),
                    "parent": None,
                    "line": idx,
                    "end_line": idx,
                })
                break
    return symbols, imports


def tool_symbols(
    workspaces: Sequence[Workspace],
    *,
    path: str,
    kind: str = "",
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Extract a structured symbol outline (classes, functions, methods, structs, imports) from a source file."""
    ws = select_workspace(workspaces, workspace)
    target, rel = resolve_in_workspace(ws, path, allow_root=False, allow_secrets=allow_secrets)
    if not target.is_file():
        raise BridgerError("file_not_found", f"File not found: {rel}", 404)
    if target.stat().st_size > _MAX_SEARCH_FILE_BYTES:
        raise BridgerError("file_too_large", f"File too large for symbol extraction: {rel}", 413)

    text = target.read_text(encoding="utf-8", errors="replace")
    ext = target.suffix.lower()
    if ext == ".py":
        try:
            symbols, imports = _extract_python_symbols(text)
            parser_name = "python-ast"
        except SyntaxError as exc:
            raise BridgerError("syntax_error", f"Python syntax error in {rel} at line {exc.lineno}: {exc.msg}", 422) from None
    else:
        lang = _EXT_TO_LANG.get(ext, "")
        if not lang:
            raise BridgerError(
                "unsupported_language",
                f"Symbol extraction is not supported for '{ext or 'unknown'}' files. Use bridger_search instead.",
                400,
            )
        symbols, imports = _extract_regex_symbols(text, lang)
        parser_name = f"regex-{lang}"

    kind_filter = str(kind or "").strip().lower()
    if kind_filter:
        symbols = [s for s in symbols if str(s.get("kind", "")).lower() == kind_filter]

    return {
        "workspace": ws.name,
        "path": rel,
        "parser": parser_name,
        "count": len(symbols),
        "symbols": symbols,
        "imports": imports[:80],
    }


def tool_references(
    workspaces: Sequence[Workspace],
    *,
    symbol: str,
    path: str = "",
    glob: str = "",
    max_results: int = 100,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Find word-boundary references to a symbol across the workspace."""
    sym = str(symbol or "").strip()
    if not sym or not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", sym):
        raise BridgerError("invalid_symbol", f"Invalid symbol identifier: {symbol!r}", 400)
    res = tool_search(
        workspaces,
        pattern=rf"\b{re.escape(sym)}\b",
        path=path,
        glob=glob,
        is_regex=True,
        case_insensitive=False,
        context_lines=0,
        max_results=max_results,
        workspace=workspace,
        allow_secrets=allow_secrets,
    )
    res["symbol"] = sym
    return res