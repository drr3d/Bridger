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

class WorkspaceManager:
    """Thread-safe workspace registry with config persistence, hot-reload, and HITL approval queue."""

    def __init__(
        self,
        initial_workspaces: Sequence[Workspace],
        *,
        config_path: Optional[Path] = None,
        allow_chat_requests: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._config_path = config_path
        self._allow_chat_requests = bool(allow_chat_requests)
        self._workspaces: List[Workspace] = list(initial_workspaces)
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._version: int = 1

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def snapshot(self) -> Tuple[Workspace, ...]:
        with self._lock:
            return tuple(self._workspaces)

    def _persist_workspaces_locked(self) -> None:
        if self._config_path is None:
            return
        doc = load_config(self._config_path)
        doc["workspaces"] = [{"name": w.name, "path": str(w.root)} for w in self._workspaces]
        save_config(self._config_path, doc)

    def _dedup_name_locked(self, folder_path: Path, preferred_name: str = "") -> str:
        raw_base = str(preferred_name or folder_path.name or "ws").strip()
        base = re.sub(r"[^a-zA-Z0-9._-]+", "_", raw_base).strip("_") or "ws"
        existing = {w.name for w in self._workspaces}
        if base not in existing:
            return base
        idx = 2
        while f"{base}_{idx}" in existing:
            idx += 1
        return f"{base}_{idx}"

    def add_workspace(self, raw_path: str, *, name: str = "", persist: bool = True) -> Dict[str, Any]:
        resolved = Path(str(raw_path or "")).expanduser().resolve()
        if not resolved.is_dir():
            raise BridgerError("workspace_not_found", f"Directory not found: {raw_path}", 404)
        with self._lock:
            for w in self._workspaces:
                if w.root == resolved:
                    return {
                        "added": False,
                        "already_registered": True,
                        "workspace": {"name": w.name, "path": str(w.root)},
                        "version": self._version,
                    }
            ws_name = self._dedup_name_locked(resolved, name)
            ws = Workspace(name=ws_name, root=resolved)
            self._workspaces.append(ws)
            self._version += 1
            if persist:
                self._persist_workspaces_locked()
            return {
                "added": True,
                "workspace": {"name": ws.name, "path": str(ws.root)},
                "count": len(self._workspaces),
                "version": self._version,
            }

    def remove_workspace(self, name_or_path: str, *, persist: bool = True) -> Dict[str, Any]:
        key = str(name_or_path or "").strip()
        if not key:
            raise BridgerError("workspace_required", "Provide workspace name or path to remove.", 400)
        with self._lock:
            if len(self._workspaces) <= 1:
                raise BridgerError("last_workspace", "Cannot remove the last remaining workspace.", 409)
            target_idx = -1
            for i, w in enumerate(self._workspaces):
                if w.name == key or str(w.root) == key:
                    target_idx = i
                    break
            if target_idx < 0:
                raise BridgerError("unknown_workspace", f"Workspace {key!r} is not registered.", 404)
            removed = self._workspaces.pop(target_idx)
            self._version += 1
            if persist:
                self._persist_workspaces_locked()
            return {
                "removed": True,
                "workspace": {"name": removed.name, "path": str(removed.root)},
                "count": len(self._workspaces),
                "version": self._version,
            }

    def request_workspace(self, raw_path: str, *, name: str = "", reason: str = "") -> Dict[str, Any]:
        if not self._allow_chat_requests:
            raise BridgerError("chat_workspace_requests_disabled", "Chat workspace requests are disabled.", 403)
        resolved = Path(str(raw_path or "")).expanduser().resolve()
        if not resolved.is_dir():
            raise BridgerError("workspace_not_found", f"Directory not found: {raw_path}", 404)
        with self._lock:
            for w in self._workspaces:
                if w.root == resolved:
                    return {
                        "status": "already_registered",
                        "workspace": {"name": w.name, "path": str(w.root)},
                    }
            for req in self._pending.values():
                if req["status"] == "pending" and req["path"] == str(resolved):
                    return {"status": "pending_approval", "request": dict(req)}
            import secrets as _secrets
            req_id = "wsreq_" + _secrets.token_hex(4)
            entry = {
                "request_id": req_id,
                "path": str(resolved),
                "name": self._dedup_name_locked(resolved, name),
                "reason": str(reason or "").strip()[:240],
                "status": "pending",
                "created_at": round(time.time(), 3),
            }
            self._pending[req_id] = entry
            return {"status": "pending_approval", "request": dict(entry)}

    def list_pending(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._pending.values() if r["status"] == "pending"]

    def approve_request(self, request_id: str) -> Dict[str, Any]:
        key = str(request_id or "").strip()
        with self._lock:
            req = self._pending.get(key)
            if req is None:
                raise BridgerError("request_not_found", f"Unknown request_id: {request_id!r}", 404)
            if req["status"] != "pending":
                return {"approved": False, "status": req["status"], "request": dict(req)}
            res = self.add_workspace(req["path"], name=req["name"], persist=True)
            req["status"] = "approved"
            req["resolved_at"] = round(time.time(), 3)
            return {"approved": True, "request": dict(req), "workspace_result": res}

    def reject_request(self, request_id: str) -> Dict[str, Any]:
        key = str(request_id or "").strip()
        with self._lock:
            req = self._pending.get(key)
            if req is None:
                raise BridgerError("request_not_found", f"Unknown request_id: {request_id!r}", 404)
            req["status"] = "rejected"
            req["resolved_at"] = round(time.time(), 3)
            return {"rejected": True, "request": dict(req)}
