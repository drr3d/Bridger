# Godot MCP Bridge Addon for Bridger (`godot-bridge`)

Connects **Bridger** to a running **Godot 4.x Editor** (tested on Godot 4.8) using the local TCP bridge from [`letsagents/godot-mcp`](https://github.com/letsagents/godot-mcp) (`127.0.0.1:6510`), without running a separate Node.js MCP server.

## Prerequisites
1. Install the **`Godot MCP Bridge`** plugin (`addons/godot-mcp/`) into your Godot project and enable it under **Project → Project Settings → Plugins**.
2. Open your project in the Godot Editor (the plugin listens on `127.0.0.1:6510` by default).

## Install in Bridger

### Option A — Local UI (`http://127.0.0.1:3300/ui`)
1. Open `http://127.0.0.1:3300/ui` in your browser.
2. Under **Addons → Install Local Addon**, enter the full path to this folder (e.g. `<bridger-repo>/addons/godot-bridge`) and click **Install**.
3. *(Optional)* Click **Config** to set `godot_exe` (path to `Godot_v4.8-stable_win64.exe`) or change `port` if your project uses a custom `bridge_port`.

### Option B — From Chat (HITL Approval)
Ask your AI assistant to request installing this addon:
- `bridger_addon_request(action="install", path="<path-to>/addons/godot-bridge", reason="Enable Godot 4.x live bridge")`
- Click **Approve** on `http://127.0.0.1:3300/ui`. The addon hot-reloads immediately without restarting Bridger.

## Example Calls (`bridger_addon_call`)
- Check connection & tools: `bridger_addon_call(addon="godot-bridge", action="status")`
- Open/reload a scene: `bridger_addon_call(addon="godot-bridge", action="reload_scene", args={"path": "res://scenes/main.tscn"})`
- Play / stop game: `bridger_addon_call(addon="godot-bridge", action="play_scene")` / `stop_scene`
- Live scene tree & errors: `get_scene_tree`, `get_runtime_errors`, `screenshot`, `simulate_input`
- Any other bridge tool: `bridger_addon_call(addon="godot-bridge", action="call", args={"tool": "<bridge_tool>", "args": {...}})`
- Launch Godot Editor: `bridger_addon_call(addon="godot-bridge", action="launch_editor", args={"project_path": "C:\\path\\to\\project"})`
