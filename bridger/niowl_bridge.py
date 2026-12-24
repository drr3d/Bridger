"""Optional NiOwl memory bridge: mounts NiOwl's 7 memory tools onto Bridger when --niowl-dir is provided."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional, Sequence, Tuple

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from .config import BridgerError

MEMORY_TOOL_NAMES: Tuple[str, ...] = (
    "niowl_status",
    "niowl_search",
    "niowl_get",
    "niowl_ask",
    "niowl_save",
    "niowl_delete",
    "niowl_page",
)

SourceKind = Literal["all", "saved", "kb", "memory", "local"]
AskMode = Literal["sources", "assistant"]


def _resolve_niowl_mcp_dir(niowl_dir: Path) -> Path:
    base = niowl_dir.expanduser().resolve()
    candidates = (
        base / "niowl" / "mcp",
        base / "mcp",
        base,
    )
    for cand in candidates:
        if (cand / "niowl_lib" / "tools.py").is_file():
            return cand
    raise BridgerError(
        "niowl_not_found",
        f"Could not locate niowl_lib/tools.py under {niowl_dir}. Pass the path to your NiOwl repository or plugin folder.",
        404,
    )


class NiOwlBridge:
    """Thin adapter delegating NiOwl memory tools directly to niowl_lib.tools.run_tool."""

    def __init__(self, niowl_dir: Path, *, client_name: str = "other", url: str = "") -> None:
        mcp_dir = _resolve_niowl_mcp_dir(niowl_dir)
        if str(mcp_dir) not in sys.path:
            sys.path.insert(0, str(mcp_dir))

        from niowl_lib.client import Client
        from niowl_lib.config import CLIENTS, PLUGIN_ROOT, config_path
        from niowl_lib.store import LocalStore
        from niowl_lib.tools import INSTRUCTIONS, TOOLS, run_tool

        self._run_tool = run_tool
        self._plugin_root = PLUGIN_ROOT
        self._base_instructions = str(INSTRUCTIONS).strip()
        self._tool_defs = {str(t.get("name") or ""): dict(t) for t in TOOLS if isinstance(t, dict)}
        self.client_name = client_name if client_name in CLIENTS else "other"
        self.client = Client(self.client_name, url)
        self.store = LocalStore()
        self._tokens_path = config_path()

    def build_instructions(self) -> str:
        parts: List[str] = [self._base_instructions]
        rules_file = self._plugin_root / "rules" / "AGENTS.md"
        try:
            rules = rules_file.read_text(encoding="utf-8").strip()
            if rules:
                parts.append(rules)
        except OSError:
            pass
        parts.append(
            "Shared NiOwl memory notes (via Bridger):\n"
            f"- Local notes in `niowl.db` are shared across all NiOwl clients for this OS user (`--niowl-client={self.client_name}`).\n"
            "- When calling `niowl_save`, always pass `project` explicitly with the active repository name.\n"
            "- Always present a proposed note to the user and ask for confirmation before calling `niowl_save`."
        )
        return "\n\n".join(p for p in parts if p)

    def status_summary(self) -> Dict[str, Any]:
        counts = self.store.counts()
        return {
            "client": self.client.client,
            "db_path": str(self.store.path),
            "tokens_path": str(self._tokens_path),
            "notes_total": counts.get("total", 0),
            "notes_waiting": counts.get("waiting", 0),
            "nirina_paired": bool(self.client.token()),
        }

    def run(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> CallToolResult:
        cleaned = {k: v for k, v in (args or {}).items() if v is not None}
        try:
            text, is_err = self._run_tool(self.client, tool_name, cleaned, self.store)
        except Exception as exc:
            text = f"NiOwl internal error ({type(exc).__name__}): {exc}"
            is_err = True
        return CallToolResult(content=[TextContent(type="text", text=str(text))], isError=bool(is_err))

    def tool_meta(self, name: str) -> Tuple[str, str, ToolAnnotations]:
        d = self._tool_defs.get(name) or {"name": name, "title": name, "description": ""}
        ann = d.get("annotations") if isinstance(d.get("annotations"), dict) else {}
        return (
            str(d.get("title") or name),
            str(d.get("description") or ""),
            ToolAnnotations(
                title=str(d.get("title") or name),
                readOnlyHint=bool(ann.get("readOnlyHint", False)),
                destructiveHint=bool(ann.get("destructiveHint", False)),
                idempotentHint=bool(ann.get("idempotentHint", False)),
                openWorldHint=bool(ann.get("openWorldHint", False)),
            ),
        )


def register_niowl_tools(mcp: Any, bridge: NiOwlBridge) -> Sequence[str]:
    """Register NiOwl's 7 memory tools onto an MCPServer instance."""
    t_title, t_desc, t_ann = bridge.tool_meta("niowl_status")

    @mcp.tool(name="niowl_status", title=t_title, description=t_desc, annotations=t_ann, structured_output=False)
    def niowl_status() -> CallToolResult:
        return bridge.run("niowl_status", {})

    t_title, t_desc, t_ann = bridge.tool_meta("niowl_search")

    @mcp.tool(name="niowl_search", title=t_title, description=t_desc, annotations=t_ann, structured_output=False)
    def niowl_search(
        query: Annotated[str, Field(description="Words, names, error text. Empty = newest notes.")] = "",
        source: Annotated[SourceKind, Field(description="local = only notes on this PC.")] = "all",
        limit: Annotated[Optional[int], Field(ge=1, le=20, description="Maximum number of hits (1-20).")] = None,
    ) -> CallToolResult:
        return bridge.run("niowl_search", {"query": query, "source": source, "limit": limit})

    t_title, t_desc, t_ann = bridge.tool_meta("niowl_get")

    @mcp.tool(name="niowl_get", title=t_title, description=t_desc, annotations=t_ann, structured_output=False)
    def niowl_get(
        id: Annotated[str, Field(description="Hit id returned by niowl_search or niowl_ask.")] ,
        offset: Annotated[int, Field(ge=0, description="Character offset for paging long notes.")] = 0,
    ) -> CallToolResult:
        return bridge.run("niowl_get", {"id": id, "offset": offset})

    t_title, t_desc, t_ann = bridge.tool_meta("niowl_ask")

    @mcp.tool(name="niowl_ask", title=t_title, description=t_desc, annotations=t_ann, structured_output=False)
    def niowl_ask(
        question: Annotated[str, Field(description="Question to gather numbered sources for.")],
        source: Annotated[SourceKind, Field(description="Source scope: all, saved, kb, memory, or local.")] = "all",
        limit: Annotated[Optional[int], Field(ge=1, le=12, description="Maximum number of sources (1-12).")] = None,
        mode: Annotated[AskMode, Field(description="sources = return numbered sources; assistant = NIRINA assistant answer.")] = "sources",
    ) -> CallToolResult:
        return bridge.run("niowl_ask", {"question": question, "source": source, "limit": limit, "mode": mode})

    t_title, t_desc, t_ann = bridge.tool_meta("niowl_save")
    save_desc = t_desc + " Always pass `project` explicitly with the active repository or project name."

    @mcp.tool(name="niowl_save", title=t_title, description=save_desc, annotations=t_ann, structured_output=False)
    def niowl_save(
        title: Annotated[str, Field(description="Short, specific title.")] = "",
        body: Annotated[str, Field(description="Markdown: problem, finding, evidence, how to verify.")] = "",
        artifact_url: Annotated[str, Field(description="Link of a published artifact (e.g. https://...).")] = "",
        file: Annotated[str, Field(description="Absolute path of the local artifact source file.")] = "",
        sources: Annotated[Optional[List[str]], Field(description="file:line, commit, URL, or note id.")] = None,
        tags: Annotated[Optional[List[str]], Field(description="2-5 short lowercase tags.")] = None,
        project: Annotated[str, Field(description="Active repository or project name.")] = "",
    ) -> CallToolResult:
        return bridge.run(
            "niowl_save",
            {
                "title": title,
                "body": body,
                "artifact_url": artifact_url,
                "file": file,
                "sources": sources,
                "tags": tags,
                "project": project,
            },
        )

    t_title, t_desc, t_ann = bridge.tool_meta("niowl_delete")

    @mcp.tool(name="niowl_delete", title=t_title, description=t_desc, annotations=t_ann, structured_output=False)
    def niowl_delete(
        id: Annotated[str, Field(description='Note id to delete (local ids start with "loc.").')],
    ) -> CallToolResult:
        return bridge.run("niowl_delete", {"id": id})

    t_title, t_desc, t_ann = bridge.tool_meta("niowl_page")

    @mcp.tool(name="niowl_page", title=t_title, description=t_desc, annotations=t_ann, structured_output=False)
    def niowl_page() -> CallToolResult:
        return bridge.run("niowl_page", {})

    return MEMORY_TOOL_NAMES