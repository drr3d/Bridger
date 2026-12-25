"""Command-line interface for Bridger MCP server (Streamable HTTP and stdio)."""
from __future__ import annotations

import argparse
import atexit
import os
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Optional, Sequence

from . import __version__
from .addons import AddonManager
from .config import (
    BridgerConfig,
    BridgerError,
    DEFAULT_HOST,
    DEFAULT_PORT,
    DEFAULT_SERVER_NAME,
    DEFAULT_TOOL_PREFIX,
    DEFAULT_TS_PATH,
    PROFILES,
    TOKEN_RE,
    TUNNEL_MODES,
    default_audit_path,
    default_config_path,
    format_url_host,
    is_loopback_host,
    load_config,
    normalize_profile,
    normalize_tool_prefix,
    normalize_tunnel_path,
    prepare_workspaces,
    save_config,
    tunnel_backend_host,
)
from .niowl_bridge import NiOwlBridge
from .server import build_http_app, build_mcp_server
from .tunnels import (
    copy_clipboard,
    enable_tailscale_funnel,
    find_cloudflared,
    find_tailscale,
    read_tailscale_dns,
    start_cloudflared,
)


def _utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="bridger",
        description="Bridger — Open-source, LLM-agnostic coding MCP server (Streamable HTTP & stdio).",
    )
    p.add_argument("--version", action="version", version=f"bridger {__version__}")
    p.add_argument("--name", default=DEFAULT_SERVER_NAME, help=f"MCP server name (default: {DEFAULT_SERVER_NAME}).")
    p.add_argument("--dir", dest="dirs", action="append", default=[], help="Primary project directory (default: cwd). Repeatable.")
    p.add_argument("--extra", dest="extras", action="append", default=[], help="Additional authorized workspace directory. Repeatable.")
    p.add_argument(
        "--profile",
        choices=PROFILES,
        default=None,
        help="Security profile: readonly (inspect only), dev (default: edit/git/run), full (+ background processes & persistent shells).",
    )
    p.add_argument(
        "--tool-prefix",
        default=None,
        help=f"Prefix for Bridger tool names (default: {DEFAULT_TOOL_PREFIX} -> {DEFAULT_TOOL_PREFIX}_*).",
    )
    p.add_argument("--mode", choices=("http", "stdio"), default="http", help="Transport mode (default: http).")
    p.add_argument("--host", default=DEFAULT_HOST, help=f"HTTP bind host (default: {DEFAULT_HOST}).")
    p.add_argument("--port", type=int, default=None, help=f"Local HTTP port (default: {DEFAULT_PORT}).")
    p.add_argument(
        "--tunnel",
        choices=TUNNEL_MODES,
        default=None,
        help="Exposure mode (default: local). Use tailscale, cloudflared, or auto for remote HTTPS access.",
    )
    p.add_argument("--ts-path", default=None, help=f"Tailscale Funnel path prefix (default: {DEFAULT_TS_PATH}).")
    p.add_argument("--token", default="", help="Explicit 16-128 char URL-safe access token (or env BRIDGER_TOKEN; not persisted).")
    p.add_argument("--reset-token", action="store_true", help="Generate and persist a fresh access token.")
    p.add_argument("--config", default="", help="Path to user config JSON (default: user config dir/config.json).")
    p.add_argument("--allow-secrets", action="store_true", help="Allow reading/editing sensitive files like .env/keys (blocked by default).")
    p.add_argument("--allow-remote-probe", action="store_true", help="Allow bridger_http_probe to target non-loopback hosts.")
    p.add_argument("--no-audit", action="store_true", help="Disable local JSONL audit logging.")
    p.add_argument("--no-clipboard", action="store_true", help="Do not copy the MCP URL to clipboard on startup.")
    # Optional NiOwl memory integration
    p.add_argument("--niowl-dir", default="", help="Optional path to a local NiOwl repo/plugin folder to mount its 7 memory tools.")
    p.add_argument("--niowl-client", default="other", help="NiOwl client identity (claude-code, agy, codex, other).")
    p.add_argument("--niowl-url", default="", help="Optional NIRINA plugin API URL override for NiOwl.")
    return p.parse_args(list(argv) if argv is not None else None)


def main(argv: Optional[Sequence[str]] = None) -> int:
    _utf8_streams()
    args = parse_args(argv)

    cfg_path = Path(args.config).expanduser() if args.config else default_config_path()
    saved = load_config(cfg_path)

    try:
        profile = normalize_profile(args.profile if args.profile is not None else str(saved.get("profile") or "dev"))
        tool_prefix = normalize_tool_prefix(
            args.tool_prefix if args.tool_prefix is not None else str(saved.get("tool_prefix") or DEFAULT_TOOL_PREFIX)
        )
        ts_path = normalize_tunnel_path(
            args.ts_path if args.ts_path is not None else str(saved.get("ts_path") or DEFAULT_TS_PATH)
        )
        all_dirs = [Path(d) for d in (args.dirs or [])] + [Path(d) for d in (args.extras or [])]
        if isinstance(saved.get("workspaces"), list):
            for item in saved["workspaces"]:
                p_str = item.get("path") if isinstance(item, dict) else item
                if p_str and Path(str(p_str)).is_dir():
                    all_dirs.append(Path(str(p_str)))
        workspaces = tuple(prepare_workspaces(all_dirs or [Path.cwd()]))
    except BridgerError as exc:
        print(f"Bridger error ({exc.code}): {exc.message}", file=sys.stderr)
        return 2

    niowl_bridge: Optional[NiOwlBridge] = None
    if args.niowl_dir:
        try:
            niowl_bridge = NiOwlBridge(Path(args.niowl_dir), client_name=args.niowl_client, url=args.niowl_url)
        except BridgerError as exc:
            print(f"Bridger NiOwl bridge error ({exc.code}): {exc.message}", file=sys.stderr)
            return 2

    audit_path = None if args.no_audit else default_audit_path()
    config = BridgerConfig(
        workspaces=workspaces,
        profile=profile,
        tool_prefix=tool_prefix,
        server_name=args.name,
        allow_secrets=bool(args.allow_secrets),
        allow_remote_probe=bool(args.allow_remote_probe),
        audit_path=audit_path,
    )

    if args.mode == "stdio":
        am = AddonManager(config_path=cfg_path)
        mcp, _, pm = build_mcp_server(config, niowl_bridge=niowl_bridge, addon_manager=am)
        try:
            mcp.run("stdio")
        finally:
            pm.stop_all()
        return 0

    import uvicorn

    port = int(args.port if args.port is not None else (saved.get("port") or DEFAULT_PORT))
    tunnel_mode = args.tunnel if args.tunnel is not None else str(saved.get("tunnel") or "local")
    if tunnel_mode not in TUNNEL_MODES:
        tunnel_mode = "local"

    explicit_token = str(args.token or os.environ.get("BRIDGER_TOKEN") or "").strip()
    if explicit_token:
        if not TOKEN_RE.match(explicit_token):
            print("Bridger error: token must be 16-128 URL-safe characters (A-Z, a-z, 0-9, _, -).", file=sys.stderr)
            return 2
        token = explicit_token
    else:
        saved_tok = str(saved.get("token") or "")
        if not args.reset_token and TOKEN_RE.match(saved_tok):
            token = saved_tok
        else:
            token = secrets.token_urlsafe(24)
        save_config(
            cfg_path,
            {
                **saved,
                "version": 1,
                "name": args.name,
                "profile": profile,
                "tool_prefix": tool_prefix,
                "port": port,
                "tunnel": tunnel_mode,
                "ts_path": ts_path,
                "token": token,
            },
        )

    app, tool_names, pm = build_http_app(config, token=token, niowl_bridge=niowl_bridge, config_path=cfg_path)

    cf_proc: Optional[subprocess.Popen[bytes]] = None
    cf_log: Optional[Path] = None

    def _cleanup() -> None:
        nonlocal cf_proc, cf_log
        pm.stop_all()
        if cf_proc is not None and cf_proc.poll() is None:
            try:
                cf_proc.terminate()
                cf_proc.wait(timeout=4)
            except Exception:
                try:
                    cf_proc.kill()
                except Exception:
                    pass
        cf_proc = None
        if cf_log is not None:
            try:
                cf_log.unlink(missing_ok=True)
            except OSError:
                pass
            cf_log = None

    atexit.register(_cleanup)

    local_url = f"http://{format_url_host(tunnel_backend_host(args.host))}:{port}/mcp/{token}"
    active_url = local_url
    tunnel_note = (
        "Local loopback only."
        if is_loopback_host(args.host)
        else f"Bound to {args.host} (place behind a TLS reverse proxy outside loopback)."
    )

    chosen = tunnel_mode
    ts_bin = find_tailscale()
    cf_bin = find_cloudflared()
    if chosen == "auto":
        if ts_bin and read_tailscale_dns(ts_bin):
            chosen = "tailscale"
        elif cf_bin:
            chosen = "cloudflared"
        else:
            chosen = "local"

    if chosen == "tailscale":
        if not ts_bin:
            tunnel_note = "Tailscale not found; serving local URL only."
        else:
            dns, msg = enable_tailscale_funnel(ts_bin, args.host, port, ts_path)
            tunnel_note = msg
            if dns:
                prefix = "" if ts_path == "/" else ts_path
                active_url = f"https://{dns}{prefix}/mcp/{token}"
    elif chosen == "cloudflared":
        if not cf_bin:
            tunnel_note = "cloudflared not found; serving local URL only."
        else:
            print("Starting Cloudflare Quick Tunnel...", flush=True)
            cf_proc, cf_url, cf_log = start_cloudflared(cf_bin, args.host, port, token)
            if cf_url:
                active_url = cf_url
                tunnel_note = "Cloudflare Quick Tunnel active."
            else:
                tunnel_note = "Cloudflare Quick Tunnel did not return a URL; serving local URL only."

    copied = False if args.no_clipboard else copy_clipboard(active_url)

    print("", flush=True)
    print(f"=== {args.name} v{__version__} ===", flush=True)
    for ws in workspaces:
        print(f"  Workspace : {ws.name} -> {ws.root}", flush=True)
    print(f"  Profile   : {profile} ({len(tool_names)} tools)", flush=True)
    print(f"  Tools     : {', '.join(tool_names)}", flush=True)
    if niowl_bridge is not None:
        st = niowl_bridge.status_summary()
        paired = "paired" if st["nirina_paired"] else "local only"
        print(f"  NiOwl     : {st['db_path']} ({st['notes_total']} notes, client={st['client']}, NIRINA={paired})", flush=True)
    print(f"  Config    : {cfg_path}" + (" (token overridden via CLI/env)" if explicit_token else ""), flush=True)
    print(f"  Audit Log : {audit_path if audit_path else 'disabled'}", flush=True)
    print(f"  Tunnel    : {tunnel_note}", flush=True)
    print(f"  Local URL : {local_url}", flush=True)
    print(f"  MCP URL   : {active_url}" + ("  [copied to clipboard]" if copied else ""), flush=True)
    print('  Bearer    : POST /mcp with header "Authorization: Bearer <token>" is also supported.', flush=True)
    print("  Health    : /healthz", flush=True)
    print(f"  Local UI  : http://{format_url_host(tunnel_backend_host(args.host))}:{port}/ui (loopback only)", flush=True)
    print("  Press Ctrl+C to stop. (Avoid 'tailscale funnel reset' if you share Funnel paths with other apps.)", flush=True)
    print("", flush=True)

    try:
        uvicorn.run(app, host=args.host, port=port, log_level="warning", access_log=False)
    except KeyboardInterrupt:
        pass
    finally:
        _cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())