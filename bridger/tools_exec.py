"""Cross-OS shell execution and managed background process / persistent terminal controller."""
from __future__ import annotations

import atexit
import collections
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple

from .config import BridgerError, Workspace, select_workspace
from .security import resolve_in_workspace, scrub_secrets, validate_command

_MAX_RUN_OUTPUT = 24000
_MAX_PROC_LINES = 500
_MAX_PROC_BYTES = 128 * 1024
_MAX_CONCURRENT_PROCS = 12


def _build_env(cwd: Path, extra_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = os.environ.copy()
    path_prefixes: List[str] = []
    for cand in (cwd / ".venv" / "Scripts", cwd / ".venv" / "bin", cwd / "venv" / "Scripts", cwd / "venv" / "bin"):
        if cand.is_dir():
            path_prefixes.append(str(cand))
            break
    if sys.platform == "darwin":
        for brew_bin in ("/opt/homebrew/bin", "/usr/local/bin"):
            if Path(brew_bin).is_dir() and brew_bin not in env.get("PATH", "").split(os.pathsep):
                path_prefixes.append(brew_bin)
    if path_prefixes:
        env["PATH"] = os.pathsep.join(path_prefixes) + os.pathsep + env.get("PATH", "")
    if extra_env:
        for k, v in extra_env.items():
            key = str(k).strip()
            if not key or "\x00" in key or "\x00" in str(v):
                raise BridgerError("invalid_env", f"Invalid environment variable: {k!r}", 400)
            env[key] = str(v)
    return env


def _resolve_shell_cmd(command: str, shell: str) -> Tuple[Any, str]:
    mode = str(shell or "auto").strip().lower()
    if os.name == "nt":
        if mode in ("auto", "powershell"):
            exe = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or shutil.which("pwsh") or "powershell.exe"
            ps_script = (
                "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                "$OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                + command
            )
            return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script], "powershell"
        if mode == "pwsh":
            exe = shutil.which("pwsh.exe") or shutil.which("pwsh") or shutil.which("powershell.exe") or "powershell.exe"
            ps_script = (
                "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                "$OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                + command
            )
            return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script], "pwsh"
        if mode == "cmd":
            exe = shutil.which("cmd.exe") or "cmd.exe"
            return f'"{exe}" /d /s /c "{command}"', "cmd"
        if mode == "bash":
            exe = shutil.which("bash.exe") or shutil.which("bash")
            if not exe:
                raise BridgerError("shell_not_found", "Git Bash ('bash') was not found on PATH.", 404)
            return [exe, "-lc", command], "bash"
        raise BridgerError("invalid_shell", f"Unsupported shell on Windows: {shell!r}. Use auto, powershell, pwsh, cmd, or bash.", 400)

    # macOS & Linux
    if mode == "auto":
        if sys.platform == "darwin":
            exe = shutil.which("zsh") or shutil.which("bash") or "/bin/sh"
        else:
            exe = shutil.which("bash") or shutil.which("zsh") or "/bin/sh"
        chosen = Path(exe).name
        flag = "-lc" if chosen in ("bash", "zsh") else "-c"
        return [exe, flag, command], chosen
    if mode in ("bash", "zsh", "sh"):
        exe = shutil.which(mode) or (f"/bin/{mode}" if Path(f"/bin/{mode}").is_file() else "")
        if not exe:
            raise BridgerError("shell_not_found", f"Shell '{mode}' was not found on PATH.", 404)
        flag = "-lc" if mode in ("bash", "zsh") else "-c"
        return [exe, flag, command], mode
    raise BridgerError("invalid_shell", f"Unsupported shell on POSIX: {shell!r}. Use auto, bash, zsh, or sh.", 400)


def _terminate_process_tree(proc: subprocess.Popen[Any], grace_s: float = 2.0) -> None:
    """Cleanly terminate a subprocess and all of its children across Windows, Linux, and macOS."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=grace_s)
        except Exception:
            pass
        return

    # POSIX: kill the entire process group created via start_new_session=True
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2.0)
    except Exception:
        pass


def tool_run(
    workspaces: Sequence[Workspace],
    *,
    command: str,
    subdir: str = "",
    timeout: int = 60,
    shell: str = "auto",
    tail_output: bool = False,
    env: Optional[Dict[str, str]] = None,
    workspace: str = "",
) -> Dict[str, Any]:
    """Run a single cross-OS shell command inside an authorized workspace with timeout and output scrubbing."""
    validate_command(command)
    ws = select_workspace(workspaces, workspace)
    cwd_p, rel_dir = resolve_in_workspace(ws, subdir or ".", allow_root=True, forbid_git_dir=True)
    if not cwd_p.is_dir():
        raise BridgerError("subdir_not_found", f"Subdirectory not found: {rel_dir or '.'}", 404)

    limit_s = max(5, min(300, int(timeout or 60)))
    cmd_run, resolved_shell = _resolve_shell_cmd(command, shell)
    proc_env = _build_env(cwd_p, env)

    popen_kwargs: Dict[str, Any] = {
        "cwd": str(cwd_p),
        "env": proc_env,
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        popen_kwargs["creationflags"] = flags
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd_run, **popen_kwargs)
    except FileNotFoundError as exc:
        raise BridgerError("program_not_found", f"Executable not found: {exc.filename or (cmd_run[0] if isinstance(cmd_run, list) else cmd_run)}", 404) from None

    try:
        out_b, err_b = proc.communicate(timeout=float(limit_s))
    except subprocess.TimeoutExpired:
        _terminate_process_tree(proc)
        raise BridgerError("timeout", f"Command exceeded timeout of {limit_s}s and was terminated.", 504) from None

    stdout_txt = (out_b or b"").decode("utf-8", "replace")
    stderr_txt = (err_b or b"").decode("utf-8", "replace")
    combined = stdout_txt
    if stderr_txt:
        combined = combined + ("\n" if combined and not combined.endswith("\n") else "") + stderr_txt
    combined = scrub_secrets(combined)

    truncated = len(combined) > _MAX_RUN_OUTPUT
    if truncated:
        output = ("... (truncated at start)\n" + combined[-_MAX_RUN_OUTPUT:]) if tail_output else (combined[:_MAX_RUN_OUTPUT] + "\n... (truncated)")
    else:
        output = combined

    return {
        "workspace": ws.name,
        "cwd": str(cwd_p),
        "shell": resolved_shell,
        "exit_code": proc.returncode,
        "ok": proc.returncode == 0,
        "truncated": truncated,
        "output": output,
    }


@dataclass
class _ManagedProcess:
    proc_id: str
    name: str
    workspace: str
    cwd: str
    shell: str
    command: str
    proc: subprocess.Popen[bytes]
    started_at: float
    pty_master_fd: Optional[int] = None
    lines: Deque[Tuple[int, str]] = field(default_factory=lambda: collections.deque(maxlen=_MAX_PROC_LINES))
    total_lines: int = 0
    total_bytes: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def append_line(self, raw_line: str) -> None:
        cleaned = scrub_secrets(raw_line.rstrip("\r\n"))[:1000]
        with self.lock:
            self.total_lines += 1
            self.lines.append((self.total_lines, cleaned))
            self.total_bytes += len(cleaned)
            while self.total_bytes > _MAX_PROC_BYTES and len(self.lines) > 1:
                _, dropped = self.lines.popleft()
                self.total_bytes -= len(dropped)


class ProcessManager:
    """Manages background dev servers, watchers, and persistent interactive shell sessions."""

    def __init__(self) -> None:
        self._procs: Dict[str, _ManagedProcess] = {}
        self._lock = threading.Lock()
        atexit.register(self.stop_all)

    def _reader_pipe(self, mp: _ManagedProcess) -> None:
        stream = mp.proc.stdout
        if stream is None:
            return
        try:
            for raw in iter(stream.readline, b""):
                if not raw:
                    break
                mp.append_line(raw.decode("utf-8", "replace"))
        except OSError:
            pass

    def _reader_pty(self, mp: _ManagedProcess) -> None:
        fd = mp.pty_master_fd
        if fd is None:
            return
        buf = ""
        try:
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", "replace")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    mp.append_line(line)
        except OSError:
            pass
        if buf:
            mp.append_line(buf)

    def start(
        self,
        workspaces: Sequence[Workspace],
        *,
        command: str,
        name: str = "",
        subdir: str = "",
        shell: str = "auto",
        use_pty: bool = False,
        env: Optional[Dict[str, str]] = None,
        workspace: str = "",
    ) -> Dict[str, Any]:
        validate_command(command)
        ws = select_workspace(workspaces, workspace)
        cwd_p, rel_dir = resolve_in_workspace(ws, subdir or ".", allow_root=True, forbid_git_dir=True)
        if not cwd_p.is_dir():
            raise BridgerError("subdir_not_found", f"Subdirectory not found: {rel_dir or '.'}", 404)

        with self._lock:
            active_count = sum(1 for mp in self._procs.values() if mp.proc.poll() is None)
            if active_count >= _MAX_CONCURRENT_PROCS:
                raise BridgerError(
                    "too_many_processes",
                    f"Maximum {_MAX_CONCURRENT_PROCS} concurrent background processes reached. Stop one first.",
                    429,
                )

        cmd_run, resolved_shell = _resolve_shell_cmd(command, shell)
        proc_env = _build_env(cwd_p, env)
        proc_id = "proc_" + secrets.token_hex(4)
        label = str(name or "").strip()[:60] or proc_id

        pty_master: Optional[int] = None
        pty_slave: Optional[int] = None
        if use_pty and os.name != "nt":
            try:
                import pty  # POSIX stdlib only

                pty_master, pty_slave = pty.openpty()
            except Exception:
                pty_master, pty_slave = None, None

        popen_kwargs: Dict[str, Any] = {
            "cwd": str(cwd_p),
            "env": proc_env,
            "shell": False,
        }
        if pty_slave is not None:
            popen_kwargs.update({
                "stdin": pty_slave,
                "stdout": pty_slave,
                "stderr": pty_slave,
                "start_new_session": True,
                "close_fds": True,
            })
        else:
            popen_kwargs.update({
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
            })
            if os.name == "nt":
                popen_kwargs["creationflags"] = (
                    getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
            else:
                popen_kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(cmd_run, **popen_kwargs)
        except FileNotFoundError as exc:
            if pty_master is not None:
                os.close(pty_master)
            if pty_slave is not None:
                os.close(pty_slave)
            raise BridgerError("program_not_found", f"Executable not found: {exc.filename or (cmd_run[0] if isinstance(cmd_run, list) else cmd_run)}", 404) from None
        finally:
            if pty_slave is not None:
                try:
                    os.close(pty_slave)
                except OSError:
                    pass

        mp = _ManagedProcess(
            proc_id=proc_id,
            name=label,
            workspace=ws.name,
            cwd=str(cwd_p),
            shell=resolved_shell,
            command=command[:200],
            proc=proc,
            started_at=time.time(),
            pty_master_fd=pty_master,
        )
        with self._lock:
            self._procs[proc_id] = mp

        target_fn = self._reader_pty if pty_master is not None else self._reader_pipe
        threading.Thread(target=target_fn, args=(mp,), daemon=True).start()

        return {
            "proc_id": proc_id,
            "name": label,
            "pid": proc.pid,
            "workspace": ws.name,
            "cwd": str(cwd_p),
            "shell": resolved_shell,
            "pty": pty_master is not None,
            "running": proc.poll() is None,
        }

    def _get(self, proc_id: str) -> _ManagedProcess:
        key = str(proc_id or "").strip()
        with self._lock:
            mp = self._procs.get(key)
        if mp is None:
            raise BridgerError("process_not_found", f"Unknown process id: {proc_id!r}", 404)
        return mp

    def logs(self, *, proc_id: str, tail_lines: int = 80, since_line: int = 0) -> Dict[str, Any]:
        mp = self._get(proc_id)
        cap = max(1, min(_MAX_PROC_LINES, int(tail_lines or 80)))
        since = max(0, int(since_line or 0))
        with mp.lock:
            if since > 0:
                selected = [(no, txt) for no, txt in mp.lines if no > since][-cap:]
            else:
                selected = list(mp.lines)[-cap:]
            last_no = mp.total_lines
        rc = mp.proc.poll()
        return {
            "proc_id": mp.proc_id,
            "name": mp.name,
            "pid": mp.proc.pid,
            "running": rc is None,
            "exit_code": rc,
            "last_line": last_no,
            "lines": [f"{no}: {txt}" for no, txt in selected],
        }

    def ctl(self, *, action: str, proc_id: str = "", text: str = "", sig: str = "SIGINT") -> Dict[str, Any]:
        act = str(action or "list").strip().lower()
        if act == "list":
            with self._lock:
                items = list(self._procs.values())
            out = []
            for mp in items:
                rc = mp.proc.poll()
                out.append({
                    "proc_id": mp.proc_id,
                    "name": mp.name,
                    "pid": mp.proc.pid,
                    "workspace": mp.workspace,
                    "shell": mp.shell,
                    "running": rc is None,
                    "exit_code": rc,
                    "uptime_s": round(time.time() - mp.started_at, 1),
                    "lines_logged": mp.total_lines,
                })
            return {"count": len(out), "processes": out}

        mp = self._get(proc_id)
        if act == "status":
            rc = mp.proc.poll()
            return {
                "proc_id": mp.proc_id,
                "name": mp.name,
                "pid": mp.proc.pid,
                "workspace": mp.workspace,
                "cwd": mp.cwd,
                "shell": mp.shell,
                "command": mp.command,
                "running": rc is None,
                "exit_code": rc,
                "uptime_s": round(time.time() - mp.started_at, 1),
                "lines_logged": mp.total_lines,
            }

        if act == "input":
            if mp.proc.poll() is not None:
                raise BridgerError("process_exited", f"Process {mp.proc_id} has already exited.", 409)
            payload = str(text or "")
            validate_command(payload) if payload.strip() else None
            if not payload.endswith("\n"):
                payload += "\n"
            raw = payload.encode("utf-8")
            try:
                if mp.pty_master_fd is not None:
                    os.write(mp.pty_master_fd, raw)
                elif mp.proc.stdin is not None:
                    mp.proc.stdin.write(raw)
                    mp.proc.stdin.flush()
                else:
                    raise BridgerError("stdin_unavailable", "Process stdin is not writable.", 409)
            except OSError as exc:
                raise BridgerError("stdin_write_failed", f"Failed to write to stdin: {exc}", 500) from None
            return {"proc_id": mp.proc_id, "sent_bytes": len(raw), "running": mp.proc.poll() is None}

        if act == "signal":
            if mp.proc.poll() is not None:
                return {"proc_id": mp.proc_id, "signaled": False, "running": False, "exit_code": mp.proc.returncode}
            sig_name = str(sig or "SIGINT").strip().upper()
            if sig_name not in ("SIGINT", "SIGTERM"):
                raise BridgerError("invalid_signal", "Supported signals: SIGINT, SIGTERM.", 400)
            try:
                if os.name == "nt":
                    if sig_name == "SIGINT" and hasattr(signal, "CTRL_BREAK_EVENT"):
                        mp.proc.send_signal(signal.CTRL_BREAK_EVENT)
                    else:
                        mp.proc.terminate()
                else:
                    pgid = os.getpgid(mp.proc.pid)
                    os.killpg(pgid, signal.SIGINT if sig_name == "SIGINT" else signal.SIGTERM)
            except OSError as exc:
                raise BridgerError("signal_failed", f"Failed to send {sig_name}: {exc}", 500) from None
            time.sleep(0.1)
            rc = mp.proc.poll()
            return {"proc_id": mp.proc_id, "signal": sig_name, "signaled": True, "running": rc is None, "exit_code": rc}

        if act == "stop":
            _terminate_process_tree(mp.proc)
            if mp.pty_master_fd is not None:
                try:
                    os.close(mp.pty_master_fd)
                except OSError:
                    pass
                mp.pty_master_fd = None
            return {"proc_id": mp.proc_id, "stopped": True, "exit_code": mp.proc.poll()}

        raise BridgerError("unknown_action", f"Unknown proc_ctl action {action!r}. Use list, status, input, signal, or stop.", 400)

    def stop_all(self) -> None:
        with self._lock:
            items = list(self._procs.values())
        for mp in items:
            try:
                _terminate_process_tree(mp.proc, grace_s=1.0)
            except Exception:
                pass
            if mp.pty_master_fd is not None:
                try:
                    os.close(mp.pty_master_fd)
                except OSError:
                    pass
                mp.pty_master_fd = None