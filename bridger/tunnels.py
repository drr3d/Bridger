"""Generic tunnel helpers (Tailscale Funnel, Cloudflare Quick Tunnel, local mode) and clipboard utilities."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import format_url_host, tunnel_backend_host

_CF_URL_RE = re.compile(r"(https://[a-zA-Z0-9-]+\.trycloudflare\.com)")


def _subprocess_opts() -> Dict[str, Any]:
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def find_free_port(host: str = "127.0.0.1", start: int = 3300) -> int:
    for port in range(start, start + 200):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((host, port)) != 0:
                return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def find_tailscale() -> Optional[str]:
    found = shutil.which("tailscale")
    if found:
        return found
    for cand in (
        Path("C:/Program Files/Tailscale/tailscale.exe"),
        Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"),
    ):
        if cand.is_file():
            return str(cand)
    return None


def read_tailscale_dns(ts_bin: str) -> Optional[str]:
    try:
        res = subprocess.run(
            [ts_bin, "status", "--json"],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
            **_subprocess_opts(),
        )
        if res.returncode != 0:
            return None
        doc = json.loads(res.stdout or "{}")
        dns = str((doc.get("Self") or {}).get("DNSName") or "").strip().rstrip(".")
        return dns or None
    except Exception:
        return None


def enable_tailscale_funnel(ts_bin: str, host: str, port: int, ts_path: str) -> Tuple[Optional[str], str]:
    dns = read_tailscale_dns(ts_bin)
    if not dns:
        return None, "Tailscale MagicDNS not available (ensure Tailscale is running)."
    target = f"http://{format_url_host(tunnel_backend_host(host))}:{port}"
    res = subprocess.run(
        [ts_bin, "funnel", "--bg", "--yes", f"--set-path={ts_path}", target],
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
        **_subprocess_opts(),
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:240]
        return None, f"Tailscale Funnel failed ({detail})."
    return dns, f"Tailscale Funnel active: {ts_path} -> {target}"


def find_cloudflared() -> Optional[str]:
    found = shutil.which("cloudflared")
    if found:
        return found
    for cand in (
        Path("C:/Program Files (x86)/cloudflared/cloudflared.exe"),
        Path("C:/Program Files/cloudflared/cloudflared.exe"),
        Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Links" / "cloudflared.exe",
    ):
        if cand.is_file():
            return str(cand)
    return None


def start_cloudflared(cf_bin: str, host: str, port: int, token: str) -> Tuple[subprocess.Popen[bytes], Optional[str], Path]:
    fd, tmp_log = tempfile.mkstemp(prefix="bridger_cf_", suffix=".log")
    os.close(fd)
    log_path = Path(tmp_log)
    target = f"http://{format_url_host(tunnel_backend_host(host))}:{port}"
    with log_path.open("w", encoding="utf-8") as log_fh:
        proc = subprocess.Popen(
            [cf_bin, "tunnel", "--no-autoupdate", "--url", target],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log_fh,
            **_subprocess_opts(),
        )
    url: Optional[str] = None
    for _ in range(30):
        if proc.poll() is not None:
            break
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        m = _CF_URL_RE.search(text)
        if m:
            url = f"{m.group(1)}/mcp/{token}"
            break
        time.sleep(0.5)
    return proc, url, log_path


def copy_clipboard(text: str) -> bool:
    candidates: List[List[str]]
    if os.name == "nt":
        candidates = [["clip.exe"]]
    elif sys.platform == "darwin":
        candidates = [["pbcopy"]]
    else:
        candidates = [["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for cmd in candidates:
        exe = shutil.which(cmd[0])
        if not exe:
            continue
        try:
            subprocess.run(
                [exe, *cmd[1:]],
                input=text,
                text=True,
                encoding="utf-8",
                check=True,
                timeout=5,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            continue
    return False