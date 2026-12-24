"""Security guardrails for Bridger: path sandboxing, secret protection, command filtering, and audit logging."""
from __future__ import annotations

import fnmatch
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

from .config import BridgerError, Workspace

IGNORED_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    "dist",
    "build",
    "target",
    ".next",
    ".nuxt",
    ".cache",
})

SECRET_EXCEPTIONS = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
})

SECRET_EXACT_NAMES = frozenset({
    ".env",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "tokens.json",
    "http_mcp.json",
    ".mcp_cfg.json",
    "credentials.json",
})

SECRET_EXTENSIONS = frozenset({
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".kdbx",
    ".jks",
})

# Cross-OS destructive & secret-exfiltration command guardrails.
FORBIDDEN_COMMAND_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bgit\s+push\b", re.I), "git push is disabled in Bridger (local commits only)."),
    (re.compile(r"\bgit\s+reset\s+--hard\b", re.I), "git reset --hard is blocked to prevent irreversible data loss."),
    (re.compile(r"\bgit\s+clean\s+-[a-z]*f", re.I), "git clean -f is blocked to prevent deleting untracked files."),
    (re.compile(r"\bgh\s+repo\s+delete\b", re.I), "gh repo delete is blocked."),
    (
        re.compile(r"\b(shutdown|reboot|halt|poweroff|restart-computer|stop-computer|diskpart|bcdedit)\b", re.I),
        "Destructive OS power/disk commands are blocked.",
    ),
    (re.compile(r"\bformat(\.com)?\s+[a-z]:", re.I), "Formatting drives is blocked."),
    (re.compile(r"\bmkfs(\.[a-z0-9_+-]+)?\b", re.I), "Filesystem formatting (mkfs) is blocked."),
    (re.compile(r"\bdd\b.*\bof=/dev/", re.I), "Raw device writes via dd are blocked."),
    (re.compile(r"\breg\s+delete\b", re.I), "Windows registry deletion is blocked."),
    (
        re.compile(
            r"(^|[;&|]\s*)(rm\s+-[a-z]*r[a-z]*f[a-z]*\s+(/($|\s|\*)|~($|/|\s)|[a-z]:\\)"
            r"|rm\s+-[a-z]*f[a-z]*r[a-z]*\s+(/($|\s|\*)|~($|/|\s)|[a-z]:\\)"
            r"|del\s+/[sqf]+\s+[a-z]:\\|rd\s+/s\s+/q\s+[a-z]:\\|remove-item\b.*\b[a-z]:\\)",
            re.I,
        ),
        "Bulk root/home/drive deletion is blocked.",
    ),
    (
        re.compile(
            r"(^|[;&|]\s*)(printenv\b|env\s*($|[;&|>])|export\s+-p\b|set\s*($|[;&|>]))"
            r"|getenvironmentvariables|dir\s+env:|ls\s+env:|gci\s+env:",
            re.I,
        ),
        "Bulk environment variable dumps are blocked.",
    ),
    (
        re.compile(
            r"(^|[;&|\s])(get-content|gc|cat|head|tail|less|more|type)\s+[\"']?"
            r"([^\s\"']*[/\\])?(\.env(\.|$|\s|[\"'])|\.ssh[/\\]id_[a-z0-9_]+)",
            re.I,
        ),
        "Reading .env or SSH private key files directly from shell is blocked.",
    ),
)

_REDACTION_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{20,})\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)(\b(?:api[_-]?key|secret|token|password|passwd|authorization)\s*[:=]\s*[\"']?)([A-Za-z0-9_./+=-]{12,})"),
)

_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/~^:@{}-]+$")


def should_ignore_dir(name: str) -> bool:
    """Return True for high-noise directories skipped during traversal and search."""
    return name in IGNORED_DIRS or name.startswith(".venv")


def load_ignore_patterns(root: Path) -> List[str]:
    """Load optional glob patterns from .bridgerignore in the workspace root."""
    ignore_file = root / ".bridgerignore"
    patterns: List[str] = []
    try:
        if ignore_file.is_file():
            for line in ignore_file.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    patterns.append(stripped.rstrip("/"))
    except OSError:
        pass
    return patterns


def matches_ignore_patterns(rel_posix: str, name: str, patterns: Sequence[str]) -> bool:
    for pat in patterns:
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_posix, pat):
            return True
    return False


def is_secret_path(rel_posix: str) -> bool:
    """Return True if the relative POSIX path looks like a secret or credential file."""
    path_obj = Path(rel_posix)
    name = path_obj.name.lower()
    if name in SECRET_EXCEPTIONS:
        return False
    if name in SECRET_EXACT_NAMES or name.startswith(".env."):
        return True
    if path_obj.suffix.lower() in SECRET_EXTENSIONS:
        return True
    parts_lower = [p.lower() for p in path_obj.parts]
    if ".ssh" in parts_lower and name.startswith("id_") and not name.endswith(".pub"):
        return True
    return False


def _has_escaping_symlink(root: Path, candidate: Path) -> bool:
    """Reject any symlink along the path that points outside the workspace root."""
    cur = candidate
    while True:
        if cur.is_symlink():
            try:
                cur.resolve().relative_to(root)
            except ValueError:
                return True
        if cur == root or cur == cur.parent:
            break
        cur = cur.parent
    return False


def resolve_in_workspace(
    ws: Workspace,
    rel_path: str = "",
    *,
    allow_root: bool = False,
    allow_secrets: bool = False,
    forbid_git_dir: bool = False,
) -> Tuple[Path, str]:
    """Resolve a path strictly inside ``ws.root`` and enforce security guardrails."""
    raw = str(rel_path or "").replace("\\", "/").strip()
    if "\x00" in raw:
        raise BridgerError("invalid_path", "Path contains a null byte.", 400)
    if raw in ("", "."):
        if not allow_root:
            raise BridgerError("path_required", "Parameter 'path' is required.", 400)
        return ws.root, ""

    p_in = Path(raw)
    candidate = p_in if p_in.is_absolute() else (ws.root / p_in)

    if _has_escaping_symlink(ws.root, candidate):
        raise BridgerError("access_denied", "Symlink pointing outside the workspace is blocked.", 403)

    try:
        resolved = candidate.resolve()
        rel_p = resolved.relative_to(ws.root)
    except (OSError, ValueError):
        raise BridgerError("access_denied", f"Path escapes workspace ({ws.name}): {rel_path}", 403) from None

    rel_posix = "" if rel_p == Path(".") else rel_p.as_posix()
    if not rel_posix and not allow_root:
        raise BridgerError("path_required", "Target cannot be the workspace root directory.", 400)

    if forbid_git_dir and (rel_posix == ".git" or rel_posix.startswith(".git/") or "/.git/" in f"/{rel_posix}"):
        raise BridgerError("git_internal_locked", "Direct modification of internal .git files is blocked.", 403)

    if rel_posix and not allow_secrets and is_secret_path(rel_posix):
        raise BridgerError(
            "secret_file_blocked",
            f"Access to sensitive file ({rel_posix}) is blocked by default.",
            403,
        )
    return resolved, rel_posix


def validate_command(command: str) -> None:
    """Reject destructive OS commands and obvious secret exfiltration shell patterns."""
    text = str(command or "").strip()
    if not text:
        raise BridgerError("empty_command", "Parameter 'command' is required.", 400)
    for rx, reason in FORBIDDEN_COMMAND_PATTERNS:
        if rx.search(text):
            raise BridgerError("command_blocked", reason, 403)


def validate_git_ref(ref: str) -> str:
    val = str(ref or "").strip()
    if not val or val.startswith("-") or not _GIT_REF_RE.fullmatch(val):
        raise BridgerError("invalid_git_ref", f"Invalid git reference: {ref!r}", 400)
    return val


def scrub_secrets(text: str) -> str:
    """Redact common API keys, JWTs, private key blocks, and inline secret assignments."""
    if not text:
        return text
    out = text
    for idx, rx in enumerate(_REDACTION_PATTERNS):
        if idx == 3:
            out = rx.sub(r"\1[redacted]", out)
        else:
            out = rx.sub("[redacted]", out)
    return out


class AuditLogger:
    """Lightweight append-only JSONL audit log (never records tokens, file bodies, or secrets)."""

    def __init__(self, path: Optional[Path]) -> None:
        self.path = path
        self._lock = threading.Lock()

    def record(
        self,
        *,
        tool: str,
        workspace: str,
        profile: str,
        ok: bool,
        duration_ms: float,
        error_code: str = "",
    ) -> None:
        if self.path is None:
            return
        entry = {
            "ts": round(time.time(), 3),
            "tool": tool,
            "workspace": workspace,
            "profile": profile,
            "ok": bool(ok),
            "duration_ms": round(duration_ms, 2),
        }
        if error_code:
            entry["error_code"] = error_code
        line = json.dumps(entry, ensure_ascii=True) + "\n"
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write(line)
        except OSError:
            pass