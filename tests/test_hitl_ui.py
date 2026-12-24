"""Tests for localhost-only /ui and HITL chat workspace approval + hot-reload."""
from __future__ import annotations

import json
import secrets
from pathlib import Path

from starlette.testclient import TestClient

from bridger.config import BridgerConfig, Workspace
from bridger.server import build_http_app


def test_chat_workspace_request_hitl_approve_and_hot_reload(tmp_path: Path) -> None:
    ws_main = Workspace(name="main_ws", root=(tmp_path / "main_ws").resolve())
    (tmp_path / "main_ws").mkdir()
    extra_dir = tmp_path / "extra_proj"
    extra_dir.mkdir()
    (extra_dir / "app.py").write_text("print('extra')\n", encoding="utf-8")

    token = secrets.token_urlsafe(24)
    cfg = BridgerConfig(workspaces=(ws_main,), profile="dev", audit_path=None)
    app, tool_names, pm = build_http_app(cfg, token=token)
    assert "bridger_workspace_request" in tool_names

    hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    try:
        with TestClient(app) as client:
            # 1. Request via MCP chat tool -> queues for HITL approval (not yet active)
            r_req = client.post(
                f"/mcp/{token}",
                content=json.dumps({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {
                        "name": "bridger_workspace_request",
                        "arguments": {"path": str(extra_dir), "name": "extra_proj", "reason": "test hot-reload"},
                    },
                }),
                headers=hdrs,
            )
            assert r_req.status_code == 200
            req_doc = json.loads(r_req.json()["result"]["content"][0]["text"])
            assert req_doc["ok"] is True and req_doc["data"]["status"] == "pending_approval"
            req_id = req_doc["data"]["request"]["request_id"]

            # 2. Check /ui HTML & /api/workspaces pending queue
            r_ui = client.get("/ui")
            assert r_ui.status_code == 200 and "Bridger Local Control" in r_ui.text

            r_list = client.get("/api/workspaces")
            assert r_list.status_code == 200
            assert len(r_list.json()["pending"]) == 1

            # 3. Approve via HITL API -> hot-reloads workspace immediately
            r_app = client.post("/api/workspaces/approve", content=json.dumps({"request_id": req_id}), headers={"Content-Type": "application/json"})
            assert r_app.status_code == 200 and r_app.json()["approved"] is True

            # 4. Read file from newly approved workspace without restarting server
            r_read = client.post(
                f"/mcp/{token}",
                content=json.dumps({
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {
                        "name": "bridger_read_files",
                        "arguments": {"workspace": "extra_proj", "files": [{"path": "app.py"}]},
                    },
                }),
                headers=hdrs,
            )
            read_doc = json.loads(r_read.json()["result"]["content"][0]["text"])
            assert read_doc["ok"] is True and "print('extra')" in read_doc["data"]["files"][0]["content"]
    finally:
        pm.stop_all()
