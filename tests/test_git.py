"""Tests for local Git workflow (inspect + write), secret staging guard, branches, and stashes."""
from __future__ import annotations

from pathlib import Path

import pytest

from bridger.config import BridgerError, Workspace
from bridger.tools_git import run_git, tool_git_inspect, tool_git_write


def _init_repo(repo: Path) -> None:
    assert run_git(["init"], repo).returncode == 0
    assert run_git(["config", "user.name", "Bridger Test"], repo).returncode == 0
    assert run_git(["config", "user.email", "test@bridger.local"], repo).returncode == 0


def test_git_inspect_commit_branch_stash_and_secret_block(tmp_path: Path) -> None:
    _init_repo(tmp_path)
    ws = Workspace(name="demo", root=tmp_path.resolve())

    (tmp_path / "main.py").write_text("print('v1')\n", encoding="utf-8")
    cm1 = tool_git_write([ws], action="commit", files=["main.py"], commit_message="init: add main script")
    assert cm1["commit"]

    st = tool_git_inspect([ws], action="status")
    assert st["git"]["is_git_repo"] is True
    assert st["git"]["dirty_count"] == 0

    # Secret file must be rejected and auto-unstaged
    (tmp_path / ".env").write_text("TOKEN=secret123456\n", encoding="utf-8")
    with pytest.raises(BridgerError) as exc:
        tool_git_write([ws], action="stage")
    assert exc.value.code == "secret_staged"
    (tmp_path / ".env").unlink()

    # Branch create + edit + diff + stash + pop + commit + blame + show
    br = tool_git_write([ws], action="branch_create", branch_name="feat/demo")
    assert br["branch"] == "feat/demo"
    (tmp_path / "main.py").write_text("print('v2')\n", encoding="utf-8")
    diff = tool_git_inspect([ws], action="diff")
    assert "+print('v2')" in diff["diff"]

    tool_git_write([ws], action="stash_save", commit_message="wip v2")
    stashes = tool_git_inspect([ws], action="stashes")
    assert len(stashes["stashes"]) == 1
    tool_git_write([ws], action="stash_pop")

    cm2 = tool_git_write([ws], action="commit", commit_message="feat: update to v2")
    assert cm2["commit"] != cm1["commit"]
    blame = tool_git_inspect([ws], action="blame", path="main.py")
    assert "Bridger Test" in blame["blame"]
    shown = tool_git_inspect([ws], action="show", commit_ref="HEAD")
    assert "feat: update to v2" in shown["content"]