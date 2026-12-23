"""HTTP 服务：静态页面 + JSON API + SSE 实时消息。"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import ssl
import sys
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .auth import USERNAME_RE, create_token, verify_password, verify_token
from .config import Config
from .db import Database, DuplicateRoomError, DuplicateUserError, annotate_mentions_me
from .mentions import resolve_mentions
from .stt import SpeechRecognizer, SttUnavailable
from .tls import TlsUnavailable, ensure_self_signed_cert

STATIC_DIR = Path(__file__).resolve().parent / "static"
COOKIE_NAME = "chat_session"
MAX_BODY_BYTES = 128 * 1024
MAX_MESSAGE_CHARS = 4000
MIN_PASSWORD_LENGTH = 6
MIN_DISPLAY_LENGTH = 1
MAX_DISPLAY_LENGTH = 32
MAX_ROOM_NAME_LENGTH = 32
MAX_STT_BYTES = 10 * 1024 * 1024

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'"
    ),
}


def generate_password(length: int = 14) -> str:
    alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


class ChatState:
    """进程内共享状态：数据库、SSE 唤醒条件、在线成员。"""

    def __init__(self, config: Config, database: Database | None = None):
        self.config = config
        self.db = database or Database(config.db_path)
        self.cond = threading.Condition()
        self.version = 0
        self.presence: dict[int, int] = {}
        self.heartbeats: dict[int, float] = {}
        self.stt = SpeechRecognizer()
        self.generated_admin_password: str | None = None
        self._bootstrap()

    def _bootstrap(self) -> None:
        self.db.ensure_default_room(self.config.room_name)
        if self.db.count_users() == 0:
            password = self.config.admin_password or generate_password()
            if not self.config.admin_password:
                self.generated_admin_password = password
            self.db.create_user(
                self.config.admin_user,
                self.config.admin_user,
                password,
                role="admin",
            )
            print(
                f"[初始化] 已创建管理员账号 {self.config.admin_user}"
                + ("，密码见下一行（只显示这一次）" if self.generated_admin_password else "（密码来自 CHAT_ADMIN_PASSWORD）"),
                flush=True,
            )
            if self.generated_admin_password:
                print(f"[初始化] {self.config.admin_user} / {self.generated_admin_password}", flush=True)

        for entry in re.split(r"[,\n]+", self.config.seed_users):
            entry = entry.strip()
            if not entry:
                continue
            parts = entry.split(":")
            if len(parts) < 2:
                print(f"[初始化] 跳过格式不正确的 CHAT_SEED_USERS 项：{entry!r}", flush=True)
                continue
            username = parts[0].strip()
            password = parts[1]
            display_name = parts[2].strip() if len(parts) > 2 and parts[2].strip() else username
            if not self._valid_username(username) or len(password) < MIN_PASSWORD_LENGTH:
                print(f"[初始化] 跳过不合法的 CHAT_SEED_USERS 项：{username!r}", flush=True)
                continue
            if self.db.get_user_by_username(username):
                continue
            try:
                self.db.create_user(username, display_name, password, role="member")
                print(f"[初始化] 已创建用户 {username}（{display_name}）", flush=True)
            except DuplicateUserError:
                pass

    @staticmethod
    def _valid_username(username: str) -> bool:
        return bool(re.fullmatch(USERNAME_RE, username))

    def notify(self) -> None:
        with self.cond:
            self.version += 1
            self.cond.notify_all()

    def presence_add(self, user_id: int) -> None:
        with self.cond:
            self.presence[user_id] = self.presence.get(user_id, 0) + 1
            self.version += 1
            self.cond.notify_all()

    def presence_remove(self, user_id: int) -> None:
        with self.cond:
            count = self.presence.get(user_id, 0) - 1
            if count > 0:
                self.presence[user_id] = count
            else:
                self.presence.pop(user_id, None)
            self.version += 1
            self.cond.notify_all()

    def heartbeat(self, user_id: int, ttl: float = 75.0) -> bool:
        """记录代理心跳，返回在线状态是否发生变化。"""
        now = time.monotonic()
        with self.cond:
            self._prune_heartbeats_locked(now)
            was_online = user_id in self.presence or user_id in self.heartbeats
            self.heartbeats[user_id] = now + ttl
            changed = not was_online
            if changed:
                self.version += 1
                self.cond.notify_all()
        return changed

    def heartbeat_remove(self, user_id: int) -> None:
        with self.cond:
            if self.heartbeats.pop(user_id, None) is not None and user_id not in self.presence:
                self.version += 1
                self.cond.notify_all()

    def prune_heartbeats(self) -> bool:
        with self.cond:
            return self._prune_heartbeats_locked(time.monotonic())

    def _prune_heartbeats_locked(self, now: float) -> bool:
        expired = [uid for uid, until in self.heartbeats.items() if until <= now]
        for uid in expired:
            self.heartbeats.pop(uid, None)
        return any(uid not in self.presence for uid in expired)

    def online_users(self) -> list[dict]:
        with self.cond:
            self._prune_heartbeats_locked(time.monotonic())
            sse_ids = set(self.presence)
            hb_ids = set(self.heartbeats)
            ids = sorted(sse_ids | hb_ids)
        users = []
        for user_id in ids:
            user = self.db.get_user(user_id)
            if user:
                users.append(
                    {
                        "id": user["id"],
                        "username": user["username"],
                        "display_name": user["display_name"],
                        "via": "sse" if user_id in sse_ids else "heartbeat",
                    }
                )
        return users

    def presence_payload(self, viewer_id: int | None = None) -> dict:
        online = self.online_users()
        return {"online": online, "online_count": len(online), "self_id": viewer_id}


class ChatHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], state: ChatState):
        self.state = state
        self.stop_event = threading.Event()
        super().__init__(address, ChatHandler)
        self._sweeper = threading.Thread(target=self._sweep_heartbeats, daemon=True)
        self._sweeper.start()

    def _sweep_heartbeats(self) -> None:
        while not self.stop_event.wait(2.0):
            if self.state.prune_heartbeats():
                self.state.notify()

    def server_close(self) -> None:
        self.stop_event.set()
        self.state.notify()
        super().server_close()


class ChatHandler(BaseHTTPRequestHandler):
    server_version = f"AgentChatroom/{__version__}"
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> ChatState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        if getattr(self.server, "quiet", False):
            return
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---- 基础响应 ----

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _redirect_to_https(self, path: str) -> None:
        host_header = (self.headers.get("Host") or "").strip()
        hostname = ""
        if host_header:
            try:
                hostname = urlsplit("//" + host_header).hostname or ""
            except ValueError:
                hostname = ""
        if not hostname:
            hostname = str(self.server.server_address[0])
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        location = f"https://{hostname}:{self.state.config.https_port}{path}"
        raw_query = self.path.split("?", 1)[1] if "?" in self.path else ""
        if raw_query:
            location += "?" + raw_query
        self._send_bytes(HTTPStatus.FOUND, b"", "text/html; charset=utf-8", {"Location": location})

    def _send_json(self, status: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {"Cache-Control": "no-store"}
        headers.update(extra_headers or {})
        self._send_bytes(status, body, "application/json; charset=utf-8", headers)

    def _error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "请求长度无效")
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求体过大")
            return None
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._error(HTTPStatus.BAD_REQUEST, "JSON 格式不正确")
            return None
        if not isinstance(data, dict):
            self._error(HTTPStatus.BAD_REQUEST, "请求体必须是 JSON 对象")
            return None
        return data

    def _parse_url(self):
        parts = urlsplit(self.path)
        return parts.path, parse_qs(parts.query)

    def _cookie_token(self) -> str | None:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:  # noqa: BLE001 - 损坏的 cookie 当作未登录
            return None
        morsel = cookie.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def _authenticate(self) -> tuple[dict | None, bool, str | None]:
        """返回 (user, via_bearer, token)。"""
        auth_header = self.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
            if token:
                user_id = verify_token(token, self.state.config.secret)
                if user_id:
                    user = self.state.db.get_user(user_id)
                    if user:
                        return user, True, token
                return None, True, token
        token = self._cookie_token()
        if token:
            user_id = verify_token(token, self.state.config.secret)
            if user_id:
                user = self.state.db.get_user(user_id)
                if user:
                    return user, False, token
        return None, False, token

    def _require_auth(self) -> tuple[dict, bool] | None:
        user, via_bearer, _ = self._authenticate()
        if not user:
            self._error(HTTPStatus.UNAUTHORIZED, "未登录或登录已过期")
            return None
        return user, via_bearer

    def _require_csrf(self, via_bearer: bool) -> bool:
        if via_bearer:
            return True
        if self.headers.get("X-Chat-CSRF") == "1":
            return True
        self._error(HTTPStatus.FORBIDDEN, "缺少请求校验头")
        return False

    def _require_admin(self, *, csrf: bool = True) -> dict | None:
        auth = self._require_auth()
        if not auth:
            return None
        user, via_bearer = auth
        if csrf and not self._require_csrf(via_bearer):
            return None
        if user["role"] != "admin":
            self._error(HTTPStatus.FORBIDDEN, "需要管理员权限")
            return None
        return user

    # ---- 路由 ----

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        path, query = self._parse_url()
        if (
            path in ("/", "/index.html")
            and self.state.config.https_port
            and self.state.config.https_redirect
            and not isinstance(self.connection, ssl.SSLSocket)
        ):
            self._redirect_to_https(path)
            return
        if path == "/api/health":
            self._send_json(200, {"ok": True, "version": __version__, "room_name": self.state.config.room_name})
            return
        if path == "/api/config":
            self._send_json(
                200,
                {
                    "room_name": self.state.config.room_name,
                    "version": __version__,
                    "allow_registration": self.state.config.allow_registration,
                    "stt": self.state.stt.available,
                    "https_port": self.state.config.https_port,
                },
            )
            return
        if path in ("/", "/index.html"):
            self._serve_static("index.html")
            return
        if path == "/app.js":
            self._serve_static("app.js")
            return
        if path == "/style.css":
            self._serve_static("style.css")
            return
        if path == "/favicon.svg":
            self._serve_static("favicon.svg")
            return
        if path == "/api/me":
            auth = self._require_auth()
            if not auth:
                return
            user, _ = auth
            self._send_json(
                200,
                {
                    "user": user,
                    "room_name": self.state.config.room_name,
                    "online": self.state.online_users(),
                    "online_count": len(self.state.online_users()),
                },
            )
            return
        if path == "/api/users":
            auth = self._require_auth()
            if not auth:
                return
            self._send_json(200, {"users": self.state.db.list_users()})
            return
        if path == "/api/rooms":
            auth = self._require_auth()
            if not auth:
                return
            self._send_json(200, {"rooms": self.state.db.list_rooms()})
            return
        if path == "/api/messages":
            self._handle_list_messages(query)
            return
        if path == "/api/events":
            self._handle_events(query)
            return
        if path == "/api/admin/users":
            if not self._require_admin(csrf=False):
                return
            users = self.state.db.list_users()
            self._send_json(200, {"users": users})
            return
        self._error(HTTPStatus.NOT_FOUND, "未找到")

    def do_POST(self) -> None:  # noqa: N802
        path, _ = self._parse_url()
        if path == "/api/login":
            self._handle_login()
            return
        if path == "/api/register":
            self._handle_register()
            return
        if path == "/api/logout":
            auth = self._require_auth()
            if not auth:
                return
            _, via_bearer = auth
            if not self._require_csrf(via_bearer):
                return
            self._send_json(
                200,
                {"ok": True},
                {"Set-Cookie": f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
            )
            return
        if path == "/api/presence":
            self._handle_presence()
            return
        if path == "/api/messages":
            self._handle_create_message()
            return
        if path == "/api/rooms":
            self._handle_create_room()
            return
        if path == "/api/stt":
            self._handle_stt()
            return
        if path == "/api/admin/users":
            self._handle_admin_create_user()
            return
        self._error(HTTPStatus.NOT_FOUND, "未找到")

    # ---- 静态文件 ----

    def _serve_static(self, filename: str) -> None:
        target = (STATIC_DIR / filename).resolve()
        if STATIC_DIR.resolve() not in target.parents and target.parent != STATIC_DIR.resolve():
            self._error(HTTPStatus.NOT_FOUND, "未找到")
            return
        try:
            data = target.read_bytes()
        except FileNotFoundError:
            self._error(HTTPStatus.NOT_FOUND, "未找到")
            return
        content_type = STATIC_TYPES.get(target.suffix.lower(), "application/octet-stream")
        # 体积很小，统一 no-cache，升级后不会出现旧 JS/CSS 缓存
        self._send_bytes(200, data, content_type, {"Cache-Control": "no-cache"})

    # ---- 登录 / 用户 ----

    def _handle_login(self) -> None:
        data = self._read_json()
        if data is None:
            return
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", ""))
        if not username or not password:
            self._error(HTTPStatus.BAD_REQUEST, "请输入用户名和密码")
            return
        full_user = self.state.db.get_user_auth(username)
        if not full_user or not verify_password(password, full_user["password_hash"]):
            self._error(HTTPStatus.UNAUTHORIZED, "用户名或密码不正确")
            return
        token = create_token(full_user["id"], self.state.config.secret, self.state.config.session_days)
        public_user = {k: v for k, v in full_user.items() if k != "password_hash"}
        headers = {
            "Set-Cookie": (
                f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; "
                f"Max-Age={self.state.config.session_days * 86400}"
            )
        }
        self._send_json(
            200,
            {"user": public_user, "token": token, "room_name": self.state.config.room_name},
            headers,
        )

    def _handle_register(self) -> None:
        if not self.state.config.allow_registration:
            self._error(HTTPStatus.FORBIDDEN, "管理员已关闭自助注册，请联系管理员创建账号")
            return
        data = self._read_json()
        if data is None:
            return
        username = str(data.get("username", "")).strip()
        display_name = str(data.get("display_name", "")).strip() or username
        password = str(data.get("password", ""))
        if not re.fullmatch(USERNAME_RE, username):
            self._error(HTTPStatus.BAD_REQUEST, "用户名需为 2–24 位字母、数字、下划线、点或短横线")
            return
        if not (MIN_DISPLAY_LENGTH <= len(display_name) <= MAX_DISPLAY_LENGTH):
            self._error(HTTPStatus.BAD_REQUEST, "显示名称长度需为 1–32 个字符")
            return
        if len(password) < MIN_PASSWORD_LENGTH:
            self._error(HTTPStatus.BAD_REQUEST, f"密码至少 {MIN_PASSWORD_LENGTH} 位")
            return
        if len(password) > 128:
            self._error(HTTPStatus.BAD_REQUEST, "密码过长")
            return
        try:
            user = self.state.db.create_user(username, display_name, password, "member")
        except DuplicateUserError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
            return
        token = create_token(user["id"], self.state.config.secret, self.state.config.session_days)
        headers = {
            "Set-Cookie": (
                f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; "
                f"Max-Age={self.state.config.session_days * 86400}"
            )
        }
        self._send_json(
            201,
            {"user": user, "token": token, "room_name": self.state.config.room_name},
            headers,
        )

    def _handle_admin_create_user(self) -> None:
        admin = self._require_admin()
        if not admin:
            return
        data = self._read_json()
        if data is None:
            return
        username = str(data.get("username", "")).strip()
        display_name = str(data.get("display_name", "")).strip() or username
        password = str(data.get("password", ""))
        role = str(data.get("role", "member")).strip() or "member"
        if not re.fullmatch(USERNAME_RE, username):
            self._error(HTTPStatus.BAD_REQUEST, "用户名需为 2–24 位字母、数字、下划线、点或短横线")
            return
        if not (MIN_DISPLAY_LENGTH <= len(display_name) <= MAX_DISPLAY_LENGTH):
            self._error(HTTPStatus.BAD_REQUEST, "显示名称长度需为 1–32 个字符")
            return
        if len(password) < MIN_PASSWORD_LENGTH:
            self._error(HTTPStatus.BAD_REQUEST, f"密码至少 {MIN_PASSWORD_LENGTH} 位")
            return
        if len(password) > 128:
            self._error(HTTPStatus.BAD_REQUEST, "密码过长")
            return
        if role not in ("admin", "member"):
            self._error(HTTPStatus.BAD_REQUEST, "角色只能是 admin 或 member")
            return
        try:
            user = self.state.db.create_user(username, display_name, password, role)
        except DuplicateUserError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
            return
        self._send_json(201, {"user": user})

    # ---- 代理心跳在线 ----

    def _handle_presence(self) -> None:
        auth = self._require_auth()
        if not auth:
            return
        user, via_bearer = auth
        if not self._require_csrf(via_bearer):
            return
        data = self._read_json()
        if data is None:
            return
        if data.get("offline"):
            self.state.heartbeat_remove(user["id"])
        else:
            try:
                ttl = float(data.get("ttl", 75.0))
            except (TypeError, ValueError):
                self._error(HTTPStatus.BAD_REQUEST, "ttl 必须是数字")
                return
            if not (1.0 <= ttl <= 300.0):
                self._error(HTTPStatus.BAD_REQUEST, "ttl 必须在 1–300 秒之间")
                return
            self.state.heartbeat(user["id"], ttl)
        self._send_json(200, self.state.presence_payload(user["id"]))

    # ---- 聊天室（房间） ----

    def _handle_create_room(self) -> None:
        auth = self._require_auth()
        if not auth:
            return
        user, via_bearer = auth
        if not self._require_csrf(via_bearer):
            return
        data = self._read_json()
        if data is None:
            return
        name = str(data.get("name", "")).strip()
        if not name:
            self._error(HTTPStatus.BAD_REQUEST, "聊天室名称不能为空")
            return
        if len(name) > MAX_ROOM_NAME_LENGTH:
            self._error(HTTPStatus.BAD_REQUEST, f"聊天室名称不能超过 {MAX_ROOM_NAME_LENGTH} 个字符")
            return
        try:
            room = self.state.db.create_room(name, user["id"])
        except DuplicateRoomError as exc:
            self._error(HTTPStatus.CONFLICT, str(exc))
            return
        self._send_json(201, {"room": room})

    @staticmethod
    def _room_id_from_value(raw: object) -> int | None:
        if raw in (None, ""):
            return 1
        try:
            room_id = int(str(raw))
        except (TypeError, ValueError):
            return None
        return room_id if room_id > 0 else None

    # ---- 语音识别（语音输入） ----

    def _handle_stt(self) -> None:
        auth = self._require_auth()
        if not auth:
            return
        _, via_bearer = auth
        if not self._require_csrf(via_bearer):
            return
        if not self.state.stt.available:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, "语音识别模型未就绪")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            self._error(HTTPStatus.BAD_REQUEST, "缺少音频数据")
            return
        if length > MAX_STT_BYTES:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "音频过大（最多 10 MB）")
            return
        data = self.rfile.read(length)
        try:
            text = self.state.stt.recognize_wav(data)
        except ValueError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        except SttUnavailable as exc:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, str(exc))
            return
        self._send_json(200, {"text": text})

    # ---- 消息 ----

    def _handle_list_messages(self, query: dict[str, list[str]]) -> None:
        auth = self._require_auth()
        if not auth:
            return
        user, _ = auth
        room_id = self._room_id_from_value((query.get("room_id") or ["1"])[0])
        if room_id is None:
            self._error(HTTPStatus.BAD_REQUEST, "room_id 无效")
            return
        if not self.state.db.get_room(room_id):
            self._error(HTTPStatus.NOT_FOUND, "聊天室不存在")
            return
        try:
            limit = int((query.get("limit") or ["50"])[0])
            before_raw = (query.get("before_id") or [""])[0]
            after_raw = (query.get("after_id") or [""])[0]
            wait_raw = (query.get("wait") or [""])[0]
            before_id = int(before_raw) if before_raw else None
            after_id = int(after_raw) if after_raw else None
            wait_seconds = float(wait_raw) if wait_raw else 0.0
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "分页参数无效")
            return
        if wait_seconds < 0 or wait_seconds > 30:
            self._error(HTTPStatus.BAD_REQUEST, "wait 必须在 0–30 秒之间")
            return
        if wait_seconds > 0 and after_id is None:
            self._error(HTTPStatus.BAD_REQUEST, "wait 需要同时提供 after_id")
            return

        timed_out = False
        if wait_seconds > 0:
            started = time.monotonic()
            with self.state.cond:
                version = self.state.version
            messages, has_more = self.state.db.list_messages(
                limit=limit, before_id=before_id, after_id=after_id, room_id=room_id
            )
            while not messages:
                remaining = wait_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    timed_out = True
                    break
                with self.state.cond:
                    if self.state.version == version:
                        self.state.cond.wait(timeout=remaining)
                    version = self.state.version
                messages, has_more = self.state.db.list_messages(
                    limit=limit, before_id=before_id, after_id=after_id, room_id=room_id
                )
        else:
            messages, has_more = self.state.db.list_messages(
                limit=limit, before_id=before_id, after_id=after_id, room_id=room_id
            )
        self._send_json(
            200,
            {
                "messages": annotate_mentions_me(messages, user["id"]),
                "has_more": has_more,
                "max_id": self.state.db.max_message_id(room_id),
                "room_id": room_id,
                "timed_out": timed_out,
            },
        )

    def _handle_create_message(self) -> None:
        auth = self._require_auth()
        if not auth:
            return
        user, via_bearer = auth
        if not self._require_csrf(via_bearer):
            return
        data = self._read_json()
        if data is None:
            return
        text = str(data.get("text", ""))
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            self._error(HTTPStatus.BAD_REQUEST, "消息不能为空")
            return
        if len(text) > MAX_MESSAGE_CHARS:
            self._error(HTTPStatus.BAD_REQUEST, f"消息不能超过 {MAX_MESSAGE_CHARS} 字")
            return
        client_id = data.get("client_id")
        if client_id is not None:
            client_id = str(client_id).strip()[:64] or None
        room_id = self._room_id_from_value(data.get("room_id"))
        if room_id is None:
            self._error(HTTPStatus.BAD_REQUEST, "room_id 无效")
            return
        if not self.state.db.get_room(room_id):
            self._error(HTTPStatus.NOT_FOUND, "聊天室不存在")
            return
        explicit_mentions = data.get("mentions")
        if explicit_mentions is not None:
            if not isinstance(explicit_mentions, list) or len(explicit_mentions) > 50:
                self._error(HTTPStatus.BAD_REQUEST, "mentions 必须是最多 50 个用户名的数组")
                return
        try:
            mention_ids = resolve_mentions(text, self.state.db.list_users(), explicit_mentions)
        except ValueError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        message, created = self.state.db.create_message(
            user["id"], text, client_id, mention_ids, room_id=room_id
        )
        annotate_mentions_me([message], user["id"])
        if created:
            self.state.notify()
        self._send_json(201 if created else 200, {"message": message, "created": created})

    # ---- SSE ----

    def _handle_events(self, query: dict[str, list[str]]) -> None:
        auth = self._require_auth()
        if not auth:
            return
        user, _ = auth
        room_id = self._room_id_from_value((query.get("room_id") or ["1"])[0])
        if room_id is None:
            self._error(HTTPStatus.BAD_REQUEST, "room_id 无效")
            return
        if not self.state.db.get_room(room_id):
            self._error(HTTPStatus.NOT_FOUND, "聊天室不存在")
            return
        try:
            after_raw = (query.get("after_id") or [""])[0]
            if not after_raw:
                after_raw = self.headers.get("Last-Event-ID", "").strip()
            last_id = int(after_raw) if after_raw else self.state.db.max_message_id(room_id)
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "after_id 无效")
            return

        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.end_headers()

        def write_chunk(payload: bytes) -> bool:
            try:
                self.wfile.write(payload)
                self.wfile.flush()
                return True
            except (BrokenPipeError, ConnectionResetError, OSError):
                return False

        def send_event(event: str, data: dict, event_id: int | None = None) -> bool:
            lines = []
            if event_id is not None:
                lines.append(f"id: {event_id}")
            lines.append(f"event: {event}")
            lines.append("data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            return write_chunk(("\n".join(lines) + "\n\n").encode("utf-8"))

        if not write_chunk(b"retry: 2000\n\n"):
            return
        self.state.presence_add(user["id"])
        seen_version = -1
        try:
            if not send_event("presence", self.state.presence_payload(user["id"])):
                return
            while not getattr(self.server, "stop_event", threading.Event()).is_set():
                with self.state.cond:
                    version_before = self.state.version
                messages, _ = self.state.db.list_messages(after_id=last_id, limit=200, room_id=room_id)
                for message in messages:
                    annotate_mentions_me([message], user["id"])
                    if not send_event("message", {"message": message}, message["id"]):
                        return
                    last_id = message["id"]
                with self.state.cond:
                    current_version = self.state.version
                if current_version != seen_version:
                    seen_version = current_version
                    if not send_event("presence", self.state.presence_payload(user["id"])):
                        return
                if current_version == version_before and not messages:
                    with self.state.cond:
                        if self.state.version == current_version:
                            self.state.cond.wait(timeout=15)
                            timed_out = self.state.version == current_version
                        else:
                            timed_out = False
                    if timed_out:
                        if not write_chunk(b": ping\n\n"):
                            return
        finally:
            self.state.presence_remove(user["id"])

    # ---- 内嵌 SSE 之外的兜底 ----

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_bytes(204, b"", "text/plain; charset=utf-8", {"Allow": "GET, POST, HEAD, OPTIONS"})


def build_server(config: Config) -> tuple[ChatHTTPServer, ChatState]:
    state = ChatState(config)
    server = ChatHTTPServer((config.host, config.port), state)
    return server, state


def build_https_server(config: Config, state: ChatState) -> ChatHTTPServer:
    """在 CHAT_HTTPS_PORT 上提供 HTTPS（自签名证书），让浏览器进入安全上下文以启用麦克风。"""
    cert, key = ensure_self_signed_cert(
        Path(config.tls_cert),
        Path(config.tls_key),
        san=config.tls_san,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=str(cert), keyfile=str(key))
    server = ChatHTTPServer((config.host, config.https_port), state)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="agent-chatroom 聊天室服务")
    parser.add_argument("--host", default=None, help="监听地址（默认取 CHAT_HOST，否则 127.0.0.1）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（默认取 CHAT_PORT，否则 8787）")
    parser.add_argument("--data-dir", default=None, help="数据目录（默认取 CHAT_DATA_DIR，否则 ./data）")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    config = Config.from_env(host=args.host, port=args.port, data_dir=args.data_dir)
    server, state = build_server(config)
    host, port = server.server_address[:2]
    print(f"agent-chatroom 已启动：http://{host}:{port}", flush=True)
    print(f"数据文件：{config.db_path}", flush=True)
    https_server: ChatHTTPServer | None = None
    if config.https_port:
        try:
            https_server = build_https_server(config, state)
            https_server.quiet = True
            print(
                f"HTTPS 已启用：https://{host}:{config.https_port}（自签名证书 {config.tls_cert}）",
                flush=True,
            )
        except (TlsUnavailable, OSError, ssl.SSLError) as exc:
            print(f"[警告] HTTPS 启动失败，语音输入将不可用（需 HTTPS 安全上下文）：{exc}", flush=True)
            https_server = None
    if state.generated_admin_password is None and state.db.count_users() == 1:
        admin = state.db.list_users()[0]
        print(f"当前账号：{admin['username']}（{admin['role']}）", flush=True)
    if https_server is not None:
        threading.Thread(
            target=https_server.serve_forever,
            kwargs={"poll_interval": 0.3},
            daemon=True,
            name="chatroom-https",
        ).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n正在停止…", flush=True)
    finally:
        server.server_close()
        if https_server is not None:
            https_server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
