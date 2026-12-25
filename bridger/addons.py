"""Modular external Addon manager for Bridger with HITL approval, config persistence, and hot-reload."""
from __future__ import annotations

import importlib.util
import json
import re
import secrets
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .config import BridgerError, Workspace, load_config, save_config

ADDON_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,48}$")
REQUEST_ACTIONS = ("install", "enable", "disable", "configure", "remove")


@dataclass
class InstalledAddon:
    """An installed external Bridger addon backed by a local directory containing addon.json."""

    addon_id: str
    name: str
    version: str
    description: str
    entry: str
    root: Path
    enabled: bool = False
    permissions: Tuple[str, ...] = ()
    default_config: Dict[str, Any] = field(default_factory=dict)
    config: Dict[str, Any] = field(default_factory=dict)

    def effective_config(self) -> Dict[str, Any]:
        merged = dict(self.default_config)
        merged.update(self.config)
        return merged

    def entry_path(self) -> Path:
        return (self.root / self.entry).resolve()

    def to_dict(self, *, actions: Optional[Dict[str, Any]] = None, load_error: str = "") -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "id": self.addon_id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "entry": self.entry,
            "path": str(self.root),
            "enabled": self.enabled,
            "permissions": list(self.permissions),
            "default_config": dict(self.default_config),
            "config": self.effective_config(),
        }
        if actions is not None:
            out["actions"] = actions
        if load_error:
            out["load_error"] = load_error
        return out


def load_addon_manifest(folder: Path) -> Dict[str, Any]:
    """Validate and parse an addon directory containing addon.json and its entry script."""
    root = Path(folder).expanduser().resolve()
    if not root.is_dir():
        raise BridgerError("addon_dir_not_found", f"Addon directory not found: {folder}", 404)

    manifest_path = root / "addon.json"
    if not manifest_path.is_file():
        raise BridgerError("addon_manifest_missing", f"Missing addon.json in {root}", 400)

    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BridgerError("addon_manifest_invalid", f"Invalid addon.json in {root}: {exc}", 400) from exc

    if not isinstance(raw, dict):
        raise BridgerError("addon_manifest_invalid", "addon.json must contain a JSON object.", 400)

    addon_id = str(raw.get("id") or "").strip().lower()
    if not ADDON_ID_RE.match(addon_id):
        raise BridgerError(
            "addon_invalid_id",
            f"Invalid addon id {raw.get('id')!r}. Use 2-49 lowercase letters, digits, '_', or '-' starting with a letter.",
            400,
        )

    entry = str(raw.get("entry") or "addon.py").strip()
    if not entry or entry.startswith(("/", "\\")):
        raise BridgerError("addon_invalid_entry", f"Invalid addon entry path: {entry!r}", 400)

    entry_file = (root / entry).resolve()
    try:
        entry_file.relative_to(root)
    except ValueError as exc:
        raise BridgerError("addon_entry_escape", f"Addon entry {entry!r} escapes addon directory.", 400) from exc
    if not entry_file.is_file():
        raise BridgerError("addon_entry_missing", f"Addon entry file not found: {entry_file}", 404)

    default_cfg = raw.get("default_config")
    if default_cfg is None:
        default_cfg = {}
    elif not isinstance(default_cfg, dict):
        raise BridgerError("addon_manifest_invalid", "addon.json 'default_config' must be an object.", 400)

    perms_raw = raw.get("permissions") or []
    if not isinstance(perms_raw, list):
        raise BridgerError("addon_manifest_invalid", "addon.json 'permissions' must be a list of strings.", 400)
    perms = tuple(str(p).strip() for p in perms_raw if str(p).strip())

    return {
        "id": addon_id,
        "name": str(raw.get("name") or addon_id).strip(),
        "version": str(raw.get("version") or "0.1.0").strip(),
        "description": str(raw.get("description") or "").strip(),
        "entry": entry,
        "root": root,
        "permissions": perms,
        "default_config": dict(default_cfg),
    }


class AddonManager:
    """Thread-safe external addon registry with config persistence, HITL approval queue, and hot-reload."""

    def __init__(self, *, config_path: Optional[Path] = None, allow_chat_requests: bool = True) -> None:
        self._lock = threading.RLock()
        self._config_path = config_path
        self._allow_chat_requests = bool(allow_chat_requests)
        self._addons: Dict[str, InstalledAddon] = {}
        self._modules: Dict[str, Tuple[int, Any]] = {}
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._version: int = 1
        self._load_persisted()

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def _load_persisted(self) -> None:
        if self._config_path is None:
            return
        doc = load_config(self._config_path)
        entries = doc.get("addons")
        if not isinstance(entries, list):
            return
        for item in entries:
            if not isinstance(item, dict):
                continue
            p_str = str(item.get("path") or "").strip()
            if not p_str:
                continue
            try:
                manifest = load_addon_manifest(Path(p_str))
            except BridgerError:
                continue
            cfg = item.get("config") if isinstance(item.get("config"), dict) else {}
            addon = InstalledAddon(
                addon_id=manifest["id"],
                name=manifest["name"],
                version=manifest["version"],
                description=manifest["description"],
                entry=manifest["entry"],
                root=manifest["root"],
                enabled=bool(item.get("enabled", False)),
                permissions=manifest["permissions"],
                default_config=manifest["default_config"],
                config=dict(cfg),
            )
            self._addons[addon.addon_id] = addon

    def _persist_locked(self) -> None:
        if self._config_path is None:
            return
        doc = load_config(self._config_path)
        doc["addons"] = [
            {
                "id": a.addon_id,
                "path": str(a.root),
                "enabled": a.enabled,
                "config": dict(a.config),
            }
            for a in self._addons.values()
        ]
        save_config(self._config_path, doc)

    def _load_module_locked(self, addon: InstalledAddon) -> Any:
        entry_file = addon.entry_path()
        if not entry_file.is_file():
            raise BridgerError("addon_entry_missing", f"Addon entry not found: {entry_file}", 404)
        mtime_ns = entry_file.stat().st_mtime_ns
        cached = self._modules.get(addon.addon_id)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]

        mod_name = f"bridger_addon_{re.sub(r'[^a-zA-Z0-9_]', '_', addon.addon_id)}_{mtime_ns}"
        spec = importlib.util.spec_from_file_location(mod_name, str(entry_file))
        if spec is None or spec.loader is None:
            raise BridgerError("addon_load_failed", f"Cannot load Python module from {entry_file}", 500)
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            sys.modules.pop(mod_name, None)
            raise BridgerError("addon_load_failed", f"Failed loading addon {addon.addon_id!r}: {exc}", 500) from exc

        if not callable(getattr(module, "handle", None)):
            sys.modules.pop(mod_name, None)
            raise BridgerError(
                "addon_invalid_contract",
                f"Addon {addon.addon_id!r} entry {addon.entry!r} must define a callable handle(action, args, config, context).",
                500,
            )
        self._modules[addon.addon_id] = (mtime_ns, module)
        return module

    def _inspect_actions_locked(self, addon: InstalledAddon) -> Tuple[Optional[Dict[str, Any]], str]:
        if not addon.enabled:
            return None, ""
        try:
            mod = self._load_module_locked(addon)
            raw_actions = getattr(mod, "ACTIONS", None)
            if isinstance(raw_actions, dict):
                return dict(raw_actions), ""
            return {}, ""
        except BridgerError as exc:
            return None, exc.message

    def list_addons(self, addon_id: str = "", *, include_actions: bool = True) -> Dict[str, Any]:
        with self._lock:
            target = str(addon_id or "").strip().lower()
            items: List[Dict[str, Any]] = []
            for aid, addon in self._addons.items():
                if target and aid != target:
                    continue
                actions = None
                load_err = ""
                if include_actions:
                    actions, load_err = self._inspect_actions_locked(addon)
                items.append(addon.to_dict(actions=actions, load_error=load_err))
            if target and not items:
                raise BridgerError("addon_not_found", f"Addon {target!r} is not installed.", 404)
            return {
                "version": self._version,
                "count": len(items),
                "addons": items,
                "pending": self.list_pending(),
            }

    def list_pending(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._pending.values()]

    def install_addon(
        self,
        path: str,
        *,
        enable: bool = True,
        config: Optional[Dict[str, Any]] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        manifest = load_addon_manifest(Path(str(path or "").strip()))
        with self._lock:
            existing = self._addons.get(manifest["id"])
            merged_cfg = dict(existing.config) if existing else {}
            if isinstance(config, dict):
                merged_cfg.update(config)
            addon = InstalledAddon(
                addon_id=manifest["id"],
                name=manifest["name"],
                version=manifest["version"],
                description=manifest["description"],
                entry=manifest["entry"],
                root=manifest["root"],
                enabled=bool(enable),
                permissions=manifest["permissions"],
                default_config=manifest["default_config"],
                config=merged_cfg,
            )
            self._addons[addon.addon_id] = addon
            self._modules.pop(addon.addon_id, None)
            self._version += 1
            if persist:
                self._persist_locked()
            actions, load_err = self._inspect_actions_locked(addon)
            return {
                "installed": True,
                "addon": addon.to_dict(actions=actions, load_error=load_err),
                "version": self._version,
            }

    def set_enabled(self, addon_id: str, enabled: bool, *, persist: bool = True) -> Dict[str, Any]:
        aid = str(addon_id or "").strip().lower()
        with self._lock:
            addon = self._addons.get(aid)
            if addon is None:
                raise BridgerError("addon_not_found", f"Addon {aid!r} is not installed.", 404)
            addon.enabled = bool(enabled)
            if not addon.enabled:
                self._modules.pop(aid, None)
            self._version += 1
            if persist:
                self._persist_locked()
            actions, load_err = self._inspect_actions_locked(addon)
            return {
                "updated": True,
                "addon": addon.to_dict(actions=actions, load_error=load_err),
                "version": self._version,
            }

    def configure_addon(self, addon_id: str, config: Dict[str, Any], *, persist: bool = True) -> Dict[str, Any]:
        aid = str(addon_id or "").strip().lower()
        if not isinstance(config, dict):
            raise BridgerError("invalid_config", "Addon config must be a JSON object.", 400)
        with self._lock:
            addon = self._addons.get(aid)
            if addon is None:
                raise BridgerError("addon_not_found", f"Addon {aid!r} is not installed.", 404)
            addon.config = dict(config)
            self._version += 1
            if persist:
                self._persist_locked()
            actions, load_err = self._inspect_actions_locked(addon)
            return {
                "configured": True,
                "addon": addon.to_dict(actions=actions, load_error=load_err),
                "version": self._version,
            }

    def remove_addon(self, addon_id: str, *, persist: bool = True) -> Dict[str, Any]:
        aid = str(addon_id or "").strip().lower()
        with self._lock:
            addon = self._addons.pop(aid, None)
            if addon is None:
                raise BridgerError("addon_not_found", f"Addon {aid!r} is not installed.", 404)
            self._modules.pop(aid, None)
            self._version += 1
            if persist:
                self._persist_locked()
            return {"removed": True, "addon_id": aid, "version": self._version}

    def request_addon(
        self,
        action: str,
        *,
        path: str = "",
        addon_id: str = "",
        config: Optional[Dict[str, Any]] = None,
        reason: str = "",
    ) -> Dict[str, Any]:
        """Queue an addon management request from chat for HITL approval on localhost /ui."""
        if not self._allow_chat_requests:
            raise BridgerError("chat_requests_disabled", "Chat addon requests are disabled.", 403)
        act = str(action or "").strip().lower()
        if act not in REQUEST_ACTIONS:
            raise BridgerError(
                "invalid_addon_action",
                f"Unsupported addon request action {action!r}. Choose one of: {', '.join(REQUEST_ACTIONS)}.",
                400,
            )

        aid = str(addon_id or "").strip().lower()
        resolved_path = ""
        manifest_preview: Optional[Dict[str, Any]] = None

        with self._lock:
            if act == "install":
                if not str(path or "").strip():
                    raise BridgerError("missing_path", "Addon folder 'path' is required for install.", 400)
                manifest = load_addon_manifest(Path(str(path).strip()))
                aid = manifest["id"]
                resolved_path = str(manifest["root"])
                manifest_preview = {
                    "id": manifest["id"],
                    "name": manifest["name"],
                    "version": manifest["version"],
                    "description": manifest["description"],
                    "permissions": list(manifest["permissions"]),
                }
            else:
                if not aid:
                    raise BridgerError("missing_addon_id", f"'addon_id' is required for {act!r}.", 400)
                if aid not in self._addons:
                    raise BridgerError("addon_not_found", f"Addon {aid!r} is not installed.", 404)
                resolved_path = str(self._addons[aid].root)
                if act == "configure" and not isinstance(config, dict):
                    raise BridgerError("invalid_config", "'config' object is required for configure.", 400)

            req_id = f"addreq_{secrets.token_hex(4)}"
            req: Dict[str, Any] = {
                "request_id": req_id,
                "action": act,
                "addon_id": aid,
                "path": resolved_path,
                "config": dict(config) if isinstance(config, dict) else None,
                "reason": str(reason or "").strip(),
                "status": "pending",
                "created_at": round(time.time(), 3),
            }
            if manifest_preview is not None:
                req["manifest"] = manifest_preview
            self._pending[req_id] = req
            return {"status": "pending_approval", "request": dict(req)}

    def approve_request(self, request_id: str) -> Dict[str, Any]:
        rid = str(request_id or "").strip()
        with self._lock:
            req = self._pending.pop(rid, None)
            if req is None:
                raise BridgerError("request_not_found", f"Pending addon request not found: {rid!r}", 404)

        act = req["action"]
        if act == "install":
            res = self.install_addon(req["path"], enable=True, config=req.get("config"), persist=True)
        elif act == "enable":
            res = self.set_enabled(req["addon_id"], True, persist=True)
        elif act == "disable":
            res = self.set_enabled(req["addon_id"], False, persist=True)
        elif act == "configure":
            res = self.configure_addon(req["addon_id"], req.get("config") or {}, persist=True)
        elif act == "remove":
            res = self.remove_addon(req["addon_id"], persist=True)
        else:
            raise BridgerError("invalid_addon_action", f"Unsupported action: {act!r}", 400)
        return {"approved": True, "request_id": rid, "action": act, **res}

    def reject_request(self, request_id: str) -> Dict[str, Any]:
        rid = str(request_id or "").strip()
        with self._lock:
            req = self._pending.pop(rid, None)
            if req is None:
                raise BridgerError("request_not_found", f"Pending addon request not found: {rid!r}", 404)
            return {"rejected": True, "request_id": rid, "addon_id": req.get("addon_id", "")}

    def call_action(
        self,
        addon_id: str,
        action: str,
        args: Optional[Dict[str, Any]] = None,
        *,
        workspaces: Sequence[Workspace] = (),
    ) -> Any:
        aid = str(addon_id or "").strip().lower()
        act = str(action or "").strip()
        if not act:
            raise BridgerError("missing_action", "Addon 'action' name is required.", 400)

        with self._lock:
            addon = self._addons.get(aid)
            if addon is None:
                raise BridgerError("addon_not_found", f"Addon {aid!r} is not installed.", 404)
            if not addon.enabled:
                raise BridgerError(
                    "addon_disabled",
                    f"Addon {aid!r} is disabled. Enable it via localhost /ui or request enable via bridger_addon_request.",
                    403,
                )
            mod = self._load_module_locked(addon)
            cfg = addon.effective_config()
            addon_dir = str(addon.root)

        ctx = {
            "addon_id": aid,
            "addon_dir": addon_dir,
            "workspaces": [{"name": w.name, "path": str(w.root)} for w in workspaces],
        }
        try:
            return mod.handle(act, dict(args or {}), cfg, ctx)
        except BridgerError:
            raise
        except Exception as exc:
            raise BridgerError("addon_exec_error", f"Addon {aid!r} action {act!r} failed: {exc}", 500) from exc
