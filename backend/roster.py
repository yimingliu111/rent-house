"""Local HTTP boundary for the simulated partner roster. No external account is required."""
import json
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import ProxyHandler, build_opener

from .http_utils import send_json


def service_for(store):
    class RosterHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            status = 200
            if parsed.path != "/availability":
                result, status = {"ok": False, "error": "未知排班接口。"}, 404
            else:
                args = parse_qs(parsed.query)
                try:
                    room_store = store.for_room(args.get("room", [""])[0])
                    result = room_store.local_roster(args.get("category", ["general"])[0], args.get("slot", [""])[0])
                except ValueError as error:
                    result, status = {"ok": False, "error": str(error)}, 400
            send_json(self, status, result)

        def log_message(self, format, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", 0), RosterHandler)


def fetch(port, room, category, slot):
    query = urlencode({"room": room, "category": category, "slot": slot})
    url = f"http://127.0.0.1:{port}/availability?{query}"
    try:
        with build_opener(ProxyHandler({})).open(url, timeout=3) as response:
            data = json.load(response)
        if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get("workers"), list):
            raise ValueError()
        return {**data, "source": "本地模拟合作排班服务 · HTTP"}
    except (OSError, ValueError, HTTPException):
        return {"ok": False, "code": "roster_unavailable", "error": "合作排班服务暂时不可用，请稍后重查或交管家调度。"}
