"""Tests for cross-OS shell execution, secret scrubbing, and managed background processes."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from bridger.config import Workspace
from bridger.tools_exec import ProcessManager, tool_run


def _py_cmd(args: str) -> str:
    if os.name == "nt":
        return f'& "{sys.executable}" {args}'
    return f'"{sys.executable}" {args}'


def test_tool_run_and_secret_scrubbing(tmp_path: Path) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    script = tmp_path / "print_secret.py"
    script.write_text("print('hello_bridger')\nprint('api_key=mysecretkey123456')\n", encoding="utf-8")

    res = tool_run([ws], command=_py_cmd(f'"{script}"'))
    assert res["ok"] is True, res["output"]
    assert "hello_bridger" in res["output"]
    assert "mysecretkey123456" not in res["output"]
    assert "[redacted]" in res["output"]

    if os.name == "nt":
        res_cmd = tool_run([ws], command=f'"{sys.executable}" "{script}"', shell="cmd")
        assert res_cmd["ok"] is True, res_cmd["output"]
        assert "hello_bridger" in res_cmd["output"]
        assert "mysecretkey123456" not in res_cmd["output"]


def test_process_manager_interactive_input_logs_and_stop(tmp_path: Path) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    pm = ProcessManager()
    script = tmp_path / "echo_loop.py"
    script.write_text(
        "import sys\n"
        "print('READY', flush=True)\n"
        "for line in sys.stdin:\n"
        "    print('GOT:' + line.strip(), flush=True)\n",
        encoding="utf-8",
    )
    try:
        started = pm.start([ws], command=_py_cmd(f'-u "{script}"'), name="echo")
        pid_key = started["proc_id"]
        assert started["running"] is True

        for _ in range(40):
            lg = pm.logs(proc_id=pid_key)
            if any("READY" in ln for ln in lg["lines"]):
                break
            time.sleep(0.1)
        assert any("READY" in ln for ln in pm.logs(proc_id=pid_key)["lines"]), pm.logs(proc_id=pid_key)

        pm.ctl(action="input", proc_id=pid_key, text="ping_world")
        for _ in range(40):
            lg = pm.logs(proc_id=pid_key)
            if any("GOT:ping_world" in ln for ln in lg["lines"]):
                break
            time.sleep(0.1)
        assert any("GOT:ping_world" in ln for ln in pm.logs(proc_id=pid_key)["lines"]), pm.logs(proc_id=pid_key)

        listed = pm.ctl(action="list")
        assert listed["count"] == 1
        stopped = pm.ctl(action="stop", proc_id=pid_key)
        assert stopped["stopped"] is True
    finally:
        pm.stop_all()