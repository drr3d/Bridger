"""Tests for Bridger's external AddonManager, HITL /ui addon API, hot-reload, and godot-bridge addon."""
from __future__ import annotations

import json
import secrets
import socket
import threading
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from bridger.addons import AddonManager, load_addon_manifest
from bridger.config import BridgerConfig, BridgerError, Workspace
from bridger.server import build_http_app

REPO_ROOT = Path(__file__).resolve().parent.parent
GODOT_ADDON_DIR = REPO_ROOT / "addons" / "godot-bridge"


def _make_sample_addon(base_dir: Path, addon_id: str = "echo-demo") -> Path:
    addon_dir = base_dir / addon_id
    addon_dir.mkdir(parents=True, exist_ok=True)
    (addon_dir / "addon.json").write_text(
        json.dumps(
            {
                "id": addon_id,
                "name": "Echo Demo",
                "version": "1.0.0",
                "description": "Minimal echo addon for tests",
                "entry": "addon.py",
                "permissions": ["demo"],
                "default_config": {"prefix": "hi"},
            }
        ),
        encoding="utf-8",
    )
    (addon_dir / "addon.py").write_text(
        "ACTIONS = {'echo': {'description': 'Echo text'}}\n"
        "def handle(action, args, config, context):\n"
        "    if action == 'echo':\n"
        "        return {'msg': f\"{config.get('prefix')}:{args.get('text', '')}\", 'ws': [w['name'] for w in context['workspaces']]}\n"
        "    raise ValueError(f'unknown action {action}')\n",
        encoding="utf-8",
    )
    return addon_dir


def test_manifest_blocks_entry_escape(tmp_path: Path) -> None:
    bad = tmp_path / "bad-addon"
    bad.mkdir()
    (bad / "addon.json").write_text(
        json.dumps({"id": "bad-addon", "entry": "../outside.py"}),
        encoding="utf-8",
    )
    with pytest.raises(BridgerError) as exc:
        load_addon_manifest(bad)
    assert exc.value.code == "addon_entry_escape"


def test_chat_addon_hitl_approve_hot_reload_and_persistence(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws_one"
    ws_dir.mkdir()
    ws = Workspace(name="ws_one", root=ws_dir.resolve())
    addon_dir = _make_sample_addon(tmp_path)
    cfg_path = tmp_path / "config.json"

    token = secrets.token_urlsafe(24)
    cfg = BridgerConfig(workspaces=(ws,), profile="dev", audit_path=None)
    app, tool_names, pm = build_http_app(cfg, token=token, config_path=cfg_path)
    assert {"bridger_addon_list", "bridger_addon_request", "bridger_addon_call"}.issubset(set(tool_names))

    hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    try:
        with TestClient(app) as client:
            # 1. Request install from chat -> pending HITL
            r_req = client.post(
                f"/mcp/{token}",
                content=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "bridger_addon_request",
                        "arguments": {"action": "install", "path": str(addon_dir), "reason": "unit test"},
                    },
                }),
                headers=hdrs,
            )
            assert r_req.status_code == 200
            req_doc = json.loads(r_req.json()["result"]["content"][0]["text"])
            assert req_doc["ok"] is True and req_doc["data"]["status"] == "pending_approval"
            req_id = req_doc["data"]["request"]["request_id"]

            # 2. Not callable before approval
            r_before = client.post(
                f"/mcp/{token}",
                content=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "bridger_addon_call",
                        "arguments": {"addon": "echo-demo", "action": "echo", "args": {"text": "test"}},
                    },
                }),
                headers=hdrs,
            )
            before_doc = json.loads(r_before.json()["result"]["content"][0]["text"])
            assert before_doc["ok"] is False and before_doc["code"] == "addon_not_found"

            # 3. Approve on /api/addons/approve
            r_app = client.post(
                "/api/addons/approve",
                content=json.dumps({"request_id": req_id}),
                headers={"Content-Type": "application/json"},
            )
            assert r_app.status_code == 200 and r_app.json()["approved"] is True

            # 4. Hot-reload: immediately callable via bridger_addon_call
            r_call = client.post(
                f"/mcp/{token}",
                content=json.dumps({
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "bridger_addon_call",
                        "arguments": {"addon": "echo-demo", "action": "echo", "args": {"text": "world"}},
                    },
                }),
                headers=hdrs,
            )
            call_doc = json.loads(r_call.json()["result"]["content"][0]["text"])
            assert call_doc["ok"] is True
            assert call_doc["data"] == {"msg": "hi:world", "ws": ["ws_one"]}

            # 5. Configure & disable via local UI API
            r_cfg = client.post(
                "/api/addons/configure",
                content=json.dumps({"addon_id": "echo-demo", "config": {"prefix": "yo"}}),
                headers={"Content-Type": "application/json"},
            )
            assert r_cfg.status_code == 200 and r_cfg.json()["configured"] is True

            r_dis = client.post(
                "/api/addons/disable",
                content=json.dumps({"addon_id": "echo-demo"}),
                headers={"Content-Type": "application/json"},
            )
            assert r_dis.status_code == 200 and r_dis.json()["addon"]["enabled"] is False
    finally:
        pm.stop_all()

    # 6. Persisted across fresh AddonManager instance
    reloaded = AddonManager(config_path=cfg_path)
    listing = reloaded.list_addons()
    assert listing["count"] == 1
    assert listing["addons"][0]["id"] == "echo-demo"
    assert listing["addons"][0]["enabled"] is False
    assert listing["addons"][0]["config"]["prefix"] == "yo"


def test_godot_bridge_addon_against_mock_tcp_server(tmp_path: Path) -> None:
    """Verify bundled addons/godot-bridge speaks newline-delimited JSON TCP protocol."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]
    stop_flag = threading.Event()

    def _serve() -> None:
        srv.settimeout(0.2)
        while not stop_flag.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                raw = conn.recv(65536).decode("utf-8").strip()
                req = json.loads(raw)
                tool = req.get("tool")
                if tool == "list_tools":
                    reply = {"type": "result", "id": req["id"], "result": {"tools": ["ping_game", "reload_scene"]}}
                elif tool == "reload_scene":
                    reply = {"type": "result", "id": req["id"], "result": {"action": "opened", "path": req["args"]["path"]}}
                else:
                    reply = {"type": "result", "id": req["id"], "result": {"echo_tool": tool}}
                conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    try:
        am = AddonManager()
        res = am.install_addon(str(GODOT_ADDON_DIR), enable=True, config={"port": port}, persist=False)
        assert res["addon"]["id"] == "godot-bridge"

        st = am.call_action("godot-bridge", "status")
        assert st["connected"] is True and st["tools_count"] == 2

        rl = am.call_action("godot-bridge", "reload_scene", {"path": "res://scenes/main.tscn"})
        assert rl == {"action": "opened", "path": "res://scenes/main.tscn"}

        # Non-loopback blocked by default
        with pytest.raises(BridgerError):
            am.call_action("godot-bridge", "status", {"host": "192.168.1.99"})
    finally:
        stop_flag.set()
        srv.close()
        t.join(timeout=2)
