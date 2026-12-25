<p align="center">
  <img src="assets/logo.png" alt="Bridger Logo" width="128" />
</p>

<h1 align="center">Bridger</h1>

**Open-source, LLM-agnostic coding MCP server** that bridges desktop and remote AI apps (such as Gemini Desktop, Claude Desktop, and any Streamable HTTP or `stdio` MCP host) to your local coding workspaces.

Bridger gives desktop LLM UIs real local engineering capabilities—batch file reads, SHA-256 optimistic locking, atomic multi-file unified diff patching, AST symbol navigation, full local Git workflows, cross-OS terminal & background process control, loopback HTTP probing, and a **localhost-only Web UI (`/ui`) with Human-in-the-Loop (HITL) folder approval**—with strict security guardrails baked in.

```text
  Desktop / Remote AI Client (Streamable HTTP or stdio)
                         │
            HTTPS (Tailscale Funnel / Cloudflare Tunnel / localhost)
                         │
                 ┌───────▼────────┐
                 │  TokenGateASGI │  (/mcp/<token> or Bearer token)
                 └───────┬────────┘
                         │
          ┌──────────────▼──────────────┐
          │   Bridger MCP Server (18)   │  --profile readonly | dev | full
          │  FS · Edit/Patch · Search   │
          │  AST · Git · Cross-OS Exec  │   ◄── Localhost-only Web UI (/ui)
          │  Process Mgr · HTTP Probe   │       Hot-reload & HITL approval
          │  HITL Workspace Requests    │
          └──────┬───────────────┬──────┘
                 │               │ (optional, opt-in: --niowl-dir)
                 ▼               ▼
       Authorized Local     Shared NiOwl
       Workspaces + Git     Memory (niowl.db)
```

---

## Key Features

- **Code directly from Desktop AI apps:** Combine visual debugging (screenshots, UI reviews, architecture discussions) with real local edits, test runs, and local Git commits—not just remote repository snapshots.
- **Built for heavy coders:** Batch-read up to 15 files in a single round-trip, inspect Python AST / multi-language symbol outlines before loading full files, and apply multi-file unified diffs atomically all-or-nothing.
- **One-step first-run launchers:** `scripts/start.ps1` (Windows) and `scripts/start.sh` (macOS/Linux) automatically detect a compatible Python 3.10+ interpreter (skipping Windows Store stubs and MSYS2/MinGW Python on Windows), create `.venv`, install `requirements.txt`, and start the server.
- **Local Control UI (`/ui`) & HITL Folder Approval:** Add or remove authorized project folders at runtime from `http://127.0.0.1:3300/ui` with instant hot-reload and automatic persistence to `config.json`. You can also ask the AI in chat to request a folder (`bridger_workspace_request`), which stays queued until you click **Approve** locally.
- **Cross-OS terminal & process control:** First-class support for Windows (`powershell`, `pwsh`, `cmd`, Git Bash), macOS (`zsh`, `bash`), and Linux (`bash`, `zsh`, `sh`), including interactive `stdin`, `SIGINT`/`SIGTERM`, optional POSIX PTY, and clean process-tree cleanup (no zombie dev servers).
- **Security profiles out of the box:** Switch between `--profile readonly` (9 tools), `--profile dev` (18 tools, default), and `--profile full` (21 tools, + background processes & persistent shells).
- **Modular External Addons (HITL + Hot-Reload):** Extend Bridger without bloating core via external addon folders (`addon.json` + `addon.py`), managed through both `/ui` and chat (`bridger_addon_list`, `bridger_addon_request`, `bridger_addon_call`). See **[ADDONS.md](ADDONS.md)** and the bundled **[Godot MCP Bridge addon](addons/godot-bridge/README.md)**.
- **Optional shared memory with NiOwl (opt-in):** Bridger runs **100% standalone (18 core tools)** by default. Pass `--niowl-dir` to mount the 7 memory tools from [NiOwl](https://github.com/drr3d/NiOwl) (25 tools total) so your Desktop AI and CLI coding agents share the same local `niowl.db` notes.

---

## Prerequisites

- **Python 3.10–3.13** *(recommended)*:
  - **Windows:** Install official Windows Python from [python.org](https://www.python.org/downloads/) (check **"Add python.exe to PATH"**) or use `uv`-managed Windows CPython. Avoid Microsoft Store stubs (`WindowsApps\python.exe`) and MSYS2/MinGW Python—they create Unix-style `.venv/bin` layouts and often fail to install binary wheels on Windows.
  - **macOS / Linux:** Python 3.10+ with the `venv` module (`sudo apt install python3-venv` on Debian/Ubuntu if needed).
- **Git** *(optional—required for Git tools, or download the repository as a ZIP archive)*.
- **HTTPS tunnel** *(only required when connecting from remote/cloud-backed MCP clients such as Gemini Desktop)*:
  - **[Tailscale](https://tailscale.com/)** with **MagicDNS** and **Tailscale Funnel** enabled in your Tailscale admin console *(recommended for a permanent HTTPS URL across restarts)*, **or**
  - **[`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)** *(zero-account Cloudflare Quick Tunnel for temporary HTTPS URLs)*.
- **`ripgrep` (`rg`)** *(optional—`bridger_search` uses `rg` automatically if installed, and falls back to pure Python otherwise)*.

---

## Installation (Fresh Setup)

### Step 1: Get Bridger

Either clone the repository with Git:

```sh
git clone https://github.com/drr3d/Bridger.git
cd Bridger
```

Or click **Code → Download ZIP** on GitHub, extract the archive, and open a terminal inside the extracted `Bridger-main` folder.

### Step 2: Setup & Launch

#### Option A — One-Step Auto-Setup (Recommended)

You can run the launcher script directly after cloning or extracting the ZIP. On first run, it automatically finds a compatible Python 3.10+ (preferring native Windows CPython on Windows), creates `.venv`, installs `requirements.txt`, and launches Bridger:

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 `
  --dir (Get-Location).Path `
  --profile full `
  --tunnel tailscale `
  --ts-path /bridger
```

**macOS / Linux:**
```sh
sh scripts/start.sh \
  --dir "$(pwd)" \
  --profile full \
  --tunnel tailscale \
  --ts-path /bridger
```

*(Set `BRIDGER_NO_AUTO_SETUP=1` if you want to disable automatic `.venv` creation / `pip install`.)*

#### Option B — Manual Virtual Environment Setup

If you prefer to create `.venv` yourself before running the launcher:

**Windows (PowerShell):**
```powershell
# Use the Windows Python Launcher (py -3) to avoid MSYS2 or Windows Store stubs
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```
*(Calling `.\.venv\Scripts\python.exe` directly avoids PowerShell Execution Policy errors on `Activate.ps1`.)*

**macOS / Linux:**
```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

**Optional: Editable install (`bridger` CLI command + `pytest` dev dependencies):**
```sh
# Windows: .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
# macOS/Linux: .venv/bin/python -m pip install -e ".[dev]"
```

---

## Quick Start & Usage

### 1. Start the Bridger Server

#### Option A — Streamable HTTP with Tailscale Funnel (Recommended for Gemini Desktop)

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 `
  --dir C:\path\to\your\project `
  --profile full `
  --tunnel tailscale `
  --ts-path /bridger
```

**macOS / Linux:**
```sh
sh scripts/start.sh \
  --dir /path/to/your/project \
  --profile full \
  --tunnel tailscale \
  --ts-path /bridger
```

#### Option B — Streamable HTTP with Cloudflare Quick Tunnel (No Tailscale Needed)

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 `
  --dir C:\path\to\your\project `
  --profile dev `
  --tunnel cloudflared
```

**macOS / Linux:**
```sh
sh scripts/start.sh \
  --dir /path/to/your/project \
  --profile dev \
  --tunnel cloudflared
```

#### Option C — Local Loopback Only (No Public Tunnel)

```powershell
# Windows
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 --dir C:\path\to\your\project
```

```sh
# macOS / Linux
sh scripts/start.sh --dir /path/to/your/project
```

You can also pass multiple initial workspaces with `--extra` (repeatable):

```sh
sh scripts/start.sh --dir /path/to/project-a --extra /path/to/project-b --profile full
```

On first launch, Bridger automatically generates a 192-bit access token, saves it outside your repo (`%LOCALAPPDATA%\Bridger\config.json` on Windows or `~/.config/bridger/config.json` on macOS/Linux), prints your endpoints, and copies the authenticated MCP URL to your clipboard:

```text
=== Bridger v0.2.0 ===
  Workspace : project -> /path/to/your/project
  Profile   : full (18 tools)
  Config    : ~/.config/bridger/config.json
  Tunnel    : Tailscale Funnel active: /bridger -> http://127.0.0.1:3300
  MCP URL   : https://<your-host>/bridger/mcp/<token>  [copied to clipboard]
  Bearer    : POST /mcp with header "Authorization: Bearer <token>" is also supported.
  Health    : /healthz
  Local UI  : http://127.0.0.1:3300/ui (loopback only)
```

---

### 2. Connect Your AI Client

#### Gemini Desktop (or any Streamable HTTP MCP Client)

1. Start Bridger with `--tunnel tailscale` or `--tunnel cloudflared` and keep the terminal open during your session.
2. In Gemini Desktop, open **Connectors → + Custom** (or **Developer Mode → Connect to an MCP server**).
3. Paste the **MCP URL** printed by Bridger (`https://<your-host>/bridger/mcp/<token>`).
4. Under **Additional settings**, select **None** (the secret token is already in the URL path) and click **Connect**.
5. Verify the available actions list shows **18 `bridger_*` tools** for `--profile full` *(or 25 if you enabled `--niowl-dir` — see the NiOwl section below)*.
6. For MCP clients that support custom HTTP headers, `POST https://<your-host>/bridger/mcp` with `Authorization: Bearer <token>` is also supported.

> **Reuse across restarts:** Your generated token and approved workspaces are persisted in `config.json`. When you restart Bridger later with Tailscale Funnel, your MCP URL stays the same—you do not need to recreate the connector.

#### Claude Desktop / IDE / CLI MCP Hosts (`stdio` Mode)

No tunnel or HTTP port is needed for local `stdio` MCP hosts. After creating `.venv` and installing `requirements.txt`, add Bridger to your MCP client configuration:

```json
{
  "mcpServers": {
    "bridger": {
      "command": "/path/to/Bridger/.venv/bin/python",
      "args": [
        "-m", "bridger",
        "--mode", "stdio",
        "--dir", "/path/to/your/project",
        "--profile", "dev"
      ]
    }
  }
}
```

*(On Windows, set `"command"` to `"C:\\path\\to\\Bridger\\.venv\\Scripts\\python.exe"`.)*

---

### 3. Managing Workspaces at Runtime (Local UI `/ui` & Chat HITL)

You do **not** need to edit launch scripts or restart Bridger when switching projects:

1. **Direct via Local Control UI:**
   - Open **`http://127.0.0.1:3300/ui`** in your local browser.
   - Enter any local folder path and an optional label, then click **Add Folder** (or click **Remove** on an existing workspace).
   - Changes **hot-reload immediately** and are saved to `config.json` for future restarts.
2. **From Chat with Human-in-the-Loop (HITL) Approval:**
   - Ask your AI in chat: *"Request access to folder `/path/to/another-repo`."*
   - The AI calls `bridger_workspace_request`, placing the folder in the **Pending Chat Workspace Requests (HITL)** queue without granting access yet.
   - Open **`http://127.0.0.1:3300/ui`** on your machine and click **Approve** (or **Reject**).
   - Once approved, the new workspace is immediately usable in the same chat session—no restart required.

> **Security note:** `/ui` and `/api/workspaces/*` strictly reject all non-loopback clients (`403 Forbidden`), so remote callers over Tailscale Funnel or Cloudflare Tunnel cannot self-approve folders.

---

### 4. Rotating Tokens or Doing a Clean Reset

- **Rotate access token only** (invalidates the old MCP URL while keeping saved workspaces):
  ```sh
  sh scripts/start.sh --reset-token
  ```
- **Start completely fresh** (new token and cleared saved workspace list): stop Bridger and delete `%LOCALAPPDATA%\Bridger\config.json` (Windows) or `~/.config/bridger/config.json` (macOS/Linux), then launch Bridger again.

---

## Security Profiles (`--profile`)

| Profile | Core Tools Enabled | Best For |
|---|---|---|
| `readonly` | **8** inspection tools (`env_info`, `tree`, `read_files`, `search`, `symbols`, `references`, `git_inspect`, `http_probe`) | Code review, architecture Q&A, auditing untrusted prompts |
| `dev` *(default)* | **15** tools (`readonly` + `write_file`, `file_ops`, `edit_file`, `apply_patch`, `git_write`, `run`, `workspace_request`) | Day-to-day coding, refactoring, running tests & linters, local commits |
| `full` | **18** tools (`dev` + `proc_start`, `proc_logs`, `proc_ctl`) | Running dev servers, watchers, REPLs, and persistent interactive shells |

---

## Tool Reference (18 Core Tools)

All core tool names default to the `bridger_` prefix (customizable via `--tool-prefix` if you run multiple instances).

### Inspection & Navigation (`readonly`, `dev`, `full`)

| Tool | Purpose |
|---|---|
| `bridger_env_info` | Workspace inventory, Git branch/dirty counts, nested sub-repos, OS/Python info, available binaries/shells, and optional localhost port checks |
| `bridger_tree` | Depth-bounded directory tree pruning `.git`, `.venv`, `node_modules`, and `.bridgerignore` patterns |
| `bridger_read_files` | Batch-read 1–15 files in one call with line numbers, `sha256` hashes (for optimistic locking), and binary/image dimension detection (PNG/JPEG/GIF/WEBP) |
| `bridger_search` | Fast text/regex search powered by `rg --json` (automatic pure-Python fallback if `rg` is not installed), skipping sensitive files |
| `bridger_symbols` | Structured symbol outline (classes, functions, methods, structs, interfaces, imports) using Python `ast` for `.py` and regex extractors for JS/TS/Go/Rust/Java/C/C++ |
| `bridger_references` | Whole-word (`\b<symbol>\b`) reference lookup across the workspace |
| `bridger_git_inspect` | Read-only Git inspection: `status`, `diff` (working tree, `staged`, or commit ref), `log`, `show`, `blame`, `branches`, `stashes` (supports nested `subdir` repos) |
| `bridger_http_probe` | Send HTTP requests (`GET`/`POST`/`PUT`/`PATCH`/`DELETE`) to local dev servers; restricted to loopback (`127.0.0.1`, `localhost`, `::1`) by default |

### Editing, Local Git, Shell & HITL (`dev`, `full`)

| Tool | Purpose |
|---|---|
| `bridger_write_file` | Atomic file write or append with optional `expected_sha256` conflict detection (`409` if changed on disk) |
| `bridger_file_ops` | Single-target `stat`, `mkdir`, `move`, `copy`, or `delete` (blocks recursive directory deletion) |
| `bridger_edit_file` | Validated single or multi-edit exact replacement with `expected_sha256` lock and `dry_run=True` unified diff preview |
| `bridger_apply_patch` | Apply multi-file unified diffs (`--- a/...`, `+++ b/...`, `@@ ... @@`) atomically **all-or-nothing** (validates every hunk in memory before touching disk) |
| `bridger_git_write` | Local Git workflow: `stage`, `unstage`, `commit` (`amend` optional), `branch_create`, `branch_switch`, `stash_save`, `stash_pop` — **never pushes** and auto-unstages secrets |
| `bridger_run` | Cross-OS shell execution (`auto`, `powershell`, `pwsh`, `cmd`, `bash`, `zsh`, `sh`) with timeout, `.venv` / Homebrew PATH setup, `tail_output`, and secret scrubbing |
| `bridger_workspace_request` | Queue a local folder addition request from chat for Human-in-the-Loop (HITL) approval on the loopback-only `/ui` control page |

### Background Processes & Persistent Terminals (`full`)

| Tool | Purpose |
|---|---|
| `bridger_proc_start` | Launch a dev server, watcher, build job, or interactive shell in the background with a bounded ring buffer (supports `use_pty=True` on Linux/macOS) |
| `bridger_proc_logs` | Non-blocking tail / incremental (`since_line`) log reader |
| `bridger_proc_ctl` | `list`, `status`, `input` (send stdin to prompts/REPLs/shells), `signal` (`SIGINT`/`SIGTERM`), or `stop` (full process-tree cleanup via `taskkill /T /F` or `os.killpg`) |

---

## Optional: Shared Memory with NiOwl (18 → 25 Tools)

Bridger works **100% standalone** with **18 core tools** (in `--profile full`). If you want persistent, offline-capable cross-agent memory shared between your CLI coding agents (Claude Code, Gemini CLI, Antigravity, Codex) and your Desktop AI, you can optionally mount [NiOwl](https://github.com/drr3d/NiOwl) directly onto the same Bridger MCP endpoint.

> **Important — Opt-In by Design (Not Auto-Detected):**
> Downloading or cloning NiOwl onto your computer does **not** automatically enable NiOwl tools inside Bridger. Bridger never scans your disk for other folders—you must explicitly pass `--niowl-dir <path-to-NiOwl>` when starting Bridger.

### How to Enable NiOwl in Bridger

1. **Get NiOwl locally:**
   ```sh
   git clone https://github.com/drr3d/NiOwl.git
   ```
   *(Or point `--niowl-dir` to your existing NiOwl repository or plugin directory containing `niowl/mcp/niowl_lib/tools.py` or `mcp/niowl_lib/tools.py`.)*

2. **Launch Bridger with `--niowl-dir` (and optional `--niowl-client`):**

   **Windows (PowerShell):**
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 `
     --dir C:\path\to\your\project `
     --profile full `
     --tunnel tailscale `
     --ts-path /bridger `
     --niowl-dir C:\path\to\NiOwl `
     --niowl-client agy
   ```

   **macOS / Linux:**
   ```sh
   sh scripts/start.sh \
     --dir /path/to/your/project \
     --profile full \
     --tunnel tailscale \
     --ts-path /bridger \
     --niowl-dir /path/to/NiOwl \
     --niowl-client agy
   ```

3. **Verify the startup banner:** Bridger will report **`25 tools`** (`18` `bridger_*` + `7` `niowl_*`) and print the active local SQLite store (`niowl.db`):
   ```text
     Profile   : full (25 tools)
     NiOwl     : ~/.local/share/niowl/niowl.db (14 notes, client=agy, NIRINA=local only)
   ```

4. **Refresh / Sync your MCP connector:** If Bridger was already connected to Gemini Desktop with 18 tools, open the Bridger connector menu (**`...` → Sync / Refresh**, or disconnect and reconnect) so the client loads the 7 newly mounted `niowl_*` tools.

### What the 7 NiOwl Tools Provide

| Tool | Purpose |
|---|---|
| `niowl_status` | Show local `niowl.db` note counts and whether an optional local NIRINA server is paired |
| `niowl_search` | Search saved notes, knowledge base, and local memory across projects |
| `niowl_get` | Fetch the full content of a note by ID |
| `niowl_ask` | Ask questions grounded in your saved NiOwl notes |
| `niowl_save` | Save a structured project note to local `niowl.db` (shared across clients) |
| `niowl_delete` | Delete a saved note by ID |
| `niowl_page` | Paginate through long notes or search results |

### How Shared Storage Works

- **Offline-first by default:** Notes are stored in your local user database (`%LOCALAPPDATA%\NiOwl\niowl.db` on Windows or `~/.local/share/niowl/niowl.db` on macOS/Linux). No API key or cloud account is required.
- **Shared across agents:** Any NiOwl-enabled client on the same OS user account reads and writes the same `niowl.db`.
- **Optional NIRINA pairing:** If you run a local NIRINA server, NiOwl automatically pairs with it (or you can pass `--niowl-url` to override the endpoint).

---

## CLI Options & Environment Variables

| Flag | Default | Description |
|---|---|---|
| `--dir DIR` | current working directory | Authorized workspace root (repeatable) |
| `--extra DIR` | *(none)* | Additional workspace root (repeatable) |
| `--profile` | `dev` | `readonly` (8 tools), `dev` (15 tools), or `full` (18 tools) |
| `--tool-prefix` | `bridger` | Prefix for core tool names (`<prefix>_*`) |
| `--mode` | `http` | `http` (Streamable HTTP) or `stdio` |
| `--host` | `127.0.0.1` | Local HTTP bind address |
| `--port` | `3300` | Local HTTP port |
| `--tunnel` | `local` | `local`, `tailscale`, `cloudflared`, or `auto` |
| `--ts-path` | `/bridger` | Tailscale Funnel path prefix |
| `--token` | *(auto-generated)* | Explicit 16–128 char URL-safe token (also via `BRIDGER_TOKEN`) |
| `--reset-token` | off | Rotate and persist a new access token |
| `--config PATH` | user config dir | Path to `config.json` (default: `%LOCALAPPDATA%\Bridger\config.json` or `~/.config/bridger/config.json`) |
| `--allow-secrets` | off | Allow reading/editing `.env` and key files (blocked by default) |
| `--allow-remote-probe` | off | Allow `bridger_http_probe` to reach non-loopback URLs |
| `--no-audit` | off | Disable JSONL audit log (`audit.jsonl`) |
| `--no-clipboard` | off | Do not copy the MCP URL to clipboard on startup |
| `--niowl-dir PATH` | *(disabled)* | Opt-in: mount NiOwl's 7 memory tools from a local NiOwl folder |
| `--niowl-client` | `other` | NiOwl client identity (`claude-code`, `agy`, `codex`, `other`) |
| `--niowl-url URL` | *(auto)* | Optional NIRINA plugin API URL override for NiOwl |

### Environment Variables

- `BRIDGER_HOME`: overrides the user config/audit directory.
- `BRIDGER_TOKEN`: explicit access token (not written to `config.json`).
- `BRIDGER_PYTHON`: explicit Python 3.10+ executable used by `scripts/start.ps1` and `scripts/start.sh`. If it already has Bridger's dependencies installed, the launcher uses it directly without creating a new `.venv`.
- `BRIDGER_NO_AUTO_SETUP=1`: disables automatic `.venv` creation and `pip install -r requirements.txt` in `scripts/start.ps1` and `scripts/start.sh`.

---

## Troubleshooting

### 1. `ModuleNotFoundError: No module named 'mcp'`
This happens when Bridger is launched with a global Python interpreter that does not have `requirements.txt` installed.
- **Fix:** Run via `scripts\start.ps1` (Windows) or `scripts/start.sh` (macOS/Linux)—they automatically create `.venv` and install `requirements.txt`. Or manually install dependencies into `.venv`:
  ```powershell
  # Windows
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt
  ```

### 2. Windows: `.\.venv\Scripts\python.exe` is not recognized after `python -m venv .venv`
On Windows, `python` in `PATH` often points to either:
- **MSYS2 / Git Bash Python** (`C:\msys64\...\python.exe`), which creates `.venv\bin\python.exe` instead of `.venv\Scripts\python.exe`, or
- **Microsoft Store alias stub** (`...\WindowsApps\python.exe`), which exits without creating `.venv`.

**Fix:**
1. Check which `python` is first in your `PATH`:
   ```powershell
   Get-Command python, py -ErrorAction SilentlyContinue
   ```
2. Delete the broken `.venv` and let `scripts\start.ps1` auto-detect your native Windows Python (it checks `py`, PEP 514 Windows Registry, standard install paths, and `uv`-managed CPython while skipping `WindowsApps` and MSYS2):
   ```powershell
   Remove-Item -Recurse -Force .venv -ErrorAction SilentlyContinue
   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 --dir (Get-Location).Path --profile full --tunnel tailscale
   ```
3. Or point `$env:BRIDGER_PYTHON` directly to an official Windows Python 3.10–3.13 executable (`python.exe`).

### 3. Windows: PowerShell blocks `Activate.ps1` (Execution Policy)
You do **not** need to run `Activate.ps1` at all. Use `scripts\start.ps1` with `-ExecutionPolicy Bypass`, or invoke `.\.venv\Scripts\python.exe` directly.

### 4. Linux (Debian / Ubuntu): Creating `.venv` fails
Install the system venv package and retry:
```sh
sudo apt update && sudo apt install -y python3-venv
```

### 5. Gemini Desktop: *"We had trouble connecting to this server"*
Run these checks while Bridger is running:
1. Verify **Additional settings** in the Gemini Desktop connector dialog is set to **None**.
2. Verify the MCP URL has no leading/trailing spaces and starts with `https://`.
3. Test the public health endpoint from a terminal:
   ```sh
   tailscale funnel status
   curl -i https://<your-host>/bridger/healthz
   ```
   You should get `HTTP/2 200` with `{"status": "ok", "service": "bridger-mcp", ...}`.
4. If you get `502 Bad Gateway`, make sure Bridger is still running on port `3300` and no older Bridger instance is occupying the same port.

### 6. Why do I only see 18 tools instead of 25?
**18 tools** is the normal, complete Bridger `--profile full` setup. The extra **7 tools** (`niowl_*`) only appear when you explicitly pass `--niowl-dir /path/to/NiOwl` and then **Sync / Refresh** (or reconnect) your MCP connector.

---

## Security Model

Exposing local workspaces over HTTPS requires defense in depth:

1. **Token authentication:** Auto-generated 192-bit URL-safe tokens are saved atomically with user-only permissions (`0600`) outside any Git repo and checked via `hmac.compare_digest`. HTTP access logs are disabled so tokens never leak to stdout.
2. **Strict path sandboxing & HITL workspace expansion:** Every path is resolved inside registered workspaces; path traversal (`..`), null bytes, escaping symlinks, and direct edits to `.git/` are blocked. Chat requests for new folders (`bridger_workspace_request`) require explicit local approval on the loopback-only `/ui` page.
3. **Secret protection:** `.env`, `.env.*` (except `.env.example/.sample/.template/.dist`), `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.kdbx`, SSH private keys, `.npmrc`, `.pypirc`, `.netrc`, and token configs are blocked by default. Shell/process/probe outputs are scrubbed for common API keys, JWTs, and private keys (`[redacted]`).
4. **Cross-OS command guardrails:** Blocks `git push`, `git reset --hard`, `git clean -f`, `gh repo delete`, OS power/disk commands (`shutdown`, `reboot`, `diskpart`, `mkfs`, `dd of=/dev/`), bulk root/home/drive deletion, bulk env-var dumps (`printenv`, `GetEnvironmentVariables`, `dir env:`), and direct shell reads of `.env` or SSH keys.
5. **Local-only Git commits:** Review diffs and push to remotes manually from your own terminal.
6. **SSRF prevention:** `bridger_http_probe` only allows `127.0.0.1`, `localhost`, and `::1` unless `--allow-remote-probe` is explicitly set.
7. **Audit trail:** Every tool call is logged to `audit.jsonl` with `{ts, tool, workspace, profile, ok, duration_ms, error_code}`—never recording tokens, file contents, or secrets.

> **Tip for shared Tailscale Funnel setups:** Do not run `tailscale funnel reset` if you serve multiple apps on the same Tailscale host; it clears all Funnel routes. Use distinct `--ts-path` prefixes instead.

---

## Running Tests

```sh
pytest
```

All tests run inside isolated temporary directories and cover security guardrails, batch reads, SHA-256 locking, atomic multi-file patching, AST/regex symbol extraction, local Git workflows, cross-OS shell & background process management, localhost-only `/ui` + HITL workspace hot-reload, and Streamable HTTP token authentication across all three profiles.

## License

[MIT](LICENSE)
