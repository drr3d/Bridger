"""Tests for security guardrails: path sandbox, secrets, cross-OS command denylist, scrubbing, and audit logs."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bridger.config import BridgerError, Workspace
from bridger.security import (
    AuditLogger,
    is_secret_path,
    resolve_in_workspace,
    scrub_secrets,
    validate_command,
    validate_git_ref,
)


def test_path_traversal_and_git_internal_blocked(tmp_path: Path) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    with pytest.raises(BridgerError) as exc:
        resolve_in_workspace(ws, "../outside.txt")
    assert exc.value.code == "access_denied"

    with pytest.raises(BridgerError) as exc_git:
        resolve_in_workspace(ws, ".git/config", forbid_git_dir=True)
    assert exc_git.value.code == "git_internal_locked"

    with pytest.raises(BridgerError) as exc_null:
        resolve_in_workspace(ws, "a\x00b.txt")
    assert exc_null.value.code == "invalid_path"


def test_secret_detection_and_exceptions(tmp_path: Path) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    assert is_secret_path(".env") is True
    assert is_secret_path("sub/.env.production") is True
    assert is_secret_path("keys/server.pem") is True
    assert is_secret_path(".ssh/id_ed25519") is True
    assert is_secret_path(".env.example") is False
    assert is_secret_path(".ssh/id_ed25519.pub") is False

    with pytest.raises(BridgerError) as exc:
        resolve_in_workspace(ws, ".env")
    assert exc.value.code == "secret_file_blocked"

    p, rel = resolve_in_workspace(ws, ".env.example")
    assert rel == ".env.example"
    assert p == ws.root / ".env.example"


@pytest.mark.parametrize(
    "bad_cmd",
    [
        "git push origin main",
        "git reset --hard HEAD~1",
        "git clean -fd",
        "gh repo delete my/repo",
        "shutdown /s /t 0",
        "reboot now",
        "mkfs.ext4 /dev/sda1",
        "dd if=/dev/zero of=/dev/sda",
        "rm -rf /",
        "rm -rf ~",
        "printenv",
        "GetEnvironmentVariables",
        "cat .env",
        "get-content .env",
    ],
)
def test_cross_os_command_denylist(bad_cmd: str) -> None:
    with pytest.raises(BridgerError) as exc:
        validate_command(bad_cmd)
    assert exc.value.code == "command_blocked"


def test_safe_commands_and_git_ref() -> None:
    validate_command("pytest -q")
    validate_command("git status -s")
    assert validate_git_ref("HEAD~1") == "HEAD~1"
    with pytest.raises(BridgerError):
        validate_git_ref("--exec=evil")


def test_secret_scrubber_and_audit_log(tmp_path: Path) -> None:
    fake_pat = "ghp_" + "a" * 24
    raw = f"api_key=supersecretvalue12345 and {fake_pat}"
    cleaned = scrub_secrets(raw)
    assert "supersecretvalue12345" not in cleaned
    assert fake_pat not in cleaned
    assert "[redacted]" in cleaned

    audit_file = tmp_path / "audit.jsonl"
    logger = AuditLogger(audit_file)
    logger.record(tool="bridger_tree", workspace="demo", profile="dev", ok=True, duration_ms=12.34)
    lines = audit_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["tool"] == "bridger_tree"
    assert entry["ok"] is True