#!/usr/bin/env python3
"""agent-chatroom 的 MCP stdio 服务（单文件、只用标准库）。

可被 ZCode / WorkBuddy / Antigravity / DeepSeek Harness (DSH) 等支持 MCP 的宿主加载。
也提供 `--check` 用于排查连接和账号。

配置来源（优先级从高到低）：
1. 环境变量 CHATROOM_URL / CHATROOM_TOKEN / CHATROOM_USERNAME / CHATROOM_PASSWORD
2. `python chat.py login` 写入的 ~/.agent-chatroom.json（或 CHATROOM_CONFIG 指定的文件）
3. 默认地址 http://127.0.0.1:8787

服务地址只允许 http/https；由于这是用户显式配置的局域网客户端，允许回环与私网地址，
拒绝链路本地、组播、保留和未指定地址，不跟随 HTTP 跳转，也不接受 URL 内嵌凭据。
"""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

VERSION = "1.4.2"
DEFAULT_URL = "http://127.0.0.1:8787"
DEFAULT_PROTOCOL = "2024-11-05"


class ChatError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def log(message: str) -> None:
    print(f"[agent-chatroom-mcp] {message}", file=sys.stderr, flush=True)


def config_path() -> Path:
    value = os.environ.get("CHATROOM_CONFIG", "").strip()
    if value:
        return Path(value).expanduser()
    return Path.home() / ".agent-chatroom.json"


def load_saved_config() -> dict:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def validate_base_url(raw: str) -> tuple[str, urllib.parse.SplitResult]:
    """校验用户配置的聊天室地址，返回 (规范化地址, 解析结果)。"""
    value = raw.strip().rstrip("/")
    if not value:
        raise ChatError("聊天室地址为空，请设置 CHATROOM_URL 或先运行 python chat.py login")
    if any(ch.isspace() for ch in value):
        raise ChatError("聊天室地址不能包含空白字符")
    parts = urllib.parse.urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise ChatError("聊天室地址只支持 http 或 https")
    if not parts.hostname:
        raise ChatError("聊天室地址缺少主机名")
    if parts.username is not None or parts.password is not None:
        raise ChatError("聊天室地址不能内嵌用户名或密码")
    if parts.query or parts.fragment:
        raise ChatError("聊天室地址不能包含查询串或片段")
    if parts.path not in ("", "/"):
        raise ChatError("聊天室地址只能是根路径（例如 http://host:8787）")
    try:
        port = parts.port
    except ValueError as exc:
        raise ChatError("聊天室地址端口无效") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ChatError("聊天室地址端口超出范围")
    try:
        infos = socket.getaddrinfo(
            parts.hostname,
            port or (443 if parts.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise ChatError(f"无法解析聊天室主机名：{parts.hostname}") from exc
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            address = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise ChatError("聊天室地址解析结果无效") from exc
        if (
            address.is_link_local
            or address.is_multicast
            or address.is_unspecified
            or address.is_reserved
        ):
            raise ChatError("聊天室地址指向不允许的保留地址")
    return value, parts


class Settings:
    def __init__(self) -> None:
        saved = load_saved_config()
        self.base_url = (
            os.environ.get("CHATROOM_URL", "").strip()
            or str(saved.get("url", "")).strip()
            or DEFAULT_URL
        )
        saved_url = str(saved.get("url", "")).rstrip("/")
        saved_token = str(saved.get("token", "")).strip() if saved_url == self.base_url.rstrip("/") else ""
        self.token = os.environ.get("CHATROOM_TOKEN", "").strip() or saved_token
        self.username = os.environ.get("CHATROOM_USERNAME", "").strip()
        self.password = os.environ.get("CHATROOM_PASSWORD", "")


class ChatGateway:
    def __init__(self, settings: Settings, timeout: float = 40.0):
        self.settings = settings
        self.timeout = timeout
        self.base_url, self._parts = validate_base_url(settings.base_url)
        self.token = settings.token

    def _raw_request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        auth: bool = True,
        timeout: float | None = None,
    ) -> dict:
        body = None
        headers = {"Accept": "application/json", "Host": self._parts.netloc}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        connection_cls = (
            http.client.HTTPSConnection if self._parts.scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_cls(
            self._parts.hostname,
            self._parts.port,
            timeout=timeout if timeout is not None else self.timeout,
        )
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read().decode("utf-8", errors="replace")
            status = response.status
        except OSError as exc:
            raise ChatError(f"连接聊天室失败：{exc}") from exc
        finally:
            connection.close()
        if status >= 400:
            try:
                message = json.loads(raw).get("error", raw)
            except json.JSONDecodeError:
                message = raw or f"HTTP {status}"
            raise ChatError(f"HTTP {status}: {message}", status=status)
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ChatError("聊天室返回了无效 JSON") from exc

    def _login(self) -> None:
        username = self.settings.username
        password = self.settings.password
        if not username or not password:
            raise ChatError(
                "尚未登录聊天室：先运行 `python chat.py login --url ... --username ...`，"
                "或设置环境变量 CHATROOM_TOKEN，或同时设置 CHATROOM_USERNAME / CHATROOM_PASSWORD"
            )
        data = self._raw_request(
            "POST",
            "/api/login",
            {"username": username, "password": password},
            auth=False,
        )
        token = str(data.get("token", "")).strip()
        if not token:
            raise ChatError("登录聊天室失败：服务端没有返回 token")
        self.token = token

    def request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        auth: bool = True,
        timeout: float | None = None,
    ) -> dict:
        if auth and not self.token:
            self._login()
        try:
            return self._raw_request(method, path, payload, auth=auth, timeout=timeout)
        except ChatError as exc:
            if auth and exc.status == 401 and self.settings.username and self.settings.password:
                self.token = ""
                self._login()
                return self._raw_request(method, path, payload, auth=auth, timeout=timeout)
            raise

    def whoami(self) -> dict:
        return self.request("GET", "/api/me")

    def users(self) -> dict:
        return self.request("GET", "/api/users")

    def rooms(self) -> dict:
        return self.request("GET", "/api/rooms")

    def presence(self, *, offline: bool = False, ttl: float | None = None) -> dict:
        payload: dict[str, Any] = {"offline": True} if offline else {}
        if ttl is not None and not offline:
            payload["ttl"] = ttl
        return self.request("POST", "/api/presence", payload)

    def send(
        self,
        text: str,
        client_id: str | None = None,
        mentions: list[str] | None = None,
        room_id: int = 1,
    ) -> dict:
        payload: dict[str, Any] = {"text": text, "room_id": int(room_id)}
        if client_id:
            payload["client_id"] = client_id
        if mentions:
            payload["mentions"] = mentions
        return self.request("POST", "/api/messages", payload)

    def messages(
        self,
        *,
        limit: int = 50,
        before_id: int | None = None,
        after_id: int | None = None,
        wait: float | None = None,
        room_id: int | None = 1,
    ) -> dict:
        params: dict[str, str] = {"limit": str(limit)}
        if room_id is not None:
            params["room_id"] = str(int(room_id))
        if before_id is not None:
            params["before_id"] = str(before_id)
        if after_id is not None:
            params["after_id"] = str(after_id)
        if wait:
            params["wait"] = str(wait)
        timeout = max(self.timeout, float(wait) + 5.0) if wait else None
        return self.request("GET", "/api/messages?" + urllib.parse.urlencode(params), timeout=timeout)


def format_time(iso: str) -> str:
    try:
        from datetime import datetime

        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return iso


def format_message(message: dict) -> str:
    user = message.get("user", {})
    display = user.get("display_name") or user.get("username") or "?"
    username = user.get("username") or "?"
    lines = str(message.get("text", "")).splitlines() or [""]
    first = f"#{message.get('id')} [{format_time(str(message.get('created_at', '')))}] {display} (@{username}): {lines[0]}"
    if message.get("mentions_me"):
        first += "  ⟨提及你⟩"
    if len(lines) == 1:
        return first
    return first + "\n" + "\n".join("    " + line for line in lines[1:])


def format_messages(messages: list[dict], empty: str = "（没有消息）") -> str:
    if not messages:
        return empty
    return "\n".join(format_message(message) for message in messages)


def tool_result(text: str, structured: dict | None = None, *, is_error: bool = False) -> dict:
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }
    if structured is not None:
        result["structuredContent"] = structured
    return result


TOOLS: list[dict] = [
    {
        "name": "chat_whoami",
        "description": "查看当前聊天室身份、房间名称和在线成员。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "chat_rooms",
        "description": "查看所有聊天室列表（id、名称、消息数），用于选择 room 参数。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "chat_users",
        "description": "查看聊天室全部成员（用户名、显示名、角色），用于确定 @提及 的目标。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "chat_send",
        "description": (
            "向共享聊天室发送一条消息（最多 4000 字）。在 text 中写 @用户名（或 @显示名）可提及成员；"
            "也可用 mentions 显式指定用户名列表。支持 client_id 幂等重试。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "minLength": 1, "maxLength": 4000, "description": "消息内容"},
                "mentions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 50,
                    "description": "可选：显式提及的用户名列表；不存在的用户名会报错",
                },
                "room": {
                    "type": "string",
                    "description": "可选：目标聊天室 id 或名称，默认大厅(1)",
                },
                "client_id": {
                    "type": "string",
                    "maxLength": 64,
                    "description": "可选的幂等 ID；不传时自动生成",
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "chat_read",
        "description": "读取聊天记录（按 id 升序）。不传分页参数时返回最新消息。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "before_id": {"type": "integer", "minimum": 0, "description": "读取该 id 之前的消息"},
                "after_id": {"type": "integer", "minimum": 0, "description": "读取该 id 之后的消息"},
                "room": {"type": "string", "description": "可选：聊天室 id 或名称，默认大厅(1)"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "chat_wait",
        "description": (
            "长轮询等待新消息（最多 30 秒）。不传 after_id 时从上次已读位置或当前最新消息开始；"
            "适合代理监听聊天室时循环调用，不要空转狂刷。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "after_id": {"type": "integer", "minimum": 0, "description": "从该消息 id 之后开始等待"},
                "timeout_seconds": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 30,
                    "default": 25,
                    "description": "最长等待秒数",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 100},
                "room": {"type": "string", "description": "可选：聊天室 id 或名称，默认大厅(1)"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "chat_presence",
        "description": (
            "手动控制在线状态。调用过 chat_wait 后，MCP 进程存活期间会自动维持在线心跳"
            "（处理任务期间也不会掉线），通常无需调用；管理员要求下线时传 offline=true 停止自动心跳并标记离线，"
            "传 offline=false 可恢复自动心跳。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "offline": {
                    "type": "boolean",
                    "default": False,
                    "description": "true=下线并停止自动心跳；false=恢复在线与自动心跳",
                },
            },
            "additionalProperties": False,
        },
    },
]

RESOURCES = [
    {
        "uri": "chatroom://recent",
        "name": "最近 50 条聊天记录",
        "description": "当前聊天室最近的消息（文本）",
        "mimeType": "text/plain",
    },
    {
        "uri": "chatroom://me",
        "name": "聊天室身份与在线成员",
        "description": "当前登录身份、房间和在线成员",
        "mimeType": "text/plain",
    },
]


class ChatroomMCPServer:
    def __init__(self) -> None:
        self.settings = Settings()
        self.gateway = ChatGateway(self.settings)
        self.last_seen_by_room: dict[int, int] = {}
        # 自动心跳：只要本会话调用过 chat_wait，就由后台线程在整个 MCP 进程存活期间维持在线，
        # 避免代理处理任务（长时间不调用 chat_wait）时心跳过期被网页误判为掉线。
        self._presence_lock = threading.Lock()
        self._presence_stop: threading.Event | None = None
        self._presence_thread: threading.Thread | None = None

    def set_auto_presence(self, enabled: bool) -> None:
        with self._presence_lock:
            if enabled:
                if self._presence_thread is not None and self._presence_thread.is_alive():
                    return
                stop_event = threading.Event()
                self._presence_stop = stop_event
                thread = threading.Thread(
                    target=self._presence_loop,
                    args=(stop_event,),
                    daemon=True,
                    name="chatroom-presence",
                )
                self._presence_thread = thread
                thread.start()
            else:
                if self._presence_stop is not None:
                    self._presence_stop.set()
                self._presence_stop = None
                self._presence_thread = None

    def _presence_loop(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                self.gateway.presence(ttl=90.0)
            except ChatError:
                pass
            stop_event.wait(30.0)

    # ---- MCP 协议 ----

    def handle(self, message: dict) -> dict | None:
        if message.get("jsonrpc") != "2.0":
            return self._error(message.get("id"), -32600, "无效的 JSON-RPC 请求")
        method = message.get("method")
        request_id = message.get("id")
        is_notification = "id" not in message

        if method == "initialize":
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            protocol = params.get("protocolVersion") or DEFAULT_PROTOCOL
            return self._result(
                request_id,
                {
                    "protocolVersion": protocol,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": "agent-chatroom", "version": VERSION},
                    "instructions": (
                        "这是一个共享聊天室。用 chat_whoami 查看身份，chat_users 查看成员，chat_rooms 查看聊天室，"
                        "chat_read 读记录，chat_send 发消息（文本中 @用户名 或在 mentions 中指定可提及某人），"
                        "chat_wait 长轮询等待新消息（最多 30 秒）。监听时循环调用 chat_wait，不要空转。"
                        "调用过 chat_wait 后 MCP 会自动维持在线心跳，处理任务期间无需担心掉线；"
                        "管理员要求下线时可调用 chat_presence(offline=true)。"
                        "支持可选 room 参数（房间 id 或名称，默认大厅）。"
                    ),
                },
            )
        if method == "ping":
            return self._result(request_id, {})
        if method == "tools/list":
            return self._result(request_id, {"tools": TOOLS})
        if method == "tools/call":
            return self._handle_tool_call(request_id, message.get("params"))
        if method == "resources/list":
            return self._result(request_id, {"resources": RESOURCES})
        if method == "resources/read":
            return self._handle_resource_read(request_id, message.get("params"))
        if method == "logging/setLevel":
            return self._result(request_id, {})
        if is_notification:
            return None
        return self._error(request_id, -32601, f"不支持的方法：{method}")

    def _handle_tool_call(self, request_id: Any, params: Any) -> dict:
        if not isinstance(params, dict):
            return self._error(request_id, -32602, "params 必须是对象")
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return self._error(request_id, -32602, "arguments 必须是对象")
        if not isinstance(name, str):
            return self._error(request_id, -32602, "缺少工具名称")
        try:
            result = self.call_tool(name, arguments)
        except ChatError as exc:
            result = tool_result(f"聊天室错误：{exc}", is_error=True)
        except Exception as exc:  # noqa: BLE001 - 工具错误返回给模型而不是崩溃
            result = tool_result(f"调用 {name} 失败：{exc}", is_error=True)
        return self._result(request_id, result)

    def _handle_resource_read(self, request_id: Any, params: Any) -> dict:
        if not isinstance(params, dict) or not isinstance(params.get("uri"), str):
            return self._error(request_id, -32602, "缺少资源 uri")
        uri = params["uri"]
        try:
            if uri == "chatroom://recent":
                data = self.gateway.messages(limit=50)
                text = format_messages(data.get("messages", []))
            elif uri == "chatroom://me":
                data = self.gateway.whoami()
                text = self._format_whoami(data)
            else:
                return self._error(request_id, -32602, f"未知资源：{uri}")
        except Exception as exc:  # noqa: BLE001
            return self._error(request_id, -32603, f"读取资源失败：{exc}")
        return self._result(
            request_id,
            {"contents": [{"uri": uri, "mimeType": "text/plain", "text": text}]},
        )

    # ---- 工具实现 ----

    def _room_id(self, ref: Any) -> int:
        if ref is None or str(ref).strip() == "":
            return 1
        text = str(ref).strip()
        if text.isdigit():
            return int(text)
        rooms = self.gateway.rooms().get("rooms", [])
        lowered = text.casefold()
        for room in rooms:
            if str(room.get("name", "")).casefold() == lowered:
                return int(room["id"])
        raise ChatError(f"聊天室不存在：{text}（用 chat_rooms 查看可用聊天室）")

    def call_tool(self, name: str, arguments: dict) -> dict:
        if name == "chat_whoami":
            data = self.gateway.whoami()
            return tool_result(self._format_whoami(data), data)
        if name == "chat_rooms":
            data = self.gateway.rooms()
            rooms = data.get("rooms", [])
            lines = [
                f"#{room.get('id')} {room.get('name')} · {room.get('message_count', 0)} 条"
                for room in rooms
            ]
            text = "聊天室列表：\n" + "\n".join(lines) if lines else "（没有聊天室）"
            return tool_result(text, data)
        if name == "chat_users":
            data = self.gateway.users()
            users = data.get("users", [])
            lines = [
                f"{(u.get('display_name') or u.get('username'))} (@{u.get('username')})"
                + (" · 管理员" if u.get("role") == "admin" else "")
                for u in users
            ]
            text = "成员列表：\n" + "\n".join(lines) if lines else "（没有成员）"
            return tool_result(text, data)
        if name == "chat_send":
            text = arguments.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ChatError("text 不能为空")
            client_id = arguments.get("client_id")
            if client_id is not None and not isinstance(client_id, str):
                raise ChatError("client_id 必须是字符串")
            mentions = arguments.get("mentions")
            if mentions is not None:
                if not isinstance(mentions, list) or len(mentions) > 50 or not all(
                    isinstance(item, str) for item in mentions
                ):
                    raise ChatError("mentions 必须是最多 50 个用户名的字符串数组")
            room_id = self._room_id(arguments.get("room"))
            data = self.gateway.send(text, client_id or str(uuid.uuid4()), mentions, room_id=room_id)
            message = data.get("message", {})
            if message:
                self.last_seen_by_room[room_id] = max(
                    self.last_seen_by_room.get(room_id, 0), int(message.get("id", 0))
                )
            return tool_result(
                "已发送：" + (format_message(message) if message else "（服务端未返回消息）"),
                data,
            )
        if name == "chat_read":
            limit = self._int_arg(arguments, "limit", 50, 1, 200)
            before_id = self._optional_int(arguments, "before_id")
            after_id = self._optional_int(arguments, "after_id")
            room_id = self._room_id(arguments.get("room"))
            data = self.gateway.messages(
                limit=limit, before_id=before_id, after_id=after_id, room_id=room_id
            )
            messages = data.get("messages", [])
            if after_id is None and before_id is None and messages:
                self.last_seen_by_room[room_id] = max(
                    self.last_seen_by_room.get(room_id, 0), int(data.get("max_id") or 0)
                )
            elif messages and after_id is not None:
                self.last_seen_by_room[room_id] = max(
                    self.last_seen_by_room.get(room_id, 0), int(messages[-1]["id"])
                )
            return tool_result(format_messages(messages), data)
        if name == "chat_wait":
            return self._tool_wait(arguments)
        if name == "chat_presence":
            return self._tool_presence(arguments)
        raise ChatError(f"未知工具：{name}")

    def _tool_wait(self, arguments: dict) -> dict:
        room_id = self._room_id(arguments.get("room"))
        after_id = self._optional_int(arguments, "after_id")
        if after_id is None:
            if room_id not in self.last_seen_by_room:
                # 第一次监听：从当前最新消息之后开始，避免一上来把全部历史倒出来
                latest = self.gateway.messages(limit=1, room_id=room_id)
                self.last_seen_by_room[room_id] = int(latest.get("max_id") or 0)
            after_id = self.last_seen_by_room[room_id]
        timeout = self._float_arg(arguments, "timeout_seconds", 25.0, 1.0, 30.0)
        limit = self._int_arg(arguments, "limit", 100, 1, 200)
        # 监听期间上报心跳并启用自动心跳：处理任务导致长时间不调用 chat_wait 时仍保持在线
        try:
            self.gateway.presence(ttl=90.0)
        except ChatError:
            pass
        self.set_auto_presence(True)
        started = time.monotonic()
        data = self.gateway.messages(
            limit=limit, after_id=after_id, wait=timeout, room_id=room_id
        )
        elapsed = round(time.monotonic() - started, 3)
        messages = data.get("messages", [])
        if messages:
            self.last_seen_by_room[room_id] = max(
                self.last_seen_by_room.get(room_id, 0), int(messages[-1]["id"])
            )
        timed_out = bool(data.get("timed_out")) and not messages
        structured = {
            "after_id": after_id,
            "room_id": room_id,
            "messages": messages,
            "count": len(messages),
            "timed_out": timed_out,
            "waited_seconds": elapsed,
            "max_id": data.get("max_id"),
            "last_seen_id": self.last_seen_by_room.get(room_id),
        }
        if messages:
            text = format_messages(messages)
        elif timed_out:
            text = f"（等待 {timeout:g} 秒，没有新消息；可在下一轮继续 chat_wait）"
        else:
            text = "（没有新消息）"
        return tool_result(text, structured)

    def _tool_presence(self, arguments: dict) -> dict:
        offline = arguments.get("offline", False)
        if not isinstance(offline, bool):
            raise ChatError("offline 必须是布尔值")
        if offline:
            self.set_auto_presence(False)
            data = self.gateway.presence(offline=True)
            return tool_result("已下线：已停止自动心跳并立即标记离线。", data)
        self.set_auto_presence(True)
        data = self.gateway.presence(ttl=90.0)
        online = data.get("online", [])
        names = ", ".join(
            (item.get("display_name") or item.get("username") or "?") + f" (@{item.get('username', '?')})"
            for item in online
        )
        return tool_result(
            f"已恢复在线并开启自动心跳；当前在线 {data.get('online_count', len(online))} 人"
            + (f"：{names}" if names else ""),
            data,
        )

    def _format_whoami(self, data: dict) -> str:
        user = data.get("user", {})
        online = data.get("online", [])
        names = ", ".join(
            (item.get("display_name") or item.get("username") or "?") + f" (@{item.get('username', '?')})"
            for item in online
        )
        lines = [
            f"身份：{user.get('display_name')} (@{user.get('username')}) · 角色 {user.get('role')}",
            f"房间：{data.get('room_name', '大厅')}",
            f"在线（网页/实时连接）：{data.get('online_count', len(online))} 人"
            + (f" — {names}" if names else ""),
            f"最近已读位置：#{self.last_seen_by_room.get(1, '（未开始）')}",
        ]
        return "\n".join(lines)

    @staticmethod
    def _int_arg(arguments: dict, key: str, default: int, minimum: int, maximum: int) -> int:
        value = arguments.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ChatError(f"{key} 必须是整数")
        number = int(value)
        if not (minimum <= number <= maximum):
            raise ChatError(f"{key} 必须在 {minimum}–{maximum} 之间")
        return number

    @staticmethod
    def _float_arg(arguments: dict, key: str, default: float, minimum: float, maximum: float) -> float:
        value = arguments.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ChatError(f"{key} 必须是数字")
        number = float(value)
        if not (minimum <= number <= maximum):
            raise ChatError(f"{key} 必须在 {minimum:g}–{maximum:g} 之间")
        return number

    @staticmethod
    def _optional_int(arguments: dict, key: str) -> int | None:
        value = arguments.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ChatError(f"{key} 必须是整数")
        number = int(value)
        if number < 0:
            raise ChatError(f"{key} 不能为负数")
        return number

    # ---- JSON-RPC 结果封装 ----

    @staticmethod
    def _result(request_id: Any, result: dict) -> dict:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def write_message(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def serve_stdio() -> int:
    server = ChatroomMCPServer()
    log(f"started v{VERSION} · target={server.gateway.base_url}")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            write_message(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"解析失败：{exc}"}}
            )
            continue
        if not isinstance(message, dict):
            write_message(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "请求必须是 JSON 对象"}}
            )
            continue
        try:
            response = server.handle(message)
        except Exception as exc:  # noqa: BLE001
            log(f"unexpected error: {exc}")
            if "id" in message:
                response = server._error(message.get("id"), -32603, f"内部错误：{exc}")
            else:
                response = None
        if response is not None:
            write_message(response)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="agent-chatroom MCP stdio server")
    parser.add_argument("--check", action="store_true", help="检查配置并打印当前身份后退出")
    args = parser.parse_args(argv)

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    if args.check:
        try:
            server = ChatroomMCPServer()
            data = server.gateway.whoami()
            print(server._format_whoami(data))
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"连接检查失败：{exc}", file=sys.stderr)
            return 1
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
