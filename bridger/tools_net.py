"""HTTP probe tool for testing local development servers (loopback-only by default to prevent SSRF)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

from .config import BridgerError, is_loopback_host
from .security import scrub_secrets

_ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_MAX_RESPONSE_BYTES = 24000


def tool_http_probe(
    *,
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[str] = None,
    timeout: float = 10.0,
    allow_remote_probe: bool = False,
) -> Dict[str, Any]:
    """Send an HTTP request to a local dev server (or remote host if --allow-remote-probe is enabled)."""
    raw_url = str(url or "").strip()
    parsed = urllib.parse.urlsplit(raw_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise BridgerError("invalid_url", f"URL must be http:// or https:// with a host: {url!r}", 400)

    if not allow_remote_probe and not is_loopback_host(parsed.hostname):
        raise BridgerError(
            "remote_probe_blocked",
            f"HTTP probe is restricted to loopback hosts (127.0.0.1, localhost, ::1) by default. "
            f"Host {parsed.hostname!r} was blocked; pass --allow-remote-probe to allow external URLs.",
            403,
        )

    meth = str(method or "GET").strip().upper()
    if meth not in _ALLOWED_METHODS:
        raise BridgerError("invalid_method", f"Unsupported HTTP method: {method!r}", 400)

    req_headers: Dict[str, str] = {}
    for k, v in (headers or {}).items():
        if "\r" in str(k) or "\n" in str(k) or "\r" in str(v) or "\n" in str(v):
            raise BridgerError("invalid_header", "Header name/value must not contain CR/LF.", 400)
        req_headers[str(k)] = str(v)

    data_bytes = body.encode("utf-8") if body is not None else None
    if data_bytes is not None and not any(k.lower() == "content-type" for k in req_headers):
        trimmed = body.lstrip()
        if trimmed.startswith(("{", "[")):
            req_headers["Content-Type"] = "application/json"
        else:
            req_headers["Content-Type"] = "text/plain; charset=utf-8"

    t_sec = max(1.0, min(60.0, float(timeout or 10.0)))
    req = urllib.request.Request(raw_url, data=data_bytes, headers=req_headers, method=meth)

    try:
        with urllib.request.urlopen(req, timeout=t_sec) as resp:
            status = resp.status
            resp_headers = {k: v for k, v in resp.headers.items()}
            raw_resp = resp.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = exc.code
        resp_headers = {k: v for k, v in (exc.headers.items() if exc.headers else ())}
        raw_resp = exc.read(_MAX_RESPONSE_BYTES + 1) if exc.fp else b""
    except urllib.error.URLError as exc:
        raise BridgerError("probe_connection_failed", f"HTTP probe failed: {exc.reason}", 502) from None
    except TimeoutError:
        raise BridgerError("probe_timeout", f"HTTP probe timed out after {t_sec:.1f}s.", 504) from None

    truncated = len(raw_resp) > _MAX_RESPONSE_BYTES
    text = scrub_secrets(raw_resp[:_MAX_RESPONSE_BYTES].decode("utf-8", "replace"))
    parsed_json: Any = None
    ctype = str(resp_headers.get("Content-Type") or resp_headers.get("content-type") or "").lower()
    if "json" in ctype and not truncated:
        try:
            parsed_json = json.loads(text)
        except ValueError:
            parsed_json = None

    out: Dict[str, Any] = {
        "url": raw_url,
        "method": meth,
        "status": status,
        "ok": 200 <= status < 400,
        "headers": resp_headers,
        "truncated": truncated,
        "body": text,
    }
    if parsed_json is not None:
        out["json"] = parsed_json
    return out