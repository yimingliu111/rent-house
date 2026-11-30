"""Loopback-only JSON service for the apartment repair workbench."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

# Keep the original standalone command working alongside python -m backend.server.
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.auth import AuthError, AuthService, PORTALS, cookie_tokens, session_cookie
from backend.conversation import ChatLog, ConversationNotFound
from backend.domain import DEMO_WORKER, DomainError, Store
from backend.http_utils import MAX_BODY_BYTES, local_host, send_json
from backend.llm import mode
from backend.roster import service_for

HERE = Path(__file__).resolve().parent


def load_settings():
    path = HERE / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key in {"LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "REPAIR_DB"}:
                os.environ.setdefault(key, value.strip().strip("\"'"))


def check_scope(role, room, params):
    if ("role" in params and params["role"] != role) or ("room" in params and params["room"] != room):
        raise AuthError(403, "当前登录身份或房间已改变，请重新进入工作台。")


def handler_for(base_store, log, auth):
    class Handler(BaseHTTPRequestHandler):
        def handle_api(self):
            self.out_cookie = None
            try:
                status, result = self.route()
            except AuthError as exc:
                status, result = exc.status, {"error": str(exc)}
            except ConversationNotFound as exc:
                status, result = 404, {"error": str(exc)}
            except DomainError as exc:
                conflicts = {"already_submitted", "action_unavailable", "report_changed"}
                status = 404 if exc.code == "not_found" else 409 if exc.code in conflicts else 400
                result = {"error": str(exc)}
            except ValueError as exc:
                status, result = 400, {"error": str(exc)}
            except Exception:
                traceback.print_exc()
                status, result = 500, {"error": "处理失败，请查看后端终端日志"}
            try:
                send_json(self, status, result, cookie=self.out_cookie)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = handle_api
        do_POST = handle_api

        def route(self):
            if not local_host(self.headers.get("Host")):
                return 403, {"error": "仅支持本机演示"}
            origin = self.headers.get("Origin")
            if origin and not local_host(urlsplit(origin).netloc):
                return 403, {"error": "仅允许本地工作台访问"}
            url = urlsplit(self.path)
            path = url.path
            query = parse_qs(url.query, keep_blank_values=True)
            if any(len(values) != 1 for values in query.values()):
                raise ValueError("请求参数重复")
            params = {key: values[0] for key, values in query.items()}
            get = self.command == "GET"
            if get and path == "/api/health":
                return 200, {"ok": True, "mode": mode(), "model": os.getenv("LLM_MODEL", "")}
            if get and path == "/api/auth/rooms":
                return 200, {"rooms": list(auth.room_names)}
            if not get and path in ("/api/completion/preview", "/api/completion/submit", "/api/completion/respond"):
                body = self.read_body()
                return 200, base_store.completion_report(
                    body.get("token"), submit=path.endswith("/submit"), description=body.get("description"),
                    response=body if path.endswith("/respond") else None)

            portal = self.headers.get("X-Repair-Portal")
            tokens = cookie_tokens(self.headers.get("Cookie"))
            if not get and path == "/api/auth/login":
                body = self.read_body()
                role = body.get("role")
                if role not in PORTALS or (portal is not None and portal != role):
                    raise AuthError(400, "请选择对应的登录入口。")
                token, user = auth.login(role, body, tokens.get(role))
                self.out_cookie = session_cookie(role, token)
                return 200, {"user": user}
            role, user = auth.resolve(portal, tokens)
            if get and path == "/api/auth/session":
                return 200, {"user": user}
            if not get and path == "/api/auth/logout":
                body = self.read_body()
                if user:
                    check_scope(role, user["room"], params)
                    check_scope(role, user["room"], body)
                    auth.logout(role, tokens.get(role))
                if role:
                    self.out_cookie = session_cookie(role)
                return 200, {"user": None}

            allowed_paths = ("/api/dashboard", "/api/conversation", "/api/conversations", "/api/admin/reference") if get else (
                "/api/chat", "/api/conversations", "/api/conversations/action", "/api/duty",
                "/api/tickets/action", "/api/incidents/action",
            )
            if path not in allowed_paths:
                return 404, {"error": "接口不存在"}
            if user is None:
                return 401, {"error": "请先登录此工作台。"}
            check_scope(role, user["room"], params)
            store = base_store.for_room(user["room"]) if role == "resident" else base_store
            conversation_paths = ("/api/chat", "/api/conversation", "/api/conversations", "/api/conversations/action")
            if path in conversation_paths and role != "resident":
                return 403, {"error": "仅租客可访问本房间的报修对话。"}
            if path == "/api/duty" and role != "manager":
                return 403, {"error": "仅管理员可调整师傅排班。"}
            if path == "/api/incidents/action" and role != "manager":
                return 403, {"error": "仅管理员可处理楼栋告警。"}
            if path == "/api/dashboard":
                return 200, store.dashboard(role)
            if path == "/api/admin/reference":
                if role != "manager":
                    return 403, {"error": "仅管理员可查看整栋业务资料。"}
                return 200, store.reference_data(role)
            if path == "/api/conversation":
                return 200, log.detail(user["room"], params.get("conversation_id"))
            if get and path == "/api/conversations":
                return 200, {"conversations": log.list(user["room"])}

            body = self.read_body()
            check_scope(role, user["room"], body)
            if path == "/api/conversations":
                return 201, {"conversation": log.create(user["room"])}
            if path == "/api/conversations/action":
                conversation_id, action = body.get("conversation_id"), body.get("action")
                if not isinstance(conversation_id, str):
                    raise ValueError("请选择要管理的对话。")
                if action == "rename":
                    return 200, {"conversation": log.rename(user["room"], conversation_id, body.get("title"))}
                if action == "delete":
                    log.delete(user["room"], conversation_id)
                    return 200, {"ok": True}
                raise ValueError("未知的对话管理操作。")
            if path == "/api/chat":
                message = body.get("message")
                request_id = body.get("request_id")
                if not isinstance(message, str) or not 0 < len(message.strip()) <= 2000:
                    raise ValueError("请输入 1 至 2000 字")
                if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", request_id):
                    raise ValueError("需要有效的请求编号")
                conversation_id = body.get("conversation_id")
                if "conversation_id" in body and not isinstance(conversation_id, str):
                    raise ValueError("对话编号无效。")
                return 200, log.respond(store, message.strip(), request_id, conversation_id)
            if path == "/api/duty":
                return 200, store.set_duty(role, body.get("worker_id"), body.get("available"))
            if path == "/api/incidents/action":
                result = store.incident_action(role, body.get("incident_id"), body.get("action"))
                return (200 if result["ok"] else 404 if result["code"] == "not_found" else 409), result
            ticket_id, action = body.get("ticket_id"), body.get("action")
            if not all(isinstance(v, str) and v for v in (ticket_id, action)):
                raise ValueError("工单编号或动作无效")
            result = store.action(role, ticket_id, action, worker_id=body.get("worker_id", DEMO_WORKER),
                                  note=body.get("note", ""), party=body.get("party"), report_id=body.get("report_id"),
                                  choice=body.get("choice"), shares=body.get("shares"))
            if result.get("ok"):
                return 200, result
            return (404 if result.get("code") == "not_found" else 409), result

        def read_body(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise ValueError("请求长度无效") from None
            if not 0 < length <= MAX_BODY_BYTES:
                raise AuthError(413, "请求为空或超出长度限制")
            if self.headers.get_content_type() != "application/json":
                raise AuthError(415, "需要 JSON 请求")
            try:
                body = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeError):
                raise ValueError("请求正文需要有效的 JSON") from None
            if not isinstance(body, dict):
                raise ValueError("请求格式错误")
            return body

    return Handler


def process_completion_reports(store, stop):
    while not stop.is_set():
        try:
            if store.assess_next_completion():
                continue
        except Exception:
            traceback.print_exc()
        stop.wait(2)


def main():
    load_settings()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", default=os.getenv("REPAIR_DB") or HERE / "data" / "repair.sqlite3")
    args = parser.parse_args()
    path = Path(args.db).expanduser().resolve()
    store = Store(path)
    auth = AuthService(path, store.fixture["rooms"])
    service = ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(store, ChatLog(path), auth))
    roster_service = service_for(store)
    store.roster_port = roster_service.server_port
    threading.Thread(target=roster_service.serve_forever, daemon=True).start()
    stop = threading.Event()
    threading.Thread(target=process_completion_reports, args=(store, stop), daemon=True).start()
    print(f"模拟合作排班 HTTP 服务 http://127.0.0.1:{store.roster_port}/availability", flush=True)
    print(f"本机登录账户文件 {path}.accounts.json", flush=True)
    print(f"报修后端 http://127.0.0.1:{service.server_port}  数据库 {path}", flush=True)
    try:
        service.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        service.server_close()
        roster_service.shutdown()
        roster_service.server_close()


if __name__ == "__main__":
    main()
