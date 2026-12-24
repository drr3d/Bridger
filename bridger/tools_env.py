"""Environment inspection tool: workspaces, git/sub-repos, runtimes, shells, CLI tools, and localhost ports."""
from __future__ import annotations

import os
import platform
import shutil
import socket
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .config import Workspace, select_workspace
from .tools_git import find_git_subrepos, git_summary


def _has_venv(root: Path) -> bool:
    return (
        (root / ".venv" / "Scripts" / "python.exe").is_file()
        or (root / ".venv" / "bin" / "python").is_file()
        or (root / "venv" / "Scripts" / "python.exe").is_file()
        or (root / "venv" / "bin" / "python").is_file()
    )


def _find_tool(name: str, extra_paths: Sequence[Path] = ()) -> bool:
    if shutil.which(name):
        return True
    return any(p.is_file() for p in extra_paths)


def _check_local_ports(ports: Sequence[int]) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for raw_p in ports[:20]:
        try:
            port = int(raw_p)
        except (TypeError, ValueError):
            continue
        if not (1 <= port <= 65535):
            continue
        listening = False
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.2)
                listening = s.connect_ex(("127.0.0.1", port)) == 0
        except OSError:
            listening = False
        results.append({"port": port, "listening": listening})
    return results


def tool_env_info(
    workspaces: Sequence[Workspace],
    *,
    workspace: str = "",
    check_ports: Optional[List[int]] = None,
    profile: str = "dev",
) -> Dict[str, Any]:
    """Return workspace inventory, git status/sub-repos, OS/runtime info, and available developer tools."""
    active = select_workspace(workspaces, workspace)
    ws_items: List[Dict[str, Any]] = []
    for ws in workspaces:
        ws_items.append({
            "name": ws.name,
            "path": str(ws.root),
            "has_venv": _has_venv(ws.root),
            "git": git_summary(ws.root),
            "subrepos": find_git_subrepos(ws.root),
        })

    tools = {
        "git": _find_tool("git"),
        "rg": _find_tool("rg"),
        "python": bool(shutil.which("python") or shutil.which("python3")),
        "node": _find_tool("node"),
        "npm": _find_tool("npm"),
        "docker": _find_tool("docker"),
        "ssh": _find_tool("ssh"),
        "powershell": bool(shutil.which("powershell.exe") or shutil.which("powershell")),
        "pwsh": bool(shutil.which("pwsh") or shutil.which("pwsh.exe")),
        "cmd": bool(os.name == "nt" and shutil.which("cmd.exe")),
        "bash": _find_tool("bash"),
        "zsh": _find_tool("zsh"),
        "tailscale": _find_tool(
            "tailscale",
            (
                Path("C:/Program Files/Tailscale/tailscale.exe"),
                Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
            ),
        ),
        "cloudflared": _find_tool(
            "cloudflared",
            (
                Path("C:/Program Files (x86)/cloudflared/cloudflared.exe"),
                Path("C:/Program Files/cloudflared/cloudflared.exe"),
            ),
        ),
    }

    data: Dict[str, Any] = {
        "active_workspace": active.name,
        "profile": profile,
        "os": {
            "name": os.name,
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python_version": sys.version.split()[0],
        },
        "workspaces": ws_items,
        "tools": tools,
    }
    if check_ports:
        data["ports"] = _check_local_ports(check_ports)
    return data