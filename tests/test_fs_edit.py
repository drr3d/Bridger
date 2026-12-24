"""Tests for filesystem batch reads, SHA-256 locks, multi-edit dry-run, and atomic unified diff patching."""
from __future__ import annotations

from pathlib import Path

import pytest

from bridger.config import BridgerError, Workspace
from bridger.tools_edit import tool_apply_patch, tool_edit_file
from bridger.tools_fs import tool_file_ops, tool_read_files, tool_tree, tool_write_file


def test_batch_read_sha256_and_binary_png(tmp_path: Path) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    w_res = tool_write_file([ws], path="src/hello.py", content="a = 1\nb = 2\nc = 3\n")
    sha = w_res["sha256"]

    # Minimal PNG header (16x24)
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (16).to_bytes(4, "big") + (24).to_bytes(4, "big") + b"\x00" * 16
    (tmp_path / "icon.png").write_bytes(png_bytes)

    batch = tool_read_files(
        [ws],
        files=[
            {"path": "src/hello.py", "start_line": 2, "end_line": 3},
            {"path": "icon.png"},
            {"path": "missing.txt"},
        ],
    )
    assert batch["count"] == 3
    f0, f1, f2 = batch["files"]
    assert f0["ok"] is True and f0["sha256"] == sha and "2: b = 2" in f0["content"]
    assert f1["ok"] is True and f1["binary"] is True and f1["image"] == {"format": "png", "width": 16, "height": 24}
    assert f2["ok"] is False and f2["code"] == "file_not_found"

    # Optimistic lock conflict on stale SHA-256
    with pytest.raises(BridgerError) as exc:
        tool_write_file([ws], path="src/hello.py", content="x = 9\n", overwrite=True, expected_sha256="0" * 64)
    assert exc.value.code == "hash_mismatch"

    # Succeeds with matching SHA-256
    updated = tool_write_file([ws], path="src/hello.py", content="x = 9\n", overwrite=True, expected_sha256=sha)
    assert updated["sha256"] != sha


def test_tree_and_file_ops(tmp_path: Path) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    (tmp_path / ".bridgerignore").write_text("ignored_dir/\n*.bak\n", encoding="utf-8")
    (tmp_path / "ignored_dir").mkdir()
    (tmp_path / "ignored_dir" / "a.py").write_text("x=1\n", encoding="utf-8")
    (tmp_path / "keep.py").write_text("y=2\n", encoding="utf-8")
    (tmp_path / "skip.bak").write_text("old\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=123\n", encoding="utf-8")

    tr = tool_tree([ws])
    paths = [it["path"] for it in tr["items"]]
    assert "keep.py" in paths
    assert ".env" not in paths
    assert "skip.bak" not in paths
    assert all("ignored_dir" not in p for p in paths)

    tool_file_ops([ws], action="copy", path="keep.py", destination="sub/copied.py")
    assert (tmp_path / "sub" / "copied.py").read_text(encoding="utf-8") == "y=2\n"
    tool_file_ops([ws], action="move", path="sub/copied.py", destination="sub/moved.py")
    assert (tmp_path / "sub" / "moved.py").is_file()
    with pytest.raises(BridgerError) as exc_dir:
        tool_file_ops([ws], action="delete", path="sub")
    assert exc_dir.value.code == "directory_delete_blocked"
    tool_file_ops([ws], action="delete", path="sub/moved.py")
    assert not (tmp_path / "sub" / "moved.py").exists()


def test_edit_file_dry_run_and_apply_patch_atomic(tmp_path: Path) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    (tmp_path / "a.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")

    dry = tool_edit_file([ws], path="a.txt", target="line2", replacement="LINE_TWO", dry_run=True)
    assert dry["dry_run"] is True and "+LINE_TWO" in dry["diff"]
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "line1\nline2\nline3\n"

    # Broken multi-file patch must NOT modify a.txt when b.txt fails (all-or-nothing)
    bad_patch = (
        "--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,3 @@\n line1\n-line2\n+CHANGED\n line3\n"
        "--- a/b.txt\n+++ b/b.txt\n@@ -1,3 +1,3 @@\n alpha\n-NONEXISTENT\n+BETA\n gamma\n"
    )
    with pytest.raises(BridgerError) as exc:
        tool_apply_patch([ws], patch=bad_patch)
    assert exc.value.code == "patch_conflict"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "line1\nline2\nline3\n"

    # Valid multi-file patch (modify a.txt + create c.txt)
    good_patch = (
        "--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,3 @@\n line1\n-line2\n+PATCHED\n line3\n"
        "--- /dev/null\n+++ b/c.txt\n@@ -0,0 +1,2 @@\n+hello\n+world\n"
    )
    res = tool_apply_patch([ws], patch=good_patch)
    assert res["files_changed"] == 2
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "line1\nPATCHED\nline3\n"
    assert (tmp_path / "c.txt").read_text(encoding="utf-8") == "hello\nworld\n"