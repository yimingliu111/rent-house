"""Shared JSON response format for the local HTTP services."""
import json
import re


MAX_BODY_BYTES = 32 * 1024


def local_host(authority):
    return bool(re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]+)?", authority or "", re.I))


def send_json(handler, status, data, *, cookie=None):
    """Forward JSON bytes from the proxy or encode a local result."""
    payload = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store")
    if cookie is not None:
        handler.send_header("Set-Cookie", cookie)
    handler.end_headers()
    handler.wfile.write(payload)
