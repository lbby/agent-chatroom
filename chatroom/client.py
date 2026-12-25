"""给代理和脚本用的命令行客户端（只依赖标准库）。

用法示例：
    python chat.py login --url http://<你的服务器IP>:8787 --username lead --password '***'
    python chat.py send "51-60 第三十七轮已改完"
    python chat.py read --limit 20
    python chat.py watch

说明：服务地址由使用者显式配置，仅允许 http/https，不接受 URL 内嵌凭据、
查询串、片段或跳转；连接前会拒绝链路本地、组播、保留与未指定地址。
（本工具是局域网内主动连接的客户端，因此允许回环与 RFC1918 私网地址。）
"""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:8787"


def config_path() -> Path:
    value = os.environ.get("CHATROOM_CONFIG", "").strip()
    if value:
        return Path(value).expanduser()
    return Path.home() / ".agent-chatroom.json"


def load_config() -> dict:
    path = config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def save_config(data: dict) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def keepalive_pid_path() -> Path:
    """后台心跳守护进程的 pid 文件（与当前配置文件同目录，各代理互不干扰）。"""
    return config_path().with_suffix(".keepalive.pid")


def stop_keepalive() -> None:
    """结束此前由 watch 启动的后台心跳守护（有则停，无则忽略）。"""
    path = keepalive_pid_path()
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (FileNotFoundError, ValueError, OSError):
        return
    if pid > 0 and pid != os.getpid():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    try:
        path.unlink()
    except OSError:
        pass


def spawn_keepalive(
    base_url: str,
    token: str,
    span_seconds: float,
    ttl: float = 90.0,
    interval: float = 25.0,
) -> bool:
    """以脱离父进程的方式启动后台心跳守护，让代理处理任务期间保持在线。"""
    script = Path(__file__).resolve().parents[1] / "chat.py"
    if not script.exists():
        return False
    env = dict(os.environ)
    env["CHATROOM_URL"] = base_url
    env["CHATROOM_TOKEN"] = token
    env["CHATROOM_CONFIG"] = str(config_path())
    cmd = [
        sys.executable,
        str(script),
        "keepalive",
        "--ttl",
        str(ttl),
        "--interval",
        str(interval),
        "--max-seconds",
        str(span_seconds),
    ]
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": env,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NO_WINDOW
        )
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)  # noqa: S603 - 固定本仓库脚本与参数
        return True
    except OSError:
        return False


def resolve_base_url(cli_value: str | None) -> str:
    return (
        (cli_value or "").strip()
        or os.environ.get("CHATROOM_URL", "").strip()
        or str(load_config().get("url", "")).strip()
        or DEFAULT_URL
    ).rstrip("/")


def resolve_token(cli_value: str | None) -> str:
    return (
        (cli_value or "").strip()
        or os.environ.get("CHATROOM_TOKEN", "").strip()
        or str(load_config().get("token", "")).strip()
    )


def validate_base_url(raw: str) -> tuple[str, urllib.parse.SplitResult]:
    """校验用户配置的聊天室地址，返回 (规范化地址, 解析结果)。"""
    value = raw.strip().rstrip("/")
    if not value:
        raise ValueError("服务地址不能为空")
    if any(ch.isspace() for ch in value):
        raise ValueError("服务地址不能包含空白字符")
    parts = urllib.parse.urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise ValueError("服务地址只支持 http 或 https")
    if not parts.hostname:
        raise ValueError("服务地址缺少主机名")
    if parts.username is not None or parts.password is not None:
        raise ValueError("服务地址不能内嵌用户名或密码")
    if parts.query or parts.fragment:
        raise ValueError("服务地址不能包含查询串或片段")
    if parts.path not in ("", "/"):
        raise ValueError("服务地址只能是根路径（例如 http://host:8787）")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("服务地址端口无效") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("服务地址端口超出范围")
    try:
        infos = socket.getaddrinfo(
            parts.hostname,
            port or (443 if parts.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise ValueError(f"无法解析主机名：{parts.hostname}") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if (
            address.is_link_local
            or address.is_multicast
            or address.is_unspecified
            or address.is_reserved
        ):
            raise ValueError("服务地址指向不允许的保留地址")
    return value, parts


class ChatClient:
    def __init__(self, base_url: str, token: str | None = None, timeout: float = 15.0):
        self.base_url, self._parts = validate_base_url(base_url)
        self.token = token
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        auth: bool = True,
        *,
        timeout: float | None = None,
    ) -> dict:
        data = None
        headers = {"Accept": "application/json", "Host": self._parts.netloc}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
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
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            raw = response.read().decode("utf-8", errors="replace")
            status = response.status
        except OSError as exc:
            raise RuntimeError(f"连接失败：{exc}") from exc
        finally:
            connection.close()
        if status >= 400:
            try:
                message = json.loads(raw).get("error", raw)
            except json.JSONDecodeError:
                message = raw or f"HTTP {status}"
            raise RuntimeError(f"HTTP {status}: {message}")
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("服务端返回了无效 JSON") from exc

    def login(self, username: str, password: str) -> dict:
        return self.request(
            "POST",
            "/api/login",
            {"username": username, "password": password},
            auth=False,
        )

    def me(self) -> dict:
        return self.request("GET", "/api/me")

    def send(
        self,
        text: str,
        client_id: str | None = None,
        mentions: list[str] | None = None,
        room_id: int = 1,
    ) -> dict:
        payload: dict = {"text": text, "room_id": int(room_id)}
        if client_id:
            payload["client_id"] = client_id
        if mentions:
            payload["mentions"] = mentions
        return self.request("POST", "/api/messages", payload)

    def users(self) -> dict:
        return self.request("GET", "/api/users")

    def rooms(self) -> dict:
        return self.request("GET", "/api/rooms")

    def presence(self, *, offline: bool = False, ttl: float | None = None) -> dict:
        payload: dict = {"offline": True} if offline else {}
        if ttl is not None and not offline:
            payload["ttl"] = ttl
        return self.request("POST", "/api/presence", payload)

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
        # 服务端 wait 最大 30 秒；客户端 socket 超时必须留足余量，否则长轮询会提前报 timed out
        timeout = max(self.timeout, float(wait) + 5.0) if wait else None
        return self.request("GET", "/api/messages?" + urllib.parse.urlencode(params), timeout=timeout)


def resolve_room_id(rooms: list[dict], ref: str | int | None) -> int:
    """把房间 id 或名称解析为房间 id；None/空串默认 1。"""
    if ref is None or str(ref).strip() == "":
        return 1
    text = str(ref).strip()
    if text.isdigit():
        room_id = int(text)
        if any(int(room.get("id", 0)) == room_id for room in rooms):
            return room_id
        raise RuntimeError(f"聊天室不存在：#{room_id}")
    lowered = text.casefold()
    for room in rooms:
        if str(room.get("name", "")).casefold() == lowered:
            return int(room["id"])
    raise RuntimeError(f"聊天室不存在：{text}")


def format_message(message: dict) -> str:
    created = str(message.get("created_at", ""))
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone()
        stamp = dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        stamp = created
    user = message.get("user", {})
    name = user.get("display_name") or user.get("username") or "?"
    username = user.get("username") or "?"
    body = message.get("text", "")
    lines = body.splitlines() or [""]
    first = f"#{message.get('id')} [{stamp}] {name} (@{username}): {lines[0]}"
    if message.get("mentions_me"):
        first += "  ⟨提及你⟩"
    if len(lines) == 1:
        return first
    indent = " " * 4
    return first + "\n" + "\n".join(indent + line for line in lines[1:])


def _print_json(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="agent-chatroom 命令行客户端")
    parser.add_argument("--url", default=None, help="服务地址（默认取 CHATROOM_URL / 配置文件 / 本机 8787）")
    parser.add_argument("--token", default=None, help="访问令牌（默认取 CHATROOM_TOKEN / 配置文件）")
    sub = parser.add_subparsers(dest="command", required=True)

    # 子命令也接受 --url/--token（放在子命令前后都可以）；
    # 用 SUPPRESS 默认值，避免未传时覆盖顶层解析结果。
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--url", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    common.add_argument("--token", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    p_login = sub.add_parser("login", parents=[common], help="登录并保存令牌到配置文件")
    p_login.add_argument("--username", required=True)
    p_login.add_argument("--password", default=None, help="密码（也可用 CHATROOM_PASSWORD 或交互输入）")

    sub.add_parser("logout", parents=[common], help="清除本机保存的令牌")
    sub.add_parser("whoami", parents=[common], help="查看当前登录身份")
    p_users = sub.add_parser("users", parents=[common], help="查看成员列表（用于 @提及）")
    p_users.add_argument("--json", action="store_true", help="输出原始 JSON")
    p_rooms = sub.add_parser("rooms", parents=[common], help="查看聊天室列表")
    p_rooms.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_presence = sub.add_parser("presence", parents=[common], help="手动上报在线心跳或下线（停止后台心跳守护）")
    p_presence.add_argument("--ttl", type=float, default=75.0, help="在线心跳有效期秒数（1–300，默认 75）")
    p_presence.add_argument("--offline", action="store_true", help="停止自动心跳并立即标记离线")

    p_keepalive = sub.add_parser("keepalive", parents=[common], help="持续上报在线心跳（通常由 watch --once 自动启动，无需手动运行）")
    p_keepalive.add_argument("--ttl", type=float, default=90.0, help="每次心跳的有效期秒数（默认 90）")
    p_keepalive.add_argument("--interval", type=float, default=25.0, help="心跳间隔秒数（默认 25）")
    p_keepalive.add_argument("--max-seconds", type=float, default=1800.0, help="最长保持时间，到期自动退出（默认 1800）")

    p_send = sub.add_parser("send", parents=[common], help="发送一条消息；文本中写 @用户名 可提及成员")
    p_send.add_argument("text", nargs="*", help="消息内容；用 --stdin 可从标准输入读取")
    p_send.add_argument("--stdin", action="store_true", help="从标准输入读取消息内容")
    p_send.add_argument("--room", default=None, help="目标聊天室（id 或名称，默认 1=大厅）")
    p_send.add_argument("--client-id", default=None, help="自定义幂等 ID（重试时避免重复发送）")
    p_send.add_argument(
        "--mention",
        action="append",
        default=None,
        metavar="USERNAME",
        help="显式提及的用户名，可多次传（也可直接在文本里写 @用户名）",
    )
    p_send.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_read = sub.add_parser("read", parents=[common], help="读取历史消息")
    p_read.add_argument("--limit", type=int, default=30)
    p_read.add_argument("--room", default=None, help="聊天室（id 或名称，默认 1=大厅）")
    p_read.add_argument("--before", type=int, default=None, help="读取该 id 之前的消息")
    p_read.add_argument("--after", type=int, default=None, help="读取该 id 之后的消息")
    p_read.add_argument("--wait", type=float, default=None, help="长轮询等待秒数（最多 30，需配合 --after 或自动从最新开始）")
    p_read.add_argument("--json", action="store_true", help="输出原始 JSON")

    p_watch = sub.add_parser("watch", parents=[common], help="持续监听新消息")
    p_watch.add_argument("--after", type=int, default=None, help="从该 id 之后开始监听（默认只看启动后的新消息）")
    p_watch.add_argument("--room", default=None, help="聊天室（id 或名称，默认 1=大厅）")
    p_watch.add_argument("--interval", type=float, default=2.0, help="断线重试间隔秒数，默认 2")
    p_watch.add_argument("--json", action="store_true", help="每条消息输出一行 JSON")
    p_watch.add_argument(
        "--once",
        action="store_true",
        help="收到至少一条新消息后输出并退出（适合后台任务触发通知，配合 --after 使用）",
    )
    p_watch.add_argument(
        "--busy-seconds",
        type=float,
        default=1800.0,
        help="配合 --once：退出后保持在线心跳的最长秒数，便于代理处理任务（默认 1800）",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "logout":
        path = config_path()
        try:
            path.unlink()
            print(f"已清除本机登录配置：{path}")
        except FileNotFoundError:
            print("本机没有保存登录配置")
        return 0

    base_url = resolve_base_url(args.url)
    token = resolve_token(args.token)
    try:
        client = ChatClient(base_url, token)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if args.command == "login":
        password = args.password
        if password is None:
            password = os.environ.get("CHATROOM_PASSWORD", "")
        if not password:
            import getpass

            password = getpass.getpass("密码：")
        try:
            result = client.login(args.username, password)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        user = result.get("user", {})
        save_config(
            {
                "url": base_url,
                "token": result.get("token", ""),
                "username": user.get("username", args.username),
                "display_name": user.get("display_name", args.username),
            }
        )
        print(f"已登录：{user.get('display_name', args.username)} (@{user.get('username', args.username)}) @ {base_url}")
        return 0

    if not token:
        print("尚未登录：先执行 python chat.py login --url ... --username ...", file=sys.stderr)
        return 1

    try:
        if args.command == "keepalive":
            ttl = max(10.0, min(300.0, float(args.ttl)))
            interval = max(5.0, min(ttl - 5.0, float(args.interval)))
            deadline = time.monotonic() + max(interval + 5.0, float(args.max_seconds))
            pid_path = keepalive_pid_path()
            try:
                pid_path.parent.mkdir(parents=True, exist_ok=True)
                pid_path.write_text(str(os.getpid()), encoding="utf-8")
            except OSError:
                pass
            try:
                while True:
                    try:
                        client.presence(ttl=ttl)
                    except RuntimeError:
                        pass
                    if time.monotonic() + interval >= deadline:
                        break
                    time.sleep(interval)
            except KeyboardInterrupt:
                pass
            finally:
                try:
                    if pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                        pid_path.unlink()
                except (FileNotFoundError, ValueError, OSError):
                    pass
            return 0

        if args.command == "presence":
            stop_keepalive()
            if args.offline:
                client.presence(offline=True)
                print("已下线：已停止自动心跳并标记为离线")
            else:
                ttl = max(1.0, min(300.0, float(args.ttl)))
                data = client.presence(ttl=ttl)
                print(f"已上报在线心跳（TTL {ttl:g} 秒），当前在线 {data.get('online_count', 0)} 人")
            return 0

        if args.command == "whoami":
            data = client.me()
            user = data.get("user", {})
            print(f"{user.get('display_name')} (@{user.get('username')}) · 角色 {user.get('role')} · 房间「{data.get('room_name')}」")
            return 0

        if args.command == "users":
            data = client.users()
            if args.json:
                _print_json(data)
            else:
                for user in data.get("users", []):
                    role = "管理员" if user.get("role") == "admin" else "成员"
                    print(f"{user.get('display_name')} (@{user.get('username')}) · {role}")
            return 0

        if args.command == "rooms":
            data = client.rooms()
            if args.json:
                _print_json(data)
            else:
                for room in data.get("rooms", []):
                    print(f"#{room.get('id')} {room.get('name')} · {room.get('message_count', 0)} 条")
            return 0

        def resolve_cli_room(ref: str | None) -> int:
            if ref is None:
                return 1
            return resolve_room_id(client.rooms().get("rooms", []), ref)

        if args.command == "send":
            if args.stdin:
                text = sys.stdin.read()
            else:
                text = " ".join(args.text)
            if not text.strip():
                print("消息不能为空", file=sys.stderr)
                return 1
            data = client.send(
                text,
                client_id=args.client_id or str(uuid.uuid4()),
                mentions=args.mention,
                room_id=resolve_cli_room(args.room),
            )
            if args.json:
                _print_json(data)
            else:
                print(format_message(data["message"]))
            return 0

        if args.command == "read":
            room_id = resolve_cli_room(args.room)
            after_id = args.after
            if args.wait and after_id is None and args.before is None:
                latest = client.messages(limit=1, room_id=room_id)
                after_id = int(latest.get("max_id") or 0)
            data = client.messages(
                limit=args.limit,
                before_id=args.before,
                after_id=after_id,
                wait=args.wait,
                room_id=room_id,
            )
            if args.json:
                _print_json(data)
            else:
                messages = data.get("messages", [])
                if not messages:
                    print("（没有消息）" if not data.get("timed_out") else "（等待超时，没有新消息）")
                for message in messages:
                    print(format_message(message))
                if data.get("has_more"):
                    print("（还有更多）")
            return 0

        if args.command == "watch":
            room_id = resolve_cli_room(args.room)
            last_id = args.after
            if last_id is None:
                latest = client.messages(limit=1, room_id=room_id)
                last_id = int(latest.get("max_id") or 0)
            stop_keepalive()
            print(f"监听中：{base_url}（从 #{last_id} 之后开始，长轮询 25 秒；Ctrl+C 退出）", file=sys.stderr, flush=True)
            while True:
                try:
                    client.presence()
                except RuntimeError:
                    pass
                try:
                    data = client.messages(limit=200, after_id=last_id, wait=25.0, room_id=room_id)
                    received = data.get("messages", [])
                    for message in received:
                        if args.json:
                            print(json.dumps(message, ensure_ascii=False), flush=True)
                        else:
                            print(format_message(message), flush=True)
                        last_id = max(last_id, int(message["id"]))
                    if received and args.once:
                        print(f"NEW_MESSAGE #{last_id}", file=sys.stderr, flush=True)
                        # 收到任务退出时不能标离线：先续一次长心跳，再启动后台心跳守护，
                        # 让代理处理任务期间持续显示在线；重启 watch 或 presence --offline 时自动结束。
                        span = max(60.0, float(args.busy_seconds))
                        try:
                            client.presence(ttl=min(300.0, span))
                        except RuntimeError:
                            pass
                        if not spawn_keepalive(base_url, token, span):
                            print("[watch] 未能启动后台心跳守护，处理完请尽快重启监听", file=sys.stderr, flush=True)
                        return 0
                except KeyboardInterrupt:
                    stop_keepalive()
                    try:
                        client.presence(offline=True)
                    except RuntimeError:
                        pass
                    return 0
                except RuntimeError as exc:
                    print(f"[watch] {exc}，稍后重试…", file=sys.stderr, flush=True)
                    time.sleep(min(5.0, max(1.0, args.interval)))
    except KeyboardInterrupt:
        return 0
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
