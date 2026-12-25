"""Bridger Community Addon: Godot MCP Bridge client (compatible with letsagents/godot-mcp TCP protocol)."""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import subprocess
from pathlib import Path
from typing import Any, Dict, Tuple

ACTIONS: Dict[str, Dict[str, Any]] = {
    "status": {
        "description": "Check if the Godot MCP Bridge TCP server is listening and list available bridge tools.",
        "params": {},
    },
    "list_bridge_tools": {
        "description": "List all tools exposed by the connected Godot MCP Bridge plugin.",
        "params": {},
    },
    "call": {
        "description": "Invoke any Godot MCP Bridge tool by name over TCP (newline-delimited JSON).",
        "params": {
            "tool": "string (required) — e.g. play_scene, get_scene_tree, inspect_node, simulate_input",
            "args": "object (optional) — tool arguments forwarded to Godot",
            "timeout": "number (optional) — override TCP read timeout in seconds",
        },
    },
    "reload_scene": {
        "description": "Open or reload a scene in the Godot Editor (e.g. res://scenes/main.tscn).",
        "params": {"path": "string (required) — res:// path to scene"},
    },
    "play_scene": {
        "description": "Start playing the main scene (or a specific scene) in the Godot Editor.",
        "params": {"scene_path": "string (optional) — res:// scene path"},
    },
    "stop_scene": {
        "description": "Stop the currently running game in the Godot Editor.",
        "params": {},
    },
    "ping_game": {
        "description": "Verify the running game's debugger session is connected.",
        "params": {},
    },
    "get_scene_tree": {
        "description": "Inspect the live runtime scene tree of the running game.",
        "params": {},
    },
    "inspect_node": {
        "description": "Read properties of a node in the running game.",
        "params": {"node_id": "int (optional)", "path": "string (optional)"},
    },
    "set_node_property": {
        "description": "Mutate a property on a live node in the running game.",
        "params": {"path": "string", "property": "string", "value": "any"},
    },
    "call_node_method": {
        "description": "Call a method on a live node in the running game.",
        "params": {"path": "string", "method": "string", "args": "list (optional)"},
    },
    "get_runtime_errors": {
        "description": "Fetch buffered runtime errors from the running game.",
        "params": {},
    },
    "get_console_output": {
        "description": "Fetch recent print/console output from the running game.",
        "params": {},
    },
    "screenshot": {
        "description": "Capture a JPEG screenshot of the running game viewport.",
        "params": {},
    },
    "simulate_input": {
        "description": "Inject a synthetic key/mouse/action InputEvent into the running game.",
        "params": {"args": "See letsagents/godot-mcp simulate_input schema"},
    },
    "eval": {
        "description": "Evaluate a single GDScript expression in the running game.",
        "params": {"expression": "string"},
    },
    "list_assets": {
        "description": "List project assets via Godot EditorFileSystem (no Play required).",
        "params": {"path": "string (optional)", "type": "string (optional)"},
    },
    "launch_editor": {
        "description": "Launch the Godot Editor detached for a project directory containing project.godot.",
        "params": {
            "project_path": "string (required) — path to folder containing project.godot",
            "godot_exe": "string (optional) — override configured godot_exe path",
        },
    },
}

_DIRECT_FORWARD = {
    "list_bridge_tools": "list_tools",
    "reload_scene": "reload_scene",
    "play_scene": "play_scene",
    "stop_scene": "stop_scene",
    "ping_game": "ping_game",
    "get_scene_tree": "get_scene_tree",
    "inspect_node": "inspect_node",
    "set_node_property": "set_node_property",
    "call_node_method": "call_node_method",
    "get_runtime_errors": "get_runtime_errors",
    "get_console_output": "get_console_output",
    "screenshot": "screenshot",
    "simulate_input": "simulate_input",
    "eval": "eval",
    "list_assets": "list_assets",
}


def _is_loopback(host: str) -> bool:
    h = str(host or "").strip().lower().strip("[]")
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _endpoint(config: Dict[str, Any], args: Dict[str, Any]) -> Tuple[str, int, float]:
    host = str(args.get("host") or config.get("host") or "127.0.0.1").strip()
    if not bool(config.get("allow_remote", False)) and not _is_loopback(host):
        raise ValueError(f"Non-loopback host {host!r} is blocked. Set allow_remote=true in addon config to override.")
    port = int(args.get("port") or config.get("port") or 6510)
    if not (1 <= port <= 65535):
        raise ValueError(f"Invalid TCP port: {port}")
    timeout = float(args.get("timeout") or config.get("timeout") or 10.0)
    return host, port, max(0.5, min(timeout, 120.0))


def _tcp_call(host: str, port: int, timeout: float, tool: str, tool_args: Dict[str, Any]) -> Dict[str, Any]:
    payload = json.dumps({"type": "call", "id": 1, "tool": tool, "args": tool_args}, ensure_ascii=False) + "\n"
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(payload.encode("utf-8"))
            chunks = bytearray()
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.extend(data)
                if b"\n" in data:
                    break
    except OSError as exc:
        raise RuntimeError(
            f"Cannot connect to Godot MCP Bridge at {host}:{port} ({exc}). "
            "Make sure Godot Editor is open with the Godot MCP Bridge plugin enabled."
        ) from exc

    line = chunks.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
    if not line:
        raise RuntimeError(f"Empty response from Godot MCP Bridge at {host}:{port}.")
    doc = json.loads(line)
    if isinstance(doc, dict) and doc.get("error"):
        raise RuntimeError(f"Godot bridge error ({tool}): {doc['error']}")
    return doc.get("result") if isinstance(doc, dict) and "result" in doc else doc


def _launch_editor(args: Dict[str, Any], config: Dict[str, Any]) -> Dict[str, Any]:
    project_raw = str(args.get("project_path") or "").strip()
    if not project_raw:
        raise ValueError("'project_path' is required for launch_editor.")
    project_dir = Path(project_raw).expanduser().resolve()
    if not (project_dir / "project.godot").is_file():
        raise ValueError(f"No project.godot found in {project_dir}")

    exe_raw = str(args.get("godot_exe") or config.get("godot_exe") or "").strip()
    if not exe_raw:
        raise ValueError("Set 'godot_exe' in addon config or pass 'godot_exe' argument.")
    exe_path = Path(exe_raw).expanduser().resolve()
    if not exe_path.is_file():
        raise ValueError(f"Godot executable not found: {exe_path}")

    kwargs: Dict[str, Any] = {
        "cwd": str(project_dir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen([str(exe_path), "--editor", "--path", str(project_dir)], **kwargs)
    return {
        "launched": True,
        "pid": proc.pid,
        "godot_exe": str(exe_path),
        "project_path": str(project_dir),
    }


def handle(action: str, args: Dict[str, Any], config: Dict[str, Any], context: Dict[str, Any]) -> Any:
    if action == "status":
        host, port, timeout = _endpoint(config, args)
        try:
            res = _tcp_call(host, port, min(timeout, 3.0), "list_tools", {})
            tools = res.get("tools", []) if isinstance(res, dict) else []
            return {
                "connected": True,
                "host": host,
                "port": port,
                "tools_count": len(tools),
                "tools": tools,
                "godot_exe": str(config.get("godot_exe") or ""),
            }
        except RuntimeError as exc:
            return {
                "connected": False,
                "host": host,
                "port": port,
                "error": str(exc),
                "godot_exe": str(config.get("godot_exe") or ""),
            }

    if action == "launch_editor":
        return _launch_editor(args, config)

    if action == "call":
        tool = str(args.get("tool") or "").strip()
        if not tool:
            raise ValueError("'tool' is required for action 'call'.")
        tool_args = args.get("args") if isinstance(args.get("args"), dict) else {}
        host, port, timeout = _endpoint(config, args)
        return _tcp_call(host, port, timeout, tool, tool_args)

    if action in _DIRECT_FORWARD:
        host, port, timeout = _endpoint(config, args)
        forwarded = {k: v for k, v in args.items() if k not in ("host", "port", "timeout")}
        return _tcp_call(host, port, timeout, _DIRECT_FORWARD[action], forwarded)

    raise ValueError(f"Unknown godot-bridge action: {action!r}. Available: {', '.join(sorted(ACTIONS))}")
