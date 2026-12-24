"""Configuration, workspace registry, and secure user-level persistence for Bridger."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

PROFILES = ("readonly", "dev", "full")
TUNNEL_MODES = ("local", "tailscale", "cloudflared", "auto")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3300
DEFAULT_TS_PATH = "/bridger"
DEFAULT_TOOL_PREFIX = "bridger"
DEFAULT_SERVER_NAME = "Bridger"

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
TS_PATH_RE = re.compile(r"^/[A-Za-z0-9_/-]+$")
PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]{1,24}$")


class BridgerError(Exception):
    """Structured error returned to MCP callers with a machine-readable code."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Workspace:
    """A single authorized local project directory."""

    name: str
    root: Path


@dataclass(frozen=True)
class BridgerConfig:
    """Runtime settings shared across Bridger tools and transport layers."""

    workspaces: tuple[Workspace, ...]
    profile: str = "dev"
    tool_prefix: str = DEFAULT_TOOL_PREFIX
    server_name: str = DEFAULT_SERVER_NAME
    allow_secrets: bool = False
    allow_remote_probe: bool = False
    audit_path: Optional[Path] = None


def default_bridger_home() -> Path:
    """Return user-scoped configuration directory (never inside a repository)."""
    env_home = os.environ.get("BRIDGER_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Bridger"
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "bridger"


def default_config_path() -> Path:
    return default_bridger_home() / "config.json"


def default_audit_path() -> Path:
    return default_bridger_home() / "audit.jsonl"


def load_config(path: Path) -> Dict[str, Any]:
    """Read persisted Bridger configuration JSON safely."""
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def save_config(path: Path, data: Dict[str, Any]) -> None:
    """Atomically write user-only (0600) JSON config with Windows retry handling."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.name.lower() == "bridger":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=True)
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def normalize_profile(raw: str) -> str:
    val = str(raw or "dev").strip().lower()
    if val not in PROFILES:
        raise BridgerError(
            "invalid_profile",
            f"Unsupported profile {raw!r}. Choose one of: {', '.join(PROFILES)}.",
            400,
        )
    return val


def normalize_tunnel_path(raw: str) -> str:
    cleaned = "/" + str(raw or DEFAULT_TS_PATH).strip().strip("/")
    if ".." in cleaned.split("/"):
        raise BridgerError("invalid_tunnel_path", f"Invalid tunnel path: {raw!r}", 400)
    if cleaned != "/" and not TS_PATH_RE.match(cleaned):
        raise BridgerError(
            "invalid_tunnel_path",
            f"Invalid tunnel path: {raw!r} (use letters, digits, _, -, /).",
            400,
        )
    return cleaned


def normalize_tool_prefix(raw: str) -> str:
    val = str(raw or DEFAULT_TOOL_PREFIX).strip().lower().rstrip("_")
    if not PREFIX_RE.match(val):
        raise BridgerError(
            "invalid_tool_prefix",
            f"Invalid tool prefix {raw!r}. Use 2-25 lowercase letters, digits, or underscores starting with a letter.",
            400,
        )
    return val


def is_loopback_host(host: str) -> bool:
    h = str(host or "").strip().lower().strip("[]")
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def format_url_host(host: str) -> str:
    h = str(host or DEFAULT_HOST).strip()
    if ":" in h and not (h.startswith("[") and h.endswith("]")):
        return f"[{h}]"
    return h


def tunnel_backend_host(host: str) -> str:
    h = str(host or "").strip()
    if h in ("", "0.0.0.0", "::", "[::]"):
        return "127.0.0.1"
    return h


def prepare_workspaces(roots: Optional[Sequence[Path]] = None) -> List[Workspace]:
    """Resolve and deduplicate authorized workspace directories."""
    candidates = list(roots) if roots else [Path.cwd()]
    result: List[Workspace] = []
    seen_paths: set[Path] = set()
    seen_names: set[str] = set()

    for idx, raw_path in enumerate(candidates):
        resolved = Path(raw_path).expanduser().resolve()
        if not resolved.is_dir():
            raise BridgerError("workspace_not_found", f"Workspace directory not found: {raw_path}", 404)
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        base = re.sub(r"[^a-zA-Z0-9._-]+", "_", resolved.name or f"ws_{idx + 1}").strip("_") or f"ws_{idx + 1}"
        name = base
        counter = 2
        while name in seen_names:
            name = f"{base}_{counter}"
            counter += 1
        seen_names.add(name)
        result.append(Workspace(name=name, root=resolved))
    return result


def select_workspace(workspaces: Sequence[Workspace], name: str = "") -> Workspace:
    """Select an authorized workspace by name or exact path (defaults to the first)."""
    if not workspaces:
        raise BridgerError("no_workspaces", "No authorized workspaces are configured.", 400)
    key = str(name or "").strip()
    if not key:
        return workspaces[0]
    for ws in workspaces:
        if ws.name == key or str(ws.root) == key:
            return ws
    available = ", ".join(w.name for w in workspaces)
    raise BridgerError("unknown_workspace", f"Workspace {key!r} is not registered. Available: {available}", 404)