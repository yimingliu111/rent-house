"""Local room credentials and independent resident and manager sessions."""
from contextlib import closing
import hashlib
import hmac
from http.cookies import CookieError, SimpleCookie
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
import time

from .domain import MANAGER

PORTALS = ("resident", "manager")
SESSION_SECONDS = 8 * 60 * 60


class AuthError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _load_accounts(database, rooms):
    """Serialize initialization across servers and publish complete, owner-only credentials."""
    path = Path(str(database) + ".accounts.json")
    with closing(sqlite3.connect(database, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        try:
            accounts = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(accounts, dict) or not isinstance(accounts.get("residents"), dict)
                    or not isinstance(accounts.get("manager"), dict)):
                raise ValueError("账户配置格式无效，请核对管理员和房间账户。")
            if os.name == "posix":
                path.chmod(0o600)
            changed = False
        except FileNotFoundError:
            accounts = {"manager": {"username": "admin", "password": secrets.token_urlsafe(12)}, "residents": {}}
            changed = True
        for room in rooms:
            if room not in accounts["residents"]:
                accounts["residents"][room] = secrets.token_urlsafe(12)
                changed = True
        if changed:
            # NamedTemporaryFile creates the file with owner-only permissions.
            temporary = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
            temp_path = Path(temporary.name)
            try:
                with temporary:
                    json.dump(accounts, temporary, ensure_ascii=False, indent=2)
                    temporary.write("\n")
                temp_path.replace(path)
            finally:
                temp_path.unlink(missing_ok=True)
    return accounts


def _digest(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1)


def cookie_tokens(header):
    cookies = SimpleCookie()
    try:
        cookies.load(header or "")
    except CookieError:
        return {}
    return {
        role: cookies["repair_" + role].value
        for role in PORTALS if "repair_" + role in cookies
    }


def session_cookie(role, token=None):
    age = SESSION_SECONDS if token else 0
    return f"repair_{role}={token or ''}; Path=/api/; Max-Age={age}; HttpOnly; SameSite=Strict"


class AuthService:
    def __init__(self, db_path, rooms):
        self.room_names = {room["location"]: room["name"] for room in rooms}
        accounts = _load_accounts(db_path, self.room_names)
        manager = accounts["manager"]
        username = manager.get("username")
        if not isinstance(username, str) or not username:
            raise ValueError("请在账户配置中填写管理员用户名。")
        self._passwords = {}
        self._add_account("manager", username, manager.get("password"))
        for room in self.room_names:
            self._add_account("resident", room, accounts["residents"][room])
        self._sessions = {}
        self._lock = threading.Lock()

    def _add_account(self, role, account, password):
        if not isinstance(password, str) or not 1 <= len(password) <= 256:
            raise ValueError("账户密码必须为 1 至 256 个字符。请核对本机账户配置。")
        salt = secrets.token_bytes(16)
        self._passwords[role, account] = salt, _digest(password, salt)

    def login(self, role, body, old_token=None):
        if role not in PORTALS:
            raise AuthError(400, "请选择租客或管理员入口。")
        account = body.get("room" if role == "resident" else "username")
        password = body.get("password")
        if not isinstance(account, str) or not isinstance(password, str) or not 1 <= len(password) <= 256:
            raise AuthError(401, "房间、账号或密码不正确。")
        verifier = self._passwords.get((role, account))
        if verifier is None or not hmac.compare_digest(_digest(password, verifier[0]), verifier[1]):
            raise AuthError(401, "房间、账号或密码不正确。")
        room = account if role == "resident" else None
        user = {"role": role, "room": room, "name": self.room_names[room] if room else MANAGER}
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = time.monotonic()
            self._sessions = {key: item for key, item in self._sessions.items() if item[1] > now}
            previous = self._sessions.get(old_token)
            if previous and previous[0]["role"] == role:
                del self._sessions[old_token]
            self._sessions[token] = (user, now + SESSION_SECONDS)
        return token, user

    def resolve(self, portal, tokens_by_role):
        if portal is not None and portal not in PORTALS:
            raise AuthError(400, "登录入口无效。")
        sessions = []
        with self._lock:
            for role in (portal,) if portal else PORTALS:
                token = tokens_by_role.get(role)
                item = self._sessions.get(token)
                if item is None:
                    continue
                if item[1] <= time.monotonic():
                    del self._sessions[token]
                elif item[0]["role"] == role:
                    sessions.append((role, item[0]))
        if len(sessions) > 1:
            raise AuthError(400, "请选择当前页面对应的登录入口。")
        return sessions[0] if sessions else (portal, None)

    def logout(self, role, token):
        with self._lock:
            item = self._sessions.get(token)
            if item and item[0]["role"] == role:
                del self._sessions[token]
