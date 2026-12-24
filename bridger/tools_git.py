"""Full local Git workflow tools with sub-repo support and secret-staging protection (never pushes)."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import BridgerError, Workspace, select_workspace
from .security import (
    is_secret_path,
    resolve_in_workspace,
    should_ignore_dir,
    validate_git_ref,
)

_MAX_GIT_TEXT = 24000
_BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")


def run_git(args: Sequence[str], cwd: Path, *, timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    kwargs: Dict[str, Any] = {}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **kwargs,
        )
    except subprocess.TimeoutExpired:
        raise BridgerError("git_timeout", f"Git command timed out after {timeout:.0f}s.", 504) from None
    except FileNotFoundError:
        raise BridgerError("git_not_found", "Git executable was not found on PATH.", 404) from None


def git_summary(repo_dir: Path) -> Dict[str, Any]:
    if not (repo_dir / ".git").exists():
        return {"is_git_repo": False}
    br = run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_dir, timeout=10)
    sha = run_git(["rev-parse", "--short", "HEAD"], repo_dir, timeout=10)
    st = run_git(["status", "-s"], repo_dir, timeout=10)
    dirty_lines = [ln for ln in (st.stdout or "").splitlines() if ln.strip()]
    return {
        "is_git_repo": True,
        "branch": (br.stdout or "").strip() if br.returncode == 0 else None,
        "head": (sha.stdout or "").strip() if sha.returncode == 0 else None,
        "dirty_count": len(dirty_lines),
        "sample_changes": dirty_lines[:20],
    }


def find_git_subrepos(root: Path, *, max_depth: int = 2, limit: int = 20) -> List[Dict[str, Any]]:
    """Discover nested git repositories or worktrees inside a workspace."""
    found: List[Dict[str, Any]] = []
    root_res = root.resolve()
    stack: List[Tuple[Path, int]] = [(root_res, 0)]
    while stack and len(found) < limit:
        cur, depth = stack.pop()
        if depth >= max_depth:
            continue
        try:
            entries = sorted(cur.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            continue
        subdirs: List[Tuple[Path, int]] = []
        for entry in entries:
            if not entry.is_dir() or entry.is_symlink() or should_ignore_dir(entry.name):
                continue
            if (entry / ".git").exists():
                info = git_summary(entry)
                found.append({
                    "path": entry.relative_to(root_res).as_posix(),
                    "branch": info.get("branch"),
                    "head": info.get("head"),
                    "dirty_count": info.get("dirty_count", 0),
                })
                if len(found) >= limit:
                    break
            elif depth + 1 < max_depth:
                subdirs.append((entry, depth + 1))
        for sub in reversed(subdirs):
            stack.append(sub)
    return found


def _resolve_git_cwd(ws: Workspace, subdir: str = "", *, allow_secrets: bool = False) -> Tuple[Path, str]:
    git_dir, rel_sub = resolve_in_workspace(
        ws, subdir or ".", allow_root=True, allow_secrets=allow_secrets, forbid_git_dir=True
    )
    if not git_dir.is_dir():
        raise BridgerError("subdir_not_found", f"Subdirectory not found: {rel_sub or '.'}", 404)
    return git_dir, rel_sub


def _rel_in_repo(
    ws: Workspace,
    git_cwd: Path,
    path_str: str,
    *,
    allow_secrets: bool = False,
    allow_root: bool = True,
    forbid_git_dir: bool = False,
) -> str:
    raw = str(path_str or "").replace("\\", "/").strip()
    if not raw or raw == ".":
        if not allow_root:
            raise BridgerError("path_required", "Parameter 'path' is required.", 400)
        return ""
    p_in = Path(raw)
    candidate_rel = raw
    if not p_in.is_absolute() and git_cwd != ws.root:
        sub_try = git_cwd / p_in
        if sub_try.exists() or not (ws.root / p_in).exists():
            try:
                candidate_rel = sub_try.resolve().relative_to(ws.root).as_posix()
            except (OSError, ValueError):
                candidate_rel = raw
    target, _ = resolve_in_workspace(
        ws,
        candidate_rel,
        allow_root=allow_root,
        allow_secrets=allow_secrets,
        forbid_git_dir=forbid_git_dir,
    )
    try:
        rel_repo = target.relative_to(git_cwd).as_posix()
    except ValueError:
        raise BridgerError("path_outside_repo", f"Path is outside the selected git repository: {path_str}", 400) from None
    return "" if rel_repo == "." else rel_repo


def _check_staged_secrets(git_cwd: Path, *, allow_secrets: bool) -> None:
    if allow_secrets:
        return
    cached = run_git(["diff", "--cached", "--name-only"], git_cwd, timeout=10)
    flagged = [x.strip() for x in (cached.stdout or "").splitlines() if x.strip() and is_secret_path(x.strip())]
    if flagged:
        run_git(["reset", "HEAD", "--", *flagged], git_cwd, timeout=10)
        raise BridgerError(
            "secret_staged",
            f"Operation aborted and unstaged sensitive file(s): {', '.join(flagged)}",
            403,
        )


def tool_git_inspect(
    workspaces: Sequence[Workspace],
    *,
    action: str = "status",
    subdir: str = "",
    path: str = "",
    commit_ref: str = "HEAD",
    limit: int = 20,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Read-only git inspection: status, diff, log, show, blame, branches, stashes."""
    ws = select_workspace(workspaces, workspace)
    act = str(action or "status").strip().lower()
    git_cwd, rel_sub = _resolve_git_cwd(ws, subdir, allow_secrets=allow_secrets)

    if act == "status":
        res = run_git(["status", "-s", "-b"], git_cwd, timeout=15)
        if res.returncode != 0:
            raise BridgerError("git_failed", (res.stderr or res.stdout).strip(), 422)
        lines = [ln for ln in (res.stdout or "").splitlines() if ln.strip()]
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "git": git_summary(git_cwd),
            "status": lines,
        }

    if act == "diff":
        args = ["diff"]
        ref_raw = str(commit_ref or "").strip()
        if ref_raw.lower() in ("staged", "cached"):
            args.append("--staged")
        elif ref_raw and ref_raw != "HEAD":
            args.append(validate_git_ref(ref_raw))
        if path:
            rel_repo = _rel_in_repo(ws, git_cwd, path, allow_secrets=allow_secrets)
            if rel_repo:
                args.extend(["--", rel_repo])
        res = run_git(args, git_cwd, timeout=20)
        if res.returncode != 0:
            raise BridgerError("git_failed", (res.stderr or res.stdout).strip(), 422)
        txt = res.stdout or ""
        truncated = len(txt) > _MAX_GIT_TEXT
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "truncated": truncated,
            "diff": txt[:_MAX_GIT_TEXT] + ("\n... (truncated)" if truncated else ""),
        }

    if act == "log":
        n = max(1, min(100, int(limit or 20)))
        args = ["log", f"-n{n}", "--oneline", "--decorate"]
        if path:
            rel_repo = _rel_in_repo(ws, git_cwd, path, allow_secrets=allow_secrets)
            if rel_repo:
                args.extend(["--", rel_repo])
        res = run_git(args, git_cwd, timeout=15)
        if res.returncode != 0:
            raise BridgerError("git_failed", (res.stderr or res.stdout).strip(), 422)
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "commits": [ln for ln in (res.stdout or "").splitlines() if ln.strip()],
        }

    if act == "show":
        ref_s = validate_git_ref(commit_ref or "HEAD")
        args = ["show", "--stat", "--patch", ref_s]
        if path:
            rel_repo = _rel_in_repo(ws, git_cwd, path, allow_secrets=allow_secrets)
            if rel_repo:
                args.extend(["--", rel_repo])
        res = run_git(args, git_cwd, timeout=20)
        if res.returncode != 0:
            raise BridgerError("git_failed", (res.stderr or res.stdout).strip(), 422)
        txt = res.stdout or ""
        truncated = len(txt) > _MAX_GIT_TEXT
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "commit_ref": ref_s,
            "truncated": truncated,
            "content": txt[:_MAX_GIT_TEXT] + ("\n... (truncated)" if truncated else ""),
        }

    if act == "blame":
        if not path:
            raise BridgerError("path_required", "Parameter 'path' is required for git blame.", 400)
        rel_repo = _rel_in_repo(ws, git_cwd, path, allow_secrets=allow_secrets, allow_root=False)
        res = run_git(["blame", "--date=short", "--", rel_repo], git_cwd, timeout=20)
        if res.returncode != 0:
            raise BridgerError("git_failed", (res.stderr or res.stdout).strip(), 422)
        txt = res.stdout or ""
        truncated = len(txt) > _MAX_GIT_TEXT
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "path": rel_repo,
            "truncated": truncated,
            "blame": txt[:_MAX_GIT_TEXT] + ("\n... (truncated)" if truncated else ""),
        }

    if act == "branches":
        res = run_git(["branch", "-a", "--no-color"], git_cwd, timeout=15)
        if res.returncode != 0:
            raise BridgerError("git_failed", (res.stderr or res.stdout).strip(), 422)
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "branches": [ln.rstrip() for ln in (res.stdout or "").splitlines() if ln.strip()],
        }

    if act == "stashes":
        res = run_git(["stash", "list"], git_cwd, timeout=15)
        if res.returncode != 0:
            raise BridgerError("git_failed", (res.stderr or res.stdout).strip(), 422)
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "stashes": [ln for ln in (res.stdout or "").splitlines() if ln.strip()],
        }

    raise BridgerError(
        "unknown_action",
        f"Unknown git_inspect action {action!r}. Use status, diff, log, show, blame, branches, or stashes.",
        400,
    )


def _validate_branch_name(name: str) -> str:
    val = str(name or "").strip()
    if not val or val.startswith("-") or ".." in val or val.endswith(".lock") or not _BRANCH_NAME_RE.fullmatch(val):
        raise BridgerError("invalid_branch_name", f"Invalid git branch name: {name!r}", 400)
    return val


def tool_git_write(
    workspaces: Sequence[Workspace],
    *,
    action: str,
    subdir: str = "",
    files: Optional[List[str]] = None,
    commit_message: str = "",
    branch_name: str = "",
    amend: bool = False,
    workspace: str = "",
    allow_secrets: bool = False,
) -> Dict[str, Any]:
    """Local Git mutations: stage, unstage, commit, branch_create, branch_switch, stash_save, stash_pop (no push)."""
    ws = select_workspace(workspaces, workspace)
    act = str(action or "").strip().lower()
    git_cwd, rel_sub = _resolve_git_cwd(ws, subdir, allow_secrets=allow_secrets)

    if act == "stage":
        if files:
            rel_list = [
                _rel_in_repo(ws, git_cwd, f, allow_secrets=allow_secrets, allow_root=False, forbid_git_dir=True)
                for f in files
            ]
            res = run_git(["add", "--", *rel_list], git_cwd, timeout=15)
        else:
            res = run_git(["add", "--all"], git_cwd, timeout=15)
        if res.returncode != 0:
            raise BridgerError("git_stage_failed", (res.stderr or res.stdout).strip(), 422)
        _check_staged_secrets(git_cwd, allow_secrets=allow_secrets)
        cached = run_git(["diff", "--cached", "--name-only"], git_cwd, timeout=10)
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "staged": [x.strip() for x in (cached.stdout or "").splitlines() if x.strip()],
        }

    if act == "unstage":
        if files:
            rel_list = [
                _rel_in_repo(ws, git_cwd, f, allow_secrets=allow_secrets, allow_root=False, forbid_git_dir=True)
                for f in files
            ]
            res = run_git(["reset", "HEAD", "--", *rel_list], git_cwd, timeout=15)
        else:
            res = run_git(["reset", "HEAD"], git_cwd, timeout=15)
        if res.returncode != 0:
            raise BridgerError("git_unstage_failed", (res.stderr or res.stdout).strip(), 422)
        return {"workspace": ws.name, "subdir": rel_sub or ".", "unstaged": True}

    if act == "commit":
        msg = re.sub(r"[\r\n\x00]+", " ", str(commit_message or "")).strip()
        if len(msg) < 4 or len(msg) > 200:
            raise BridgerError("invalid_commit_message", "commit_message must be a single line of 4-200 characters.", 400)
        if files:
            rel_list = [
                _rel_in_repo(ws, git_cwd, f, allow_secrets=allow_secrets, allow_root=False, forbid_git_dir=True)
                for f in files
            ]
            r_add = run_git(["add", "--", *rel_list], git_cwd, timeout=15)
            if r_add.returncode != 0:
                raise BridgerError("git_stage_failed", (r_add.stderr or r_add.stdout).strip(), 422)
        else:
            cached = run_git(["diff", "--cached", "--name-only"], git_cwd, timeout=10)
            if not (cached.stdout or "").strip() and not amend:
                r_add = run_git(["add", "--all"], git_cwd, timeout=15)
                if r_add.returncode != 0:
                    raise BridgerError("git_stage_failed", (r_add.stderr or r_add.stdout).strip(), 422)

        _check_staged_secrets(git_cwd, allow_secrets=allow_secrets)
        cmd = ["commit"]
        if amend:
            cmd.append("--amend")
        cmd.extend(["-m", msg])
        r_cm = run_git(cmd, git_cwd, timeout=20)
        if r_cm.returncode != 0:
            raise BridgerError("git_commit_failed", (r_cm.stderr or r_cm.stdout).strip(), 422)
        sha = run_git(["rev-parse", "--short", "HEAD"], git_cwd, timeout=10)
        return {
            "workspace": ws.name,
            "subdir": rel_sub or ".",
            "commit": (sha.stdout or "").strip(),
            "message": msg,
            "output": (r_cm.stdout or "").strip(),
        }

    if act == "branch_create":
        br = _validate_branch_name(branch_name)
        res = run_git(["checkout", "-b", br], git_cwd, timeout=15)
        if res.returncode != 0:
            raise BridgerError("git_branch_failed", (res.stderr or res.stdout).strip(), 422)
        return {"workspace": ws.name, "subdir": rel_sub or ".", "branch": br, "created": True}

    if act == "branch_switch":
        br = _validate_branch_name(branch_name)
        res = run_git(["checkout", br], git_cwd, timeout=15)
        if res.returncode != 0:
            raise BridgerError("git_branch_failed", (res.stderr or res.stdout).strip(), 422)
        return {"workspace": ws.name, "subdir": rel_sub or ".", "branch": br, "switched": True}

    if act == "stash_save":
        msg = re.sub(r"[\r\n\x00]+", " ", str(commit_message or "")).strip()[:120]
        cmd = ["stash", "push"]
        if msg:
            cmd.extend(["-m", msg])
        res = run_git(cmd, git_cwd, timeout=20)
        if res.returncode != 0:
            raise BridgerError("git_stash_failed", (res.stderr or res.stdout).strip(), 422)
        return {"workspace": ws.name, "subdir": rel_sub or ".", "output": (res.stdout or "").strip()}

    if act == "stash_pop":
        res = run_git(["stash", "pop"], git_cwd, timeout=20)
        if res.returncode != 0:
            raise BridgerError("git_stash_failed", (res.stderr or res.stdout).strip(), 422)
        return {"workspace": ws.name, "subdir": rel_sub or ".", "output": (res.stdout or "").strip()}

    raise BridgerError(
        "unknown_action",
        f"Unknown git_write action {action!r}. Use stage, unstage, commit, branch_create, branch_switch, stash_save, or stash_pop.",
        400,
    )