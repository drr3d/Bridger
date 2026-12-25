"""Localhost-only Web UI & HITL workspace + addon approval API for Bridger."""
from __future__ import annotations

import ipaddress
import json
from typing import Any, Dict, Optional

from . import __version__
from .addons import AddonManager
from .config import BridgerError, WorkspaceManager

_UI_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Bridger — Local Workspace &amp; Addon Control</title>
  <style>
    :root { --bg:#0f172a; --card:#1e293b; --fg:#f8fafc; --muted:#94a3b8; --accent:#22d3ee; --ok:#22c55e; --warn:#f59e0b; --err:#ef4444; --bdr:#334155; }
    * { box-sizing:border-box; }
    body { margin:0; font-family:ui-sans-serif,system-ui,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--fg); padding:24px; }
    .wrap { max-width:960px; margin:0 auto; }
    h1 { margin:0 0 6px; font-size:22px; }
    .sub { color:var(--muted); font-size:13px; margin-bottom:20px; }
    .section-title { margin:24px 0 10px; font-size:13px; text-transform:uppercase; letter-spacing:0.08em; color:var(--muted); }
    .card { background:var(--card); border:1px solid var(--bdr); border-radius:12px; padding:18px; margin-bottom:16px; }
    .card h2 { margin:0 0 12px; font-size:15px; color:var(--accent); }
    .row { display:flex; gap:8px; flex-wrap:wrap; margin-bottom:10px; }
    input { flex:1; min-width:220px; padding:9px 12px; border-radius:8px; border:1px solid var(--bdr); background:#0f172a; color:var(--fg); font-size:13px; }
    button { padding:7px 12px; border-radius:8px; border:0; font-weight:600; cursor:pointer; font-size:12px; }
    .btn-add { background:var(--accent); color:#0f172a; padding:9px 14px; font-size:13px; }
    .btn-ok { background:var(--ok); color:#052e16; }
    .btn-no { background:var(--err); color:#fff; }
    .btn-muted { background:#334155; color:var(--fg); }
    table { width:100%; border-collapse:collapse; font-size:13px; }
    th, td { text-align:left; padding:8px 10px; border-bottom:1px solid var(--bdr); vertical-align:top; }
    .badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; background:#0f172a; border:1px solid var(--bdr); }
    .badge-on { color:var(--ok); border-color:var(--ok); }
    .badge-off { color:var(--muted); border-color:var(--bdr); }
    .badge-act { color:var(--warn); border-color:var(--warn); }
    .msg { font-size:13px; min-height:18px; color:var(--accent); margin-bottom:10px; }
    code { font-family:ui-monospace,Consolas,monospace; font-size:12px; }
    .actions { display:flex; gap:6px; flex-wrap:wrap; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Bridger Local Control <span class="badge">v__BRIDGER_VERSION__</span></h1>
    <div class="sub">Loopback-only workspace &amp; external addon registry with Human-in-the-Loop (HITL) chat approval. Changes hot-reload immediately.</div>
    <div class="msg" id="msg"></div>

    <div class="section-title">Workspaces</div>
    <div class="card">
      <h2>Pending Chat Workspace Requests (HITL)</h2>
      <div id="pending-box">Loading...</div>
    </div>

    <div class="card">
      <h2>Add Authorized Workspace</h2>
      <div class="row">
        <input id="ws-path" placeholder="C:\path\to\project or /path/to/project" />
        <input id="ws-name" style="max-width:200px" placeholder="Optional label" />
        <button class="btn-add" onclick="addWs()">Add Folder</button>
      </div>
    </div>

    <div class="card">
      <h2>Active Workspaces</h2>
      <div id="ws-box">Loading...</div>
    </div>

    <div class="section-title">External Addons</div>
    <div class="card">
      <h2>Pending Chat Addon Requests (HITL)</h2>
      <div id="addon-pending-box">Loading...</div>
    </div>

    <div class="card">
      <h2>Install Local Addon</h2>
      <div class="row">
        <input id="addon-path" placeholder="Path to folder containing addon.json (e.g. ...\addons\godot-bridge)" />
        <button class="btn-add" onclick="installAddon()">Install Addon</button>
      </div>
    </div>

    <div class="card">
      <h2>Installed Addons</h2>
      <div id="addon-box">Loading...</div>
    </div>
  </div>
  <script>
    const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    let _addonCache = {};
    async function api(url, method='GET', body=null) {
      const opts = { method, headers: {'Content-Type':'application/json'} };
      if (body !== null) opts.body = JSON.stringify(body);
      const r = await fetch(url, opts);
      return await r.json();
    }
    function setMsg(t, err=false) {
      const el = document.getElementById('msg');
      el.style.color = err ? '#f87171' : '#22d3ee';
      el.textContent = t;
    }
    async function refreshWorkspaces() {
      const st = await api('/api/workspaces');
      if (!st.ok) { setMsg(st.error || 'Failed to load workspaces', true); return; }
      const pBox = document.getElementById('pending-box');
      if (!st.pending.length) {
        pBox.innerHTML = '<div class="sub" style="margin:0">No pending workspace requests from chat.</div>';
      } else {
        pBox.innerHTML = '<table><thead><tr><th>ID</th><th>Path</th><th>Reason</th><th>Action</th></tr></thead><tbody>' +
          st.pending.map(p => `<tr>
            <td><code>${esc(p.request_id)}</code></td>
            <td><code>${esc(p.path)}</code></td>
            <td>${esc(p.reason || '-')}</td>
            <td class="actions">
              <button class="btn-ok" onclick="decideWs('${esc(p.request_id)}','approve')">Approve</button>
              <button class="btn-no" onclick="decideWs('${esc(p.request_id)}','reject')">Reject</button>
            </td>
          </tr>`).join('') + '</tbody></table>';
      }
      const wBox = document.getElementById('ws-box');
      wBox.innerHTML = '<table><thead><tr><th>Name</th><th>Path</th><th>Action</th></tr></thead><tbody>' +
        st.workspaces.map(w => `<tr>
          <td><strong>${esc(w.name)}</strong></td>
          <td><code>${esc(w.path)}</code></td>
          <td><button class="btn-muted" onclick="removeWs('${esc(w.name)}')">Remove</button></td>
        </tr>`).join('') + '</tbody></table>';
    }
    async function refreshAddons() {
      const st = await api('/api/addons');
      if (!st.ok) return;
      _addonCache = {};
      for (const a of (st.addons || [])) _addonCache[a.id] = a;

      const apBox = document.getElementById('addon-pending-box');
      if (!st.pending || !st.pending.length) {
        apBox.innerHTML = '<div class="sub" style="margin:0">No pending addon requests from chat.</div>';
      } else {
        apBox.innerHTML = '<table><thead><tr><th>ID</th><th>Action</th><th>Addon / Path</th><th>Reason</th><th>Decision</th></tr></thead><tbody>' +
          st.pending.map(p => `<tr>
            <td><code>${esc(p.request_id)}</code></td>
            <td><span class="badge badge-act">${esc(p.action)}</span></td>
            <td><strong>${esc(p.addon_id)}</strong><br/><code>${esc(p.path || '')}</code></td>
            <td>${esc(p.reason || '-')}</td>
            <td class="actions">
              <button class="btn-ok" onclick="decideAddon('${esc(p.request_id)}','approve')">Approve</button>
              <button class="btn-no" onclick="decideAddon('${esc(p.request_id)}','reject')">Reject</button>
            </td>
          </tr>`).join('') + '</tbody></table>';
      }

      const aBox = document.getElementById('addon-box');
      if (!st.addons || !st.addons.length) {
        aBox.innerHTML = '<div class="sub" style="margin:0">No external addons installed yet.</div>';
      } else {
        aBox.innerHTML = '<table><thead><tr><th>Addon</th><th>Status</th><th>Path &amp; Config</th><th>Controls</th></tr></thead><tbody>' +
          st.addons.map(a => `<tr>
            <td><strong>${esc(a.name)}</strong> <span class="badge">${esc(a.version)}</span><br/><code>${esc(a.id)}</code></td>
            <td><span class="badge ${a.enabled ? 'badge-on' : 'badge-off'}">${a.enabled ? 'Enabled' : 'Disabled'}</span></td>
            <td><code>${esc(a.path)}</code><br/><code>${esc(JSON.stringify(a.config || {}))}</code></td>
            <td class="actions">
              <button class="${a.enabled ? 'btn-muted' : 'btn-ok'}" onclick="toggleAddon('${esc(a.id)}', ${!a.enabled})">${a.enabled ? 'Disable' : 'Enable'}</button>
              <button class="btn-muted" onclick="editAddonConfig('${esc(a.id)}')">Config</button>
              <button class="btn-no" onclick="removeAddon('${esc(a.id)}')">Remove</button>
            </td>
          </tr>`).join('') + '</tbody></table>';
      }
    }
    async function refresh() {
      await Promise.all([refreshWorkspaces(), refreshAddons()]);
    }
    async function addWs() {
      const path = document.getElementById('ws-path').value.trim();
      const name = document.getElementById('ws-name').value.trim();
      if (!path) return setMsg('Enter a folder path first.', true);
      const res = await api('/api/workspaces/add', 'POST', { path, name });
      if (!res.ok) return setMsg(res.error || 'Failed', true);
      document.getElementById('ws-path').value = '';
      document.getElementById('ws-name').value = '';
      setMsg('Workspace updated (hot-reloaded).');
      refreshWorkspaces();
    }
    async function removeWs(name) {
      const res = await api('/api/workspaces/remove', 'POST', { name });
      if (!res.ok) return setMsg(res.error || 'Failed', true);
      setMsg('Workspace removed.');
      refreshWorkspaces();
    }
    async function decideWs(request_id, action) {
      const res = await api(`/api/workspaces/${action}`, 'POST', { request_id });
      if (!res.ok) return setMsg(res.error || 'Failed', true);
      setMsg(`Workspace request ${request_id} ${action}d.`);
      refreshWorkspaces();
    }
    async function installAddon() {
      const path = document.getElementById('addon-path').value.trim();
      if (!path) return setMsg('Enter an addon folder path first.', true);
      const res = await api('/api/addons/install', 'POST', { path, enable: true });
      if (!res.ok) return setMsg(res.error || 'Failed to install addon', true);
      document.getElementById('addon-path').value = '';
      setMsg(`Addon ${res.addon.id} installed & enabled (hot-reloaded).`);
      refreshAddons();
    }
    async function toggleAddon(addon_id, enable) {
      const ep = enable ? '/api/addons/enable' : '/api/addons/disable';
      const res = await api(ep, 'POST', { addon_id });
      if (!res.ok) return setMsg(res.error || 'Failed', true);
      setMsg(`Addon ${addon_id} ${enable ? 'enabled' : 'disabled'}.`);
      refreshAddons();
    }
    async function editAddonConfig(addon_id) {
      const cur = (_addonCache[addon_id] && _addonCache[addon_id].config) || {};
      const raw = prompt(`Edit JSON config for ${addon_id}:`, JSON.stringify(cur, null, 2));
      if (raw === null) return;
      let parsed;
      try { parsed = JSON.parse(raw); } catch (e) { return setMsg('Invalid JSON config: ' + e.message, true); }
      const res = await api('/api/addons/configure', 'POST', { addon_id, config: parsed });
      if (!res.ok) return setMsg(res.error || 'Failed', true);
      setMsg(`Config updated for ${addon_id}.`);
      refreshAddons();
    }
    async function removeAddon(addon_id) {
      const res = await api('/api/addons/remove', 'POST', { addon_id });
      if (!res.ok) return setMsg(res.error || 'Failed', true);
      setMsg(`Addon ${addon_id} removed.`);
      refreshAddons();
    }
    async function decideAddon(request_id, action) {
      const res = await api(`/api/addons/${action}`, 'POST', { request_id });
      if (!res.ok) return setMsg(res.error || 'Failed', true);
      setMsg(`Addon request ${request_id} ${action}d.`);
      refreshAddons();
    }
    refresh();
    setInterval(refresh, 3000);
  </script>
</body>
</html>
"""


def is_client_loopback(client: Any) -> bool:
    if not client:
        return True
    if not isinstance(client, (list, tuple)):
        return False
    if client[0] in ("testclient", "testserver"):
        return True
    host = str(client[0] or "").strip().strip("[]").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def _read_json_body(receive: Any) -> Dict[str, Any]:
    chunks = []
    while True:
        ev = await receive()
        if ev.get("type") == "http.request":
            chunks.append(ev.get("body") or b"")
            if not ev.get("more_body"):
                break
        elif ev.get("type") == "http.disconnect":
            break
    raw = b"".join(chunks).decode("utf-8", "replace").strip()
    if not raw:
        return {}
    doc = json.loads(raw)
    return doc if isinstance(doc, dict) else {}


async def _send_json(send: Any, status: int, payload: Dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _send_html(send: Any, status: int, body_html: str) -> None:
    body = body_html.encode("utf-8")
    headers = [
        (b"content-type", b"text/html; charset=utf-8"),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def is_local_ui_path(path: str) -> bool:
    return path in ("/ui", "/ui/") or path.startswith("/api/workspaces") or path.startswith("/api/addons")


async def handle_local_ui(
    scope: Dict[str, Any],
    receive: Any,
    send: Any,
    wm: Optional[WorkspaceManager],
    am: Optional[AddonManager] = None,
) -> bool:
    """Handle /ui, /api/workspaces/*, and /api/addons/* strictly from loopback clients. Returns True if handled."""
    path = str(scope.get("path") or "/")
    if not is_local_ui_path(path):
        return False

    if not is_client_loopback(scope.get("client")):
        await _send_json(send, 403, {"ok": False, "error": "Local UI is restricted to loopback clients only."})
        return True

    method = str(scope.get("method") or "GET").upper()
    if path in ("/ui", "/ui/"):
        await _send_html(send, 200, _UI_HTML.replace("__BRIDGER_VERSION__", __version__))
        return True

    if path.startswith("/api/addons"):
        if am is None:
            await _send_json(send, 503, {"ok": False, "error": "AddonManager is not enabled."})
            return True
        if path == "/api/addons" and method == "GET":
            data = am.list_addons(include_actions=False)
            await _send_json(send, 200, {"ok": True, **data})
            return True
        if method != "POST":
            await _send_json(send, 405, {"ok": False, "error": "Method not allowed."})
            return True
        try:
            body = await _read_json_body(receive)
            if path == "/api/addons/install":
                res = am.install_addon(
                    str(body.get("path") or ""),
                    enable=bool(body.get("enable", True)),
                    config=body.get("config") if isinstance(body.get("config"), dict) else None,
                    persist=True,
                )
                await _send_json(send, 200, {"ok": True, **res})
                return True
            if path == "/api/addons/enable":
                res = am.set_enabled(str(body.get("addon_id") or body.get("id") or ""), True, persist=True)
                await _send_json(send, 200, {"ok": True, **res})
                return True
            if path == "/api/addons/disable":
                res = am.set_enabled(str(body.get("addon_id") or body.get("id") or ""), False, persist=True)
                await _send_json(send, 200, {"ok": True, **res})
                return True
            if path == "/api/addons/configure":
                res = am.configure_addon(
                    str(body.get("addon_id") or body.get("id") or ""),
                    body.get("config") if isinstance(body.get("config"), dict) else {},
                    persist=True,
                )
                await _send_json(send, 200, {"ok": True, **res})
                return True
            if path == "/api/addons/remove":
                res = am.remove_addon(str(body.get("addon_id") or body.get("id") or ""), persist=True)
                await _send_json(send, 200, {"ok": True, **res})
                return True
            if path == "/api/addons/approve":
                res = am.approve_request(str(body.get("request_id") or ""))
                await _send_json(send, 200, {"ok": True, **res})
                return True
            if path == "/api/addons/reject":
                res = am.reject_request(str(body.get("request_id") or ""))
                await _send_json(send, 200, {"ok": True, **res})
                return True
        except BridgerError as exc:
            await _send_json(send, exc.status, {"ok": False, "code": exc.code, "error": exc.message})
            return True
        except ValueError:
            await _send_json(send, 400, {"ok": False, "error": "Invalid JSON body."})
            return True
        await _send_json(send, 404, {"ok": False, "error": "Unknown addon API endpoint."})
        return True

    if wm is None:
        await _send_json(send, 503, {"ok": False, "error": "WorkspaceManager is not enabled."})
        return True

    if path == "/api/workspaces" and method == "GET":
        ws_list = [{"name": w.name, "path": str(w.root)} for w in wm.snapshot()]
        await _send_json(send, 200, {"ok": True, "version": wm.version, "workspaces": ws_list, "pending": wm.list_pending()})
        return True

    if method != "POST":
        await _send_json(send, 405, {"ok": False, "error": "Method not allowed."})
        return True

    try:
        body = await _read_json_body(receive)
        if path == "/api/workspaces/add":
            res = wm.add_workspace(str(body.get("path") or ""), name=str(body.get("name") or ""), persist=True)
            await _send_json(send, 200, {"ok": True, **res})
            return True
        if path == "/api/workspaces/remove":
            res = wm.remove_workspace(str(body.get("name") or body.get("path") or ""), persist=True)
            await _send_json(send, 200, {"ok": True, **res})
            return True
        if path == "/api/workspaces/approve":
            res = wm.approve_request(str(body.get("request_id") or ""))
            await _send_json(send, 200, {"ok": True, **res})
            return True
        if path == "/api/workspaces/reject":
            res = wm.reject_request(str(body.get("request_id") or ""))
            await _send_json(send, 200, {"ok": True, **res})
            return True
    except BridgerError as exc:
        await _send_json(send, exc.status, {"ok": False, "code": exc.code, "error": exc.message})
        return True
    except ValueError:
        await _send_json(send, 400, {"ok": False, "error": "Invalid JSON body."})
        return True

    await _send_json(send, 404, {"ok": False, "error": "Unknown API endpoint."})
    return True
