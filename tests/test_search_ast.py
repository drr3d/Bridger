"""Tests for search, Python AST symbols, JS/TS/Go regex symbols, and whole-word references."""
from __future__ import annotations

from pathlib import Path

from bridger.config import Workspace
from bridger.tools_search import tool_references, tool_search, tool_symbols


def test_python_ast_and_ts_symbols_and_references(tmp_path: Path) -> None:
    ws = Workspace(name="demo", root=tmp_path.resolve())
    (tmp_path / "calc.py").write_text(
        "import math\n"
        "from pathlib import Path\n\n"
        "class Engine:\n"
        "    async def compute(self, x: int) -> int:\n"
        "        return helper_fn(x)\n\n"
        "def helper_fn(val: int) -> int:\n"
        "    return val * 2\n",
        encoding="utf-8",
    )
    (tmp_path / "app.ts").write_text(
        "import { foo } from './lib';\n"
        "export interface User { id: string }\n"
        "export class Service {}\n"
        "export const runTask = async (id: string) => foo(id);\n",
        encoding="utf-8",
    )
    (tmp_path / "other.py").write_text("helper_fn_extra = 1\nx = helper_fn(5)\n", encoding="utf-8")

    py_sym = tool_symbols([ws], path="calc.py")
    assert py_sym["parser"] == "python-ast"
    names = [(s["kind"], s["name"], s["parent"]) for s in py_sym["symbols"]]
    assert ("class", "Engine", None) in names
    assert ("method", "compute", "Engine") in names
    assert ("function", "helper_fn", None) in names
    assert any("math" in imp for imp in py_sym["imports"])

    ts_sym = tool_symbols([ws], path="app.ts")
    ts_names = [(s["kind"], s["name"]) for s in ts_sym["symbols"]]
    assert ("interface", "User") in ts_names
    assert ("class", "Service") in ts_names
    assert ("function", "runTask") in ts_names

    refs = tool_references([ws], symbol="helper_fn")
    assert refs["count"] == 3
    assert all("helper_fn_extra" not in m["text"] for m in refs["matches"])

    srch = tool_search([ws], pattern="compute", glob="*.py")
    assert srch["count"] == 1 and srch["matches"][0]["path"] == "calc.py"