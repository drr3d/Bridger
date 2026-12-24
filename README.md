# Bridger

**Open-source, LLM-agnostic coding MCP server** that bridges desktop and remote AI apps (such as Gemini Desktop, Claude Desktop, and any Streamable HTTP or stdio MCP host) to your local coding workspaces.

Bridger gives desktop LLM UIs real engineering capabilities—batch file reads, SHA-256 optimistic locking, atomic multi-file unified diff patching, AST symbol navigation, full local Git workflows, cross-OS terminal & background process control, and loopback HTTP probing—with strict security guardrails baked in.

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
          │   Bridger MCP Server (17)   │  --profile readonly | dev | full
          │  FS · Edit/Patch · Search   │
          │  AST · Git · Cross-OS Exec  │
          │  Process Mgr · HTTP Probe   │
          └──────┬───────────────┬──────┘
                 │               │ (optional: --niowl-dir)
                 ▼               ▼
       Authorized Local     Shared NiOwl
       Workspaces + Git     Memory (niowl.db)
```

---

## Why Bridger?

- **Code directly from Desktop AI apps:** Combine visual debugging (screenshots, UI reviews, architecture discussions) with real local edits, tests, and local Git commits—not just remote GitHub snapshots.
- **Built for heavy coders:** Batch-read up to 15 files in a single round-trip, navigate via Python AST / multi-language symbol outlines before loading full files, and apply multi-file unified diffs atomically.
- **Cross-OS terminal & process control:** First-class support for Windows (`powershell`, `pwsh`, `cmd`, Git Bash), macOS (`zsh`, `bash`), and Linux (`bash`, `zsh`, `sh`), including interactive `stdin`, `SIGINT`/`SIGTERM`, optional POSIX PTY, and clean process-tree cleanup (no zombie dev servers).
- **Security profiles out of the box:** Switch between `--profile readonly` (safe code review), `--profile dev` (default), and `--profile full` (+ background processes & persistent shells).
- **Optional shared memory with NiOwl:** Mount the 7 memory tools from [NiOwl](https://github.com/drr3d/NiOwl) with `--niowl-dir` so your Desktop AI and CLI coding agents share the same local `niowl.db` notes.

---

## Quick Start

### 1. Clone and install dependencies (Python 3.10+)

```powershell
# Windows (PowerShell)
git clone <your-bridger-repo-url> bridger
cd bridger
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

```sh
# macOS / Linux
git clone <your-bridger-repo-url> bridger
cd bridger
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Or install in editable mode to get the `bridger` CLI command:

```sh
pip install -e ".[dev]"
```

### 2. Launch Bridger

```powershell
# Windows — local loopback only (default: --profile dev, port 3300)
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 --dir C:\path\to\your\project

# Windows — full coding + Tailscale Funnel HTTPS + multiple workspaces
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 `
  --dir C:\path\to\project-a `
  --extra C:\path\to\project-b `
  --profile full `
  --tunnel tailscale `
  --ts-path /bridger
```

```sh
# macOS / Linux — local loopback only
sh scripts/start.sh --dir /path/to/your/project

# macOS / Linux — Cloudflare Quick Tunnel (temporary HTTPS URL, no Tailscale needed)
sh scripts/start.sh --dir /path/to/your/project --profile dev --tunnel cloudflared
```

### 3. Connect from Gemini Desktop (or any Streamable HTTP MCP client)

1. Start Bridger with `--tunnel tailscale` (recommended for a stable MagicDNS URL) or `--tunnel cloudflared`.
2. Bridger prints and copies your authenticated MCP URL:
   `https://<your-host>/bridger/mcp/<token>`
3. In Gemini Desktop: open **Connectors → + Custom**, paste the MCP URL, set **Additional settings** to **None**, and connect.
4. For clients that support custom headers, `POST /mcp` with `Authorization: Bearer <token>` is also supported.

### 4. Use over `stdio` (CLI / IDE MCP hosts)

```json
{
  "mcpServers": {
    "bridger": {
      "command": "python",
      "args": ["-m", "bridger", "--mode", "stdio", "--dir", "/path/to/project", "--profile", "dev"]
    }
  }
}
```

---

## Security Profiles (`--profile`)

| Profile | Tools Enabled | Best For |
|---|---|---|
| `readonly` | 8 inspection tools only (`env_info`, `tree`, `read_files`, `search`, `symbols`, `references`, `git_inspect`, `http_probe`) | Code review, architecture Q&A, auditing untrusted prompts |
| `dev` *(default)* | `readonly` + 6 file/edit/git/shell tools (`write_file`, `file_ops`, `edit_file`, `apply_patch`, `git_write`, `run`) | Day-to-day coding, refactoring, running tests & linters, local commits |
| `full` | `dev` + 3 process manager tools (`proc_start`, `proc_logs`, `proc_ctl`) | Running dev servers, watchers, REPLs, and persistent interactive shells |

---

## Tool Reference (17 Core Tools)

All tool names default to the `bridger_` prefix (customizable via `--tool-prefix` if you run multiple instances).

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

### Editing, Local Git & Shell (`dev`, `full`)

| Tool | Purpose |
|---|---|
| `bridger_write_file` | Atomic file write or append with optional `expected_sha256` conflict detection (`409` if changed on disk) |
| `bridger_file_ops` | Single-target `stat`, `mkdir`, `move`, `copy`, or `delete` (blocks recursive directory deletion) |
| `bridger_edit_file` | Validated single or multi-edit exact replacement with `expected_sha256` lock and `dry_run=True` unified diff preview |
| `bridger_apply_patch` | Apply multi-file unified diffs (`--- a/...`, `+++ b/...`, ` ... `) atomically **all-or-nothing** (validates every hunk in memory before touching disk) |
| `bridger_git_write` | Local Git workflow: `stage`, `unstage`, `commit` (`amend` optional), `branch_create`, `branch_switch`, `stash_save`, `stash_pop` — **never pushes** and auto-unstages secrets |
| `bridger_run` | Cross-OS shell execution (`auto`, `powershell`, `pwsh`, `cmd`, `bash`, `zsh`, `sh`) with timeout, `.venv` / Homebrew PATH setup, `tail_output`, and secret scrubbing |

### Background Processes & Persistent Terminals (`full`)

| Tool | Purpose |
|---|---|
| `bridger_proc_start` | Launch a dev server, watcher, build job, or interactive shell in the background with a bounded ring buffer (supports `use_pty=True` on Linux/macOS) |
| `bridger_proc_logs` | Non-blocking tail / incremental (`since_line`) log reader |
| `bridger_proc_ctl` | `list`, `status`, `input` (send stdin to prompts/REPLs/shells), `signal` (`SIGINT`/`SIGTERM`), or `stop` (full process-tree cleanup via `taskkill /T /F` or `os.killpg`) |

---

## Optional: Shared Memory with NiOwl

Bridger works completely standalone. If you also use [NiOwl](https://github.com/drr3d/NiOwl) to share engineering notes between CLI agents and Desktop AI apps, pass `--niowl-dir`:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1 `
  --dir C:\path\to\your\project `
  --profile full `
  --tunnel tailscale `
  --niowl-dir C:\path\to\NiOwl `
  --niowl-client agy
```

This mounts all 7 NiOwl memory tools (`niowl_status`, `niowl_search`, `niowl_get`, `niowl_ask`, `niowl_save`, `niowl_delete`, `niowl_page`) onto the same Bridger endpoint, sharing `niowl.db` across clients.

---

## CLI Options & Environment Variables

| Flag | Default | Description |
|---|---|---|
| `--dir DIR` | current working directory | Authorized workspace root (repeatable) |
| `--extra DIR` | *(none)* | Additional workspace root (repeatable) |
| `--profile` | `dev` | `readonly`, `dev`, or `full` |
| `--tool-prefix` | `bridger` | Prefix for tool names (`<prefix>_*`) |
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
| `--niowl-dir PATH` | *(disabled)* | Mount NiOwl's 7 memory tools from a local NiOwl folder |
| `--niowl-client` | `other` | NiOwl client identity (`claude-code`, `agy`, `codex`, `other`) |

Environment variables:
- `BRIDGER_HOME`: overrides the user config/audit directory.
- `BRIDGER_TOKEN`: explicit access token (not written to `config.json`).
- `BRIDGER_PYTHON`: Python 3.10+ executable used by `scripts/start.ps1` and `scripts/start.sh`.

---

## Security Model

Exposing local workspaces over HTTPS requires defense in depth:

1. **Token authentication:** Auto-generated 192-bit URL-safe tokens are saved atomically with user-only permissions (`0600`) outside any Git repo and checked via `hmac.compare_digest`. HTTP access logs are disabled so tokens never leak to stdout.
2. **Strict path sandboxing:** Every path is resolved inside registered workspaces; path traversal (`..`), null bytes, escaping symlinks, and direct edits to `.git/` are blocked.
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

All tests run inside isolated temporary directories and cover security guardrails, batch reads, SHA-256 locking, atomic multi-file patching, AST/regex symbol extraction, local Git workflows, cross-OS shell & background process management, and Streamable HTTP token authentication across all three profiles.

## License

[MIT](LICENSE)