"""Tests for Streamable HTTP token authentication, profile gating, localhost HTTP probe, and tool execution."""
from __future__ import annotations

import json
import secrets
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from bridger.config import BridgerConfig, BridgerError, Workspace
from bridger.server import build_http_app
from bridger.tools_net import tool_http_probe


def _post_rpc(client: TestClient, path: str, payload: dict, headers: dict | None = None):
    hdrs = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if headers:
        hdrs.update(headers)
    return client.post(path, content=json.dumps(payload), headers=hdrs)


@pytest.mark.parametrize("profile,expected_count", [("readonly", 8), ("dev", 14), ("full", 17)])
def test_profile_tool_counts_and_http_auth(tmp_path: Path, profile: str, expected_count: int) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    token = secrets.token_urlsafe(24)
    cfg = BridgerConfig(workspaces=(ws,), profile=profile, audit_path=tmp_path / "audit.jsonl")
    app, tool_names, pm = build_http_app(cfg, token=token)
    assert len(tool_names) == expected_count

    try:
        with TestClient(app) as client:
            hz = client.get("/healthz")
            assert hz.status_code == 200 and hz.json()["status"] == "ok" and hz.json()["profile"] == profile

            unauth = _post_rpc(client, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert unauth.status_code == 401 and "www-authenticate" in {k.lower() for k in unauth.headers}

            wrong = _post_rpc(client, "/mcp/wrong_token_0123456789", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert wrong.status_code == 403

            # Bearer auth works on /mcp
            r_bearer = _post_rpc(
                client,
                "/mcp",
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r_bearer.status_code == 200
            tools = r_bearer.json()["result"]["tools"]
            assert len(tools) == expected_count

            # Path token auth works on /mcp/<token>
            r_path = _post_rpc(
                client,
                f"/mcp/{token}",
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "bridger_env_info", "arguments": {}},
                },
            )
            assert r_path.status_code == 200
            body_txt = r_path.json()["result"]["content"][0]["text"]
            parsed = json.loads(body_txt)
            assert parsed["ok"] is True and parsed["data"]["profile"] == profile
    finally:
        pm.stop_all()


def test_http_probe_blocks_non_loopback_by_default() -> None:
    with pytest.raises(BridgerError) as exc:
        tool_http_probe(url="https://example.com/api")
    assert exc.value.code == "remote_probe_blocked"