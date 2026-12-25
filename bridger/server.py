"""MCP server builder, profile-gated tool registration, and ASGI token authentication gate."""
from __future__ import annotations

import hmac
import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from . import __version__
from .addons import AddonManager
from .config import BridgerConfig, BridgerError, TOKEN_RE, Workspace, WorkspaceManager
from .niowl_bridge import NiOwlBridge, register_niowl_tools
from .security import AuditLogger
from .ui import handle_local_ui
from .tools_edit import tool_apply_patch, tool_edit_file
from .tools_env import tool_env_info
from .tools_exec import ProcessManager, tool_run
from .tools_fs import tool_file_ops, tool_read_files, tool_tree, tool_write_file
from .tools_git import tool_git_inspect, tool_git_write
from .tools_net import tool_http_probe
from .tools_search import tool_references, tool_search, tool_symbols

_ANNOT_RO = ToolAnnotations(
    title="Bridger Read & Inspect",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_ANNOT_MUTATE = ToolAnnotations(
    title="Bridger Edit, Git & Exec",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
_ANNOT_PROBE = ToolAnnotations(
    title="Bridger Local HTTP Probe",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
)


def _fmt_ok(data: Any) -> str:
    return json.dumps({"ok": True, "data": data}, ensure_ascii=False, indent=2)


def _fmt_err(exc: Exception) -> Tuple[str, str]:
    if isinstance(exc, BridgerError):
        payload = {"ok": False, "code": exc.code, "error": exc.message, "status": exc.status}
        return json.dumps(payload, ensure_ascii=False), exc.code
    code = type(exc).__name__
    payload = {"ok": False, "code": code, "error": str(exc)}
    return json.dumps(payload, ensure_ascii=False), code


def build_mcp_server(
    config: BridgerConfig,
    *,
    niowl_bridge: Optional[NiOwlBridge] = None,
    proc_manager: Optional[ProcessManager] = None,
    workspace_manager: Optional[WorkspaceManager] = None,
    addon_manager: Optional[AddonManager] = None,
) -> Tuple[MCPServer, List[str], ProcessManager]:
    """Construct an MCPServer with tools gated by ``config.profile`` (readonly | dev | full)."""
    pfx = config.tool_prefix
    profile = config.profile
    wm = workspace_manager or WorkspaceManager(config.workspaces)
    am = addon_manager or AddonManager()
    audit = AuditLogger(config.audit_path)
    pm = proc_manager or ProcessManager()
    registered: List[str] = []

    def _ws() -> Tuple[Workspace, ...]:
        return wm.snapshot()

    def _call(tool_name: str, ws_hint: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> str:
        t0 = time.perf_counter()
        cur_ws = _ws(); ws_label = str(ws_hint or (cur_ws[0].name if cur_ws else ""))
        try:
            data = fn(*args, **kwargs)
            audit.record(
                tool=tool_name,
                workspace=ws_label,
                profile=profile,
                ok=True,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )
            return _fmt_ok(data)
        except Exception as exc:
            out, err_code = _fmt_err(exc)
            audit.record(
                tool=tool_name,
                workspace=ws_label,
                profile=profile,
                ok=False,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                error_code=err_code,
            )
            return out

    ws_list = ", ".join(f"{w.name} ({w.root})" for w in _ws())
    instructions_parts = [
        f"Bridger v{__version__} coding MCP server (profile: `{profile}`, prefix: `{pfx}_*`) for workspaces: {ws_list}.",
        f"- Start by calling `{pfx}_env_info` or `{pfx}_tree` to inspect repositories, sub-repos, and available tools.",
        f"- Use `{pfx}_read_files` to batch-read up to 15 files with SHA-256 hashes in one round-trip.",
        f"- Use `{pfx}_symbols` and `{pfx}_references` for fast code navigation before reading large files.",
        f"- Prefer `{pfx}_edit_file` (with `expected_sha256` / `dry_run`) or `{pfx}_apply_patch` for atomic multi-file changes.",
        f"- Git mutations (`{pfx}_git_write`) are local-only; `git push`, `reset --hard`, and secret staging are always blocked.",
        f"- External addons are managed via `{pfx}_addon_list`, `{pfx}_addon_request` (HITL approval on `/ui`), and `{pfx}_addon_call` (hot-reload).",
    ]
    if profile == "full":
        instructions_parts.append(
            f"- Background servers & interactive shells are enabled via `{pfx}_proc_start`, `{pfx}_proc_logs`, and `{pfx}_proc_ctl`."
        )
    if niowl_bridge is not None:
        instructions_parts.append(niowl_bridge.build_instructions())

    mcp = MCPServer(name=config.server_name, instructions="\n\n".join(instructions_parts))

    # --- Readonly tools (8) ---
    n_env = f"{pfx}_env_info"
    registered.append(n_env)

    @mcp.tool(name=n_env, annotations=_ANNOT_RO)
    def env_info(workspace: str = "", check_ports: Optional[List[int]] = None) -> str:
        """Inspect authorized _ws(), git/sub-repos, OS, Python version, installed CLI tools/shells, and optional localhost ports."""
        return _call(n_env, workspace, tool_env_info, _ws(), workspace=workspace, check_ports=check_ports, profile=profile)

    n_tree = f"{pfx}_tree"
    registered.append(n_tree)

    @mcp.tool(name=n_tree, annotations=_ANNOT_RO)
    def tree(
        path: str = "",
        depth: int = 4,
        glob: str = "",
        max_results: int = 300,
        include_hidden: bool = False,
        workspace: str = "",
    ) -> str:
        """List directory tree inside a workspace (prunes .git, .venv, node_modules, and .bridgerignore)."""
        return _call(
            n_tree,
            workspace,
            tool_tree,
            _ws(),
            path=path,
            depth=depth,
            glob=glob,
            max_results=max_results,
            include_hidden=include_hidden,
            workspace=workspace,
            allow_secrets=config.allow_secrets,
        )

    n_read = f"{pfx}_read_files"
    registered.append(n_read)

    @mcp.tool(name=n_read, annotations=_ANNOT_RO)
    def read_files(
        files: List[Dict[str, Any]],
        include_hash: bool = True,
        workspace: str = "",
    ) -> str:
        """Batch-read 1 to 15 files (`[{path, start_line?, end_line?}]`) with line numbers, SHA-256 hashes, and binary/image metadata."""
        return _call(
            n_read,
            workspace,
            tool_read_files,
            _ws(),
            files=files,
            include_hash=include_hash,
            workspace=workspace,
            allow_secrets=config.allow_secrets,
        )

    n_search = f"{pfx}_search"
    registered.append(n_search)

    @mcp.tool(name=n_search, annotations=_ANNOT_RO)
    def search(
        pattern: str,
        path: str = "",
        glob: str = "",
        is_regex: bool = False,
        case_insensitive: bool = False,
        context_lines: int = 0,
        max_results: int = 150,
        workspace: str = "",
    ) -> str:
        """Search text or regex across workspace files (uses ripgrep when installed, otherwise Python fallback)."""
        return _call(
            n_search,
            workspace,
            tool_search,
            _ws(),
            pattern=pattern,
            path=path,
            glob=glob,
            is_regex=is_regex,
            case_insensitive=case_insensitive,
            context_lines=context_lines,
            max_results=max_results,
            workspace=workspace,
            allow_secrets=config.allow_secrets,
        )

    n_sym = f"{pfx}_symbols"
    registered.append(n_sym)

    @mcp.tool(name=n_sym, annotations=_ANNOT_RO)
    def symbols(path: str, kind: str = "", workspace: str = "") -> str:
        """Extract symbol outline (classes, functions, methods, structs, interfaces, imports) via Python AST or multi-language regex."""
        return _call(
            n_sym,
            workspace,
            tool_symbols,
            _ws(),
            path=path,
            kind=kind,
            workspace=workspace,
            allow_secrets=config.allow_secrets,
        )

    n_ref = f"{pfx}_references"
    registered.append(n_ref)

    @mcp.tool(name=n_ref, annotations=_ANNOT_RO)
    def references(
        symbol: str,
        path: str = "",
        glob: str = "",
        max_results: int = 100,
        workspace: str = "",
    ) -> str:
        """Find whole-word references to a symbol identifier across the workspace."""
        return _call(
            n_ref,
            workspace,
            tool_references,
            _ws(),
            symbol=symbol,
            path=path,
            glob=glob,
            max_results=max_results,
            workspace=workspace,
            allow_secrets=config.allow_secrets,
        )

    n_git_ro = f"{pfx}_git_inspect"
    registered.append(n_git_ro)

    @mcp.tool(name=n_git_ro, annotations=_ANNOT_RO)
    def git_inspect(
        action: str = "status",
        subdir: str = "",
        path: str = "",
        commit_ref: str = "HEAD",
        limit: int = 20,
        workspace: str = "",
    ) -> str:
        """Read-only git inspection (`status`, `diff`, `log`, `show`, `blame`, `branches`, `stashes`). Supports `subdir` for nested repos."""
        return _call(
            n_git_ro,
            workspace,
            tool_git_inspect,
            _ws(),
            action=action,
            subdir=subdir,
            path=path,
            commit_ref=commit_ref,
            limit=limit,
            workspace=workspace,
            allow_secrets=config.allow_secrets,
        )

    n_probe = f"{pfx}_http_probe"
    registered.append(n_probe)

    @mcp.tool(name=n_probe, annotations=_ANNOT_PROBE)
    def http_probe(
        url: str,
        method: str = "GET",
        headers: Optional[Dict[str, str]] = None,
        body: Optional[str] = None,
        timeout: float = 10.0,
    ) -> str:
        """Send an HTTP request to test local dev servers (restricted to loopback hosts unless --allow-remote-probe is set)."""
        return _call(
            n_probe,
            "",
            tool_http_probe,
            url=url,
            method=method,
            headers=headers,
            body=body,
            timeout=timeout,
            allow_remote_probe=config.allow_remote_probe,
        )

    n_alist = f"{pfx}_addon_list"
    registered.append(n_alist)

    @mcp.tool(name=n_alist, annotations=_ANNOT_RO)
    def addon_list(addon: str = "") -> str:
        """List installed Bridger external addons, their enabled status, configuration, pending HITL requests, and available actions."""
        return _call(n_alist, "", am.list_addons, addon_id=addon, include_actions=True)

    # --- Dev tools (+9) ---
    if profile in ("dev", "full"):
        n_write = f"{pfx}_write_file"
        registered.append(n_write)

        @mcp.tool(name=n_write, annotations=_ANNOT_MUTATE)
        def write_file(
            path: str,
            content: str,
            overwrite: bool = False,
            append: bool = False,
            expected_sha256: str = "",
            workspace: str = "",
        ) -> str:
            """Atomically write or append UTF-8 text to a file (optional `expected_sha256` optimistic lock)."""
            return _call(
                n_write,
                workspace,
                tool_write_file,
                _ws(),
                path=path,
                content=content,
                overwrite=overwrite,
                append=append,
                expected_sha256=expected_sha256,
                workspace=workspace,
                allow_secrets=config.allow_secrets,
            )

        n_fops = f"{pfx}_file_ops"
        registered.append(n_fops)

        @mcp.tool(name=n_fops, annotations=_ANNOT_MUTATE)
        def file_ops(
            action: str,
            path: str,
            destination: str = "",
            overwrite: bool = False,
            workspace: str = "",
        ) -> str:
            """Single-target file operations (`stat`, `mkdir`, `move`, `copy`, `delete`; blocks recursive directory deletion)."""
            return _call(
                n_fops,
                workspace,
                tool_file_ops,
                _ws(),
                action=action,
                path=path,
                destination=destination,
                overwrite=overwrite,
                workspace=workspace,
                allow_secrets=config.allow_secrets,
            )

        n_edit = f"{pfx}_edit_file"
        registered.append(n_edit)

        @mcp.tool(name=n_edit, annotations=_ANNOT_MUTATE)
        def edit_file(
            path: str,
            edits: Optional[List[Dict[str, str]]] = None,
            target: str = "",
            replacement: str = "",
            replace_all: bool = False,
            expected_sha256: str = "",
            dry_run: bool = False,
            workspace: str = "",
        ) -> str:
            """Apply validated exact replacements (`edits=[{target, replacement}]` or `target`/`replacement`) with SHA-256 lock and `dry_run` diff."""
            return _call(
                n_edit,
                workspace,
                tool_edit_file,
                _ws(),
                path=path,
                edits=edits,
                target=target,
                replacement=replacement,
                replace_all=replace_all,
                expected_sha256=expected_sha256,
                dry_run=dry_run,
                workspace=workspace,
                allow_secrets=config.allow_secrets,
            )

        n_patch = f"{pfx}_apply_patch"
        registered.append(n_patch)

        @mcp.tool(name=n_patch, annotations=_ANNOT_MUTATE)
        def apply_patch(patch: str, dry_run: bool = False, workspace: str = "") -> str:
            """Apply a multi-file unified diff (`--- a/...`, `+++ b/...`, ` ... `) atomically all-or-nothing."""
            return _call(
                n_patch,
                workspace,
                tool_apply_patch,
                _ws(),
                patch=patch,
                dry_run=dry_run,
                workspace=workspace,
                allow_secrets=config.allow_secrets,
            )

        n_git_wr = f"{pfx}_git_write"
        registered.append(n_git_wr)

        @mcp.tool(name=n_git_wr, annotations=_ANNOT_MUTATE)
        def git_write(
            action: str,
            subdir: str = "",
            files: Optional[List[str]] = None,
            commit_message: str = "",
            branch_name: str = "",
            amend: bool = False,
            workspace: str = "",
        ) -> str:
            """Local git mutations (`stage`, `unstage`, `commit`, `branch_create`, `branch_switch`, `stash_save`, `stash_pop`). Never pushes."""
            return _call(
                n_git_wr,
                workspace,
                tool_git_write,
                _ws(),
                action=action,
                subdir=subdir,
                files=files,
                commit_message=commit_message,
                branch_name=branch_name,
                amend=amend,
                workspace=workspace,
                allow_secrets=config.allow_secrets,
            )

        n_run = f"{pfx}_run"
        registered.append(n_run)

        @mcp.tool(name=n_run, annotations=_ANNOT_MUTATE)
        def run_cmd(
            command: str,
            subdir: str = "",
            timeout: int = 60,
            shell: str = "auto",
            tail_output: bool = False,
            env: Optional[Dict[str, str]] = None,
            workspace: str = "",
        ) -> str:
            """Execute a cross-OS shell command (`auto`, `powershell`, `pwsh`, `cmd`, `bash`, `zsh`, `sh`) with timeout and secret scrubbing."""
            return _call(
                n_run,
                workspace,
                tool_run,
                _ws(),
                command=command,
                subdir=subdir,
                timeout=timeout,
                shell=shell,
                tail_output=tail_output,
                env=env,
                workspace=workspace,
            )

        n_wsreq = f"{pfx}_workspace_request"
        registered.append(n_wsreq)

        @mcp.tool(name=n_wsreq, annotations=_ANNOT_MUTATE)
        def workspace_request(path: str, name: str = "", reason: str = "") -> str:
            """Queue a local folder addition request for Human-in-the-Loop (HITL) approval on the localhost /ui page."""
            return _call(n_wsreq, "", wm.request_workspace, path, name=name, reason=reason)

        n_areq = f"{pfx}_addon_request"
        registered.append(n_areq)

        @mcp.tool(name=n_areq, annotations=_ANNOT_MUTATE)
        def addon_request(
            action: str,
            path: str = "",
            addon_id: str = "",
            config: Optional[Dict[str, Any]] = None,
            reason: str = "",
        ) -> str:
            """Queue an external addon management request (`install`, `enable`, `disable`, `configure`, `remove`) for HITL approval on localhost /ui."""
            return _call(n_areq, "", am.request_addon, action, path=path, addon_id=addon_id, config=config, reason=reason)

        n_acall = f"{pfx}_addon_call"
        registered.append(n_acall)

        @mcp.tool(name=n_acall, annotations=_ANNOT_MUTATE)
        def addon_call(addon: str, action: str, args: Optional[Dict[str, Any]] = None) -> str:
            """Invoke an action on an enabled external Bridger addon (hot-reloads immediately after approval on /ui)."""
            return _call(n_acall, f"addon:{addon}", am.call_action, addon, action, args=args, workspaces=_ws())

    # --- Full tools (+3): background processes & interactive terminals ---
    if profile == "full":
        n_pstart = f"{pfx}_proc_start"
        registered.append(n_pstart)

        @mcp.tool(name=n_pstart, annotations=_ANNOT_MUTATE)
        def proc_start(
            command: str,
            name: str = "",
            subdir: str = "",
            shell: str = "auto",
            use_pty: bool = False,
            env: Optional[Dict[str, str]] = None,
            workspace: str = "",
        ) -> str:
            """Start a managed background process (dev server, watcher, or persistent shell session). Auto-cleaned on shutdown."""
            return _call(
                n_pstart,
                workspace,
                pm.start,
                _ws(),
                command=command,
                name=name,
                subdir=subdir,
                shell=shell,
                use_pty=use_pty,
                env=env,
                workspace=workspace,
            )

        n_plogs = f"{pfx}_proc_logs"
        registered.append(n_plogs)

        @mcp.tool(name=n_plogs, annotations=_ANNOT_RO)
        def proc_logs(proc_id: str, tail_lines: int = 80, since_line: int = 0) -> str:
            """Read buffered stdout/stderr lines from a managed background process without blocking."""
            return _call(n_plogs, "", pm.logs, proc_id=proc_id, tail_lines=tail_lines, since_line=since_line)

        n_pctl = f"{pfx}_proc_ctl"
        registered.append(n_pctl)

        @mcp.tool(name=n_pctl, annotations=_ANNOT_MUTATE)
        def proc_ctl(action: str = "list", proc_id: str = "", text: str = "", sig: str = "SIGINT") -> str:
            """Control background processes (`list`, `status`, `input` to stdin, `signal` SIGINT/SIGTERM, or `stop` full process tree)."""
            return _call(n_pctl, "", pm.ctl, action=action, proc_id=proc_id, text=text, sig=sig)

    # --- Optional NiOwl memory tools (+7) ---
    if niowl_bridge is not None:
        registered.extend(register_niowl_tools(mcp, niowl_bridge))

    setattr(pm, "_bridger_wm", wm)
    setattr(pm, "_bridger_am", am)
    return mcp, registered, pm


class TokenGateASGI:
    """Protect Streamable HTTP MCP endpoints with `/mcp/<token>` or `Authorization: Bearer <token>`."""

    def __init__(
        self,
        app: Any,
        token: str,
        *,
        service_name: str = "bridger-mcp",
        profile: str = "dev",
        workspace_manager: Optional[WorkspaceManager] = None,
        addon_manager: Optional[AddonManager] = None,
    ) -> None:
        if not TOKEN_RE.match(token or ""):
            raise BridgerError("weak_token", "Access token must be 16-128 URL-safe characters.", 400)
        self.app = app
        self.token = token
        self.service_name = service_name
        self.profile = profile
        self.workspace_manager = workspace_manager
        self.addon_manager = addon_manager

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "/")
        if await handle_local_ui(scope, receive, send, self.workspace_manager, self.addon_manager):
            return
        sec_headers = [
            (b"content-type", b"application/json"),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"no-referrer"),
        ]

        if path == "/healthz":
            body = json.dumps({
                "status": "ok",
                "service": self.service_name,
                "version": __version__,
                "profile": self.profile,
            }).encode("utf-8")
            await send({"type": "http.response.start", "status": 200, "headers": sec_headers})
            await send({"type": "http.response.body", "body": body})
            return

        allowed = False
        deny_status = 404
        deny_msg = "Not found."
        fwd_scope = scope
        token_prefix = f"/mcp/{self.token}"

        if path == token_prefix or path == token_prefix + "/":
            allowed = True
            fwd_scope = dict(scope)
            fwd_scope["path"] = "/mcp"
            fwd_scope["raw_path"] = b"/mcp"
        elif path in ("/mcp", "/mcp/"):
            auth = ""
            for k, v in scope.get("headers") or ():
                if k.lower() == b"authorization":
                    auth = v.decode("latin-1", "replace")
                    break
            if auth.lower().startswith("bearer "):
                candidate = auth[7:].strip()
                if candidate and hmac.compare_digest(candidate, self.token):
                    allowed = True
                    fwd_scope = dict(scope)
                    fwd_scope["path"] = "/mcp"
                    fwd_scope["raw_path"] = b"/mcp"
            if not allowed:
                deny_status = 401
                deny_msg = "Missing or invalid Bearer token."
        elif path.startswith("/mcp/"):
            deny_status = 403
            deny_msg = "Invalid Bridger MCP access token."

        if not allowed:
            hdrs = list(sec_headers)
            if deny_status == 401:
                hdrs.append((b"www-authenticate", b'Bearer realm="bridger"'))
            body = json.dumps({"ok": False, "error": deny_msg}).encode("utf-8")
            await send({"type": "http.response.start", "status": deny_status, "headers": hdrs})
            await send({"type": "http.response.body", "body": body})
            return

        await self.app(fwd_scope, receive, send)


def build_http_app(
    config: BridgerConfig,
    *,
    token: str,
    niowl_bridge: Optional[NiOwlBridge] = None,
    proc_manager: Optional[ProcessManager] = None,
    config_path: Optional[Path] = None,
    addon_manager: Optional[AddonManager] = None,
) -> Tuple[Any, List[str], ProcessManager]:
    """Build a token-protected stateless Streamable HTTP ASGI app for Bridger."""
    shared_wm = WorkspaceManager(config.workspaces, config_path=config_path)
    shared_am = addon_manager or AddonManager(config_path=config_path)
    mcp, tool_names, pm = build_mcp_server(
        config,
        niowl_bridge=niowl_bridge,
        proc_manager=proc_manager,
        workspace_manager=shared_wm,
        addon_manager=shared_am,
    )
    starlette_app = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    gated = TokenGateASGI(
        starlette_app,
        token,
        service_name="bridger-mcp",
        profile=config.profile,
        workspace_manager=shared_wm,
        addon_manager=shared_am,
    )
    return gated, tool_names, pm
