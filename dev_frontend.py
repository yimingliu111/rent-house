"""Serve frontend/ and proxy /api to the separately running local backend."""
import argparse
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from backend.http_utils import MAX_BODY_BYTES, local_host, send_json

FRONTEND = Path(__file__).resolve().parent / "frontend"


class FrontendHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FRONTEND), **kwargs)

    def list_directory(self, path):
        self.send_error(HTTPStatus.NOT_FOUND)

    def forward(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return send_json(self, 400, {"error": "请求长度无效"})
        if not 0 <= length <= MAX_BODY_BYTES:
            return send_json(self, 413, {"error": "请求超出长度限制"})

        cookie = None
        target = HTTPConnection("127.0.0.1", self.server.backend_port, timeout=360)
        try:
            body = self.rfile.read(length) if length else None
            headers = {key: self.headers[key] for key in ("Content-Type", "Origin", "Cookie", "X-Repair-Portal") if key in self.headers}
            target.request(self.command, self.path, body=body, headers=headers)
            result = target.getresponse()
            status, payload = result.status, result.read()
            cookie = result.getheader("Set-Cookie")
        except (OSError, HTTPException):
            status, payload = 502, {"error": "后端暂时无法连接，请检查后端终端。"}
        finally:
            target.close()
        send_json(self, status, payload, cookie=cookie)

    def process(self):
        if not local_host(self.headers.get("Host")):
            self.send_error(403)
        elif urlsplit(self.path).path.startswith("/api/"):
            self.forward()
        elif self.command == "GET":
            super().do_GET()
        else:
            self.send_error(404)

    do_GET = process
    do_POST = process


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5173)
    parser.add_argument("--backend-port", type=int, default=8765)
    args = parser.parse_args()
    service = ThreadingHTTPServer(("127.0.0.1", args.port), FrontendHandler)
    service.backend_port = args.backend_port
    print(f"报修工作台 http://127.0.0.1:{service.server_port}", flush=True)
    try:
        service.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.server_close()
