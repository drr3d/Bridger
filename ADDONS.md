# Bridger External Addons Guide

Bridger's core server stays lean and language/tool-agnostic. Domain-specific integrations—such as game engines (Godot, Unity, Blender), hardware bridges, or custom local workflows—belong in **external addons** rather than inside core `bridger/`.

---

## Architecture & Security Model

1. **Zero Core Bloat:** Addons live in standalone folders (either inside this repository's `addons/` directory for community examples, or in any external folder on your machine).
2. **Human-in-the-Loop (HITL) Approval:** An AI client in chat can *request* to install, enable, disable, configure, or remove an addon (`bridger_addon_request`), but **no addon code is ever executed or modified until you explicitly click Approve** on the loopback-only Local Control UI (`http://127.0.0.1:3300/ui`).
3. **Instant Hot-Reload (No Restart Needed):** MCP clients cache `tools/list` at connection time. Bridger exposes 3 generic addon tools (`bridger_addon_list`, `bridger_addon_request`, `bridger_addon_call`). The moment you approve or edit an addon on `/ui`—or edit `addon.py` on disk—it is immediately callable without restarting Bridger or reconnecting your MCP client.
4. **Loopback-Only Management API:** `/ui` and `/api/addons/*` strictly reject non-loopback requests (`403 Forbidden`).
5. **User-Scoped Persistence:** Installed addon paths, enabled flags, and per-addon configs are stored in `%LOCALAPPDATA%\Bridger\config.json` (Windows) or `~/.config/bridger/config.json` (macOS/Linux) under `"addons"`.

---

## Addon Folder Structure

Every Bridger addon is a folder containing at least two files:

```text
my-addon/
├── addon.json      # Required manifest
├── addon.py        # Required Python entry point (or custom "entry" path inside folder)
└── README.md       # Recommended setup & usage guide
```

### 1. `addon.json` Manifest Schema

```json
{
  "id": "my-addon",
  "name": "My Custom Addon",
  "version": "1.0.0",
  "description": "Short summary of what this addon does.",
  "entry": "addon.py",
  "author": "Your Name",
  "permissions": ["loopback_tcp"],
  "default_config": {
    "host": "127.0.0.1",
    "port": 9000
  }
}
```

| Field | Required | Rules |
|---|---|---|
| `id` | Yes | 2–49 chars matching `^[a-z][a-z0-9_-]{1,48}$` |
| `name` | No | Human-readable display name (defaults to `id`) |
| `version` | No | Semver string (defaults to `"0.1.0"`) |
| `description` | No | Shown in `/ui` and `bridger_addon_list` |
| `entry` | No | Relative path to Python entry file inside the addon folder (defaults to `"addon.py"`; path traversal outside the folder is blocked) |
| `permissions` | No | Informative list of capabilities shown during HITL review (e.g. `["loopback_tcp", "launch_editor"]`) |
| `default_config` | No | JSON object of default settings merged with user overrides in `config.json` |

### 2. `addon.py` Contract

Your entry module must define a callable `handle(action, args, config, context)` and should declare an `ACTIONS` dictionary so AI clients can discover available actions via `bridger_addon_list`:

```python
"""Minimal Bridger addon example."""
from __future__ import annotations
from typing import Any, Dict

ACTIONS: Dict[str, Dict[str, Any]] = {
    "ping": {
        "description": "Return a pong response with the configured greeting.",
        "params": {"name": "string (optional)"},
    },
}


def handle(
    action: str,
    args: Dict[str, Any],
    config: Dict[str, Any],
    context: Dict[str, Any],
) -> Any:
    """Dispatch an addon action. Return any JSON-serializable value."""
    if action == "ping":
        who = str(args.get("name") or "world")
        return {
            "pong": f"hello, {who}",
            "addon_id": context["addon_id"],
            "workspaces": [w["name"] for w in context["workspaces"]],
        }
    raise ValueError(f"Unknown action: {action!r}")
```

**Arguments passed to `handle(...)`:**
- `action`: string action name requested by the caller.
- `args`: dictionary of caller-supplied arguments.
- `config`: effective config (`default_config` merged with user overrides).
- `context`: dictionary containing:
  - `addon_id`: string ID of this addon.
  - `addon_dir`: absolute path to the addon directory.
  - `workspaces`: list of currently authorized workspaces (`[{"name": ..., "path": ...}]`).

**Auto-Reload on File Edit:** Bridger caches the loaded module keyed by `entry` file `mtime_ns`. Editing `addon.py` automatically reloads it on the next call.

---

## Managing Addons

### Via Local Control UI (`http://127.0.0.1:3300/ui`)
- **Install Local Addon:** Paste the folder path containing `addon.json` and click **Install Addon**.
- **Approve / Reject Chat Requests:** Review any pending HITL requests sent from chat (shows action, addon ID, folder path, and reason).
- **Enable / Disable / Config / Remove:** Toggle addons on/off, edit their JSON config inline, or uninstall them—all persisted to `config.json` immediately.

### Via Chat (MCP Tools)
| Tool | Profile | Purpose |
|---|---|---|
| `bridger_addon_list` | `readonly`, `dev`, `full` | List installed addons, enabled status, config, pending HITL requests, and each enabled addon's `ACTIONS` schema. |
| `bridger_addon_request` | `dev`, `full` | Queue an `install`, `enable`, `disable`, `configure`, or `remove` request for user approval on `/ui`. |
| `bridger_addon_call` | `dev`, `full` | Call `action` on an enabled addon with `args` (audited in `audit.jsonl`). |

---

## Bundled Community Addon: `addons/godot-bridge`

This repository includes a reference community addon at [`addons/godot-bridge/`](addons/godot-bridge/README.md) that connects Bridger to a running **Godot 4.x Editor** (verified on Godot 4.8) via the local TCP bridge from [`letsagents/godot-mcp`](https://github.com/letsagents/godot-mcp) (`127.0.0.1:6510`):

- **No separate Node.js MCP server required:** Speaks newline-delimited JSON directly over loopback TCP to `addons/godot-mcp/mcp_bridge.gd` inside Godot.
- **Covers all 40+ Godot MCP Bridge tools:** Direct shortcuts (`status`, `reload_scene`, `play_scene`, `stop_scene`, `ping_game`, `get_scene_tree`, `inspect_node`, `set_node_property`, `call_node_method`, `get_runtime_errors`, `get_console_output`, `screenshot`, `simulate_input`, `eval`, `list_assets`) plus a generic `call` forwarder and `launch_editor`.
- **Loopback-safe by default:** Blocks non-loopback hosts unless `allow_remote: true` is explicitly set in config.

See [`addons/godot-bridge/README.md`](addons/godot-bridge/README.md) for setup instructions.

---

## Testing Your Addon

Run the Bridger test suite (including `tests/test_addons.py`):

```sh
pytest tests/test_addons.py
```

When contributing a community addon:
1. Keep dependencies to Python's standard library whenever possible (or clearly document any optional packages in your addon's `README.md`).
2. Bind or connect only to loopback (`127.0.0.1` / `localhost`) by default.
3. Never store secrets or tokens inside `addon.json` or committed files.
4. Provide a clean `ACTIONS` schema so LLMs can self-discover parameters via `bridger_addon_list`.
