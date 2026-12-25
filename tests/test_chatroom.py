from __future__ import annotations

import contextlib
import dataclasses
import http.client
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
import zipfile
from pathlib import Path
from unittest import mock

from chatroom import client as cli_client
from chatroom import manage
from chatroom.config import Config
from chatroom.server import build_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MCP_SCRIPT = PROJECT_ROOT / "mcp_server.py"
CHAT_SCRIPT = PROJECT_ROOT / "chat.py"


class ChatroomTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)
        self.start_server()
        self.addCleanup(self.stop_server)

    def make_config(self) -> Config:
        return Config(
            host="127.0.0.1",
            port=0,
            data_dir=self.data_dir,
            db_path=self.data_dir / "chat.db",
            room_name="大厅",
            secret=b"test-secret-key-for-chatroom-only!",
            session_days=30,
            admin_user="admin",
            admin_password="adminpass",
            seed_users="lead:leadpass:lead,home:homepass:home",
        )

    def start_server(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.server, self.state = build_server(self.make_config())
        self.server.quiet = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()

    def stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        # 给 SSE 处理线程一点退出时间，避免 Windows 上临时目录被占用
        time.sleep(0.08)

    def raw_request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        token: str | None = None,
        cookie: str | None = None,
        csrf: bool = False,
        headers: dict[str, str] | None = None,
        timeout: float = 5,
        raw_body: bytes | None = None,
        content_type: str | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        request_headers = dict(headers or {})
        body = None
        if raw_body is not None:
            body = raw_body
            if content_type:
                request_headers["Content-Type"] = content_type
        elif payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if token:
            request_headers["Authorization"] = f"Bearer {token}"
        if cookie:
            request_headers["Cookie"] = f"chat_session={cookie}"
        if csrf:
            request_headers["X-Chat-CSRF"] = "1"
        try:
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            raw = response.read()
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            return response.status, raw, response_headers
        finally:
            connection.close()

    def request_json(self, method: str, path: str, payload: dict | None = None, **kwargs):
        status, raw, headers = self.raw_request(method, path, payload, **kwargs)
        data = None
        if raw:
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                data = None
        return status, data, headers

    def login(self, username: str, password: str) -> tuple[str, str, dict]:
        status, data, headers = self.request_json(
            "POST", "/api/login", {"username": username, "password": password}
        )
        self.assertEqual(status, 200, data)
        cookie_header = headers.get("set-cookie", "")
        cookie = cookie_header.split(";", 1)[0].split("=", 1)[1]
        return data["token"], cookie, data["user"]

    # ---- 基础 ----

    def test_health_static_and_headers(self) -> None:
        status, data, _ = self.request_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["room_name"], "大厅")

        status, raw, headers = self.raw_request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertIn("script-src 'self'", headers["content-security-policy"])
        self.assertIn("agent-chatroom", raw.decode("utf-8"))

        for path, content_type in (
            ("/app.js", "text/javascript"),
            ("/style.css", "text/css"),
            ("/favicon.svg", "image/svg+xml"),
        ):
            status, _, headers = self.raw_request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn(content_type, headers["content-type"])

        status, data, _ = self.request_json("GET", "/api/not-found")
        self.assertEqual(status, 404)
        self.assertIn("error", data)

    def test_login_required_and_bad_credentials(self) -> None:
        status, data, _ = self.request_json("GET", "/api/messages")
        self.assertEqual(status, 401)
        self.assertEqual(data["error"], "未登录或登录已过期")

        status, _, _ = self.request_json("POST", "/api/messages", {"text": "hi"})
        self.assertEqual(status, 401)

        status, _, _ = self.request_json(
            "POST", "/api/login", {"username": "lead", "password": "wrong"}
        )
        self.assertEqual(status, 401)

        token, cookie, user = self.login("lead", "leadpass")
        self.assertTrue(token)
        self.assertTrue(cookie)
        self.assertEqual(user["username"], "lead")
        self.assertNotIn("password_hash", user)

        status, data, headers = self.request_json(
            "POST", "/api/login", {"username": "lead", "password": "leadpass"}
        )
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["set-cookie"])
        self.assertIn("SameSite=Lax", headers["set-cookie"])

    # ---- 消息 ----

    def test_send_history_dedupe_and_pagination(self) -> None:
        token, _, _ = self.login("lead", "leadpass")
        status, data, _ = self.request_json(
            "POST",
            "/api/messages",
            {"text": "第一行\r\n第二行", "client_id": "retry-1"},
            token=token,
        )
        self.assertEqual(status, 201)
        self.assertTrue(data["created"])
        first = data["message"]
        self.assertEqual(first["text"], "第一行\n第二行")
        self.assertEqual(first["user"]["username"], "lead")

        status, data, _ = self.request_json(
            "POST",
            "/api/messages",
            {"text": "第一行\r\n第二行", "client_id": "retry-1"},
            token=token,
        )
        self.assertEqual(status, 200)
        self.assertFalse(data["created"])
        self.assertEqual(data["message"]["id"], first["id"])

        for text in ("第二条", "第三条"):
            status, _, _ = self.request_json("POST", "/api/messages", {"text": text}, token=token)
            self.assertEqual(status, 201)

        status, data, _ = self.request_json("GET", "/api/messages?limit=2", token=token)
        self.assertEqual(status, 200)
        self.assertEqual([m["text"] for m in data["messages"]], ["第二条", "第三条"])
        self.assertTrue(data["has_more"])

        oldest_seen = data["messages"][0]["id"]
        status, data, _ = self.request_json(
            "GET", f"/api/messages?before_id={oldest_seen}&limit=10", token=token
        )
        self.assertEqual(status, 200)
        self.assertEqual([m["text"] for m in data["messages"]], ["第一行\n第二行"])
        self.assertFalse(data["has_more"])

        status, data, _ = self.request_json(
            "GET", f"/api/messages?after_id={first['id']}&limit=10", token=token
        )
        self.assertEqual(status, 200)
        self.assertEqual([m["text"] for m in data["messages"]], ["第二条", "第三条"])

    def test_mentions_parse_store_and_notify(self) -> None:
        admin_token, _, _ = self.login("admin", "adminpass")
        lead_token, _, lead_user = self.login("lead", "leadpass")
        status, data, _ = self.request_json(
            "POST",
            "/api/admin/users",
            {
                "username": "zhangsan",
                "display_name": "张三",
                "password": "zhangsanpass",
                "role": "member",
            },
            token=admin_token,
        )
        self.assertEqual(status, 201)

        # @用户名 + @显示名；邮箱地址不误判为提及
        status, data, _ = self.request_json(
            "POST",
            "/api/messages",
            {"text": "请 @LEAD 和 @张三 确认，邮箱 test@home.com 不算"},
            token=admin_token,
        )
        self.assertEqual(status, 201, data)
        message = data["message"]
        self.assertEqual(
            {u["username"] for u in message["mentions"]}, {"lead", "zhangsan"}
        )
        self.assertFalse(data["message"]["mentions_me"])

        status, data, _ = self.request_json("GET", "/api/messages", token=lead_token)
        target = next(m for m in data["messages"] if m["id"] == message["id"])
        self.assertTrue(target["mentions_me"])

        # 显式 mentions 参数
        status, data, _ = self.request_json(
            "POST",
            "/api/messages",
            {"text": "显式通知", "mentions": ["home"]},
            token=admin_token,
        )
        self.assertEqual(status, 201, data)
        self.assertEqual([u["username"] for u in data["message"]["mentions"]], ["home"])

        status, data, _ = self.request_json(
            "POST",
            "/api/messages",
            {"text": "无效提及", "mentions": ["ghost"]},
            token=admin_token,
        )
        self.assertEqual(status, 400)
        self.assertIn("不存在", data["error"])

        # 普通成员可读取成员列表用于补全，且不泄露密码哈希
        status, data, _ = self.request_json("GET", "/api/users", token=lead_token)
        self.assertEqual(status, 200)
        self.assertEqual({u["username"] for u in data["users"]}, {"admin", "lead", "home", "zhangsan"})
        for user in data["users"]:
            self.assertNotIn("password_hash", user)

        # CLI 也支持成员列表与显式 @
        config_file = self.data_dir / "mention-cli.json"
        env = {
            "CHATROOM_CONFIG": str(config_file),
            "CHATROOM_URL": f"http://127.0.0.1:{self.port}",
            "CHATROOM_PASSWORD": "leadpass",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli_client.main(["login", "--username", "lead"]), 0)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli_client.main(["users"]), 0)
            self.assertIn("@zhangsan", output.getvalue())
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(
                    cli_client.main(["send", "CLI 点名", "--mention", "admin", "--json"]), 0
                )
            cli_sent = json.loads(output.getvalue())
            self.assertEqual(
                [u["username"] for u in cli_sent["message"]["mentions"]], ["admin"]
            )

    def test_cli_long_poll_timeout_margin(self) -> None:
        token, _, _ = self.login("lead", "leadpass")
        config_file = self.data_dir / "longpoll-cli.json"
        env = {
            "CHATROOM_CONFIG": str(config_file),
            "CHATROOM_URL": f"http://127.0.0.1:{self.port}",
            "CHATROOM_PASSWORD": "leadpass",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(cli_client.main(["login", "--username", "lead"]), 0)
            # 故意把默认 socket 超时压到 0.3s，验证 wait 会动态放大超时余量
            client = cli_client.ChatClient(f"http://127.0.0.1:{self.port}", token, timeout=0.3)
            started = time.monotonic()
            data = client.messages(after_id=0, wait=1.2)
            elapsed = time.monotonic() - started
            self.assertTrue(data["timed_out"])
            self.assertGreaterEqual(elapsed, 1.0)

    def test_agent_presence_heartbeat(self) -> None:
        token, _, _ = self.login("lead", "leadpass")
        status, data, _ = self.request_json("GET", "/api/me", token=token)
        self.assertEqual(data["online_count"], 0)

        status, data, _ = self.request_json("POST", "/api/presence", {"ttl": 30}, token=token)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["online_count"], 1)
        self.assertEqual(data["online"][0]["username"], "lead")
        self.assertEqual(data["online"][0]["via"], "heartbeat")

        status, data, _ = self.request_json("GET", "/api/me", token=token)
        self.assertEqual(data["online_count"], 1)

        status, data, _ = self.request_json("POST", "/api/presence", {"offline": True}, token=token)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["online_count"], 0)

        status, data, _ = self.request_json("POST", "/api/presence", {"ttl": 1}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(data["online_count"], 1)
        time.sleep(1.2)
        status, data, _ = self.request_json("GET", "/api/me", token=token)
        self.assertEqual(data["online_count"], 0)

        status, _, _ = self.request_json("POST", "/api/presence", {"ttl": 0.5}, token=token)
        self.assertEqual(status, 400)
        status, _, _ = self.request_json("POST", "/api/presence", {"ttl": 301}, token=token)
        self.assertEqual(status, 400)

        # CLI 客户端心跳
        client = cli_client.ChatClient(f"http://127.0.0.1:{self.port}", token)
        self.assertEqual(client.presence()["online_count"], 1)
        self.assertEqual(client.presence(offline=True)["online_count"], 0)

    def test_watch_once_keeps_agent_online_while_busy(self) -> None:
        """watch --once 收到消息退出后不能把代理标成离线：应启动后台心跳保持在线。"""
        token, _, user = self.login("lead", "leadpass")
        config_file = self.data_dir / "watch-config.json"
        config_file.write_text(
            json.dumps(
                {
                    "url": f"http://127.0.0.1:{self.port}",
                    "token": token,
                    "username": user["username"],
                }
            ),
            encoding="utf-8",
        )
        env = dict(os.environ)
        env.update(
            {
                "CHATROOM_CONFIG": str(config_file),
                "CHATROOM_URL": f"http://127.0.0.1:{self.port}",
                "CHATROOM_TOKEN": token,
                "PYTHONIOENCODING": "utf-8",
            }
        )
        status, data, _ = self.request_json("GET", "/api/messages?limit=1", token=token)
        self.assertEqual(status, 200)
        after_id = int(data.get("max_id") or 0)

        process = subprocess.Popen(
            [
                sys.executable,
                str(CHAT_SCRIPT),
                "watch",
                "--after",
                str(after_id),
                "--once",
                "--busy-seconds",
                "120",
            ],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.addCleanup(lambda: process.poll() is None and process.kill())
        # 等待监听启动并上报心跳
        deadline = time.monotonic() + 8
        online = False
        while time.monotonic() < deadline:
            _, me, _ = self.request_json("GET", "/api/me", token=token)
            online = "lead" in [u["username"] for u in me["online"]]
            if online:
                break
            time.sleep(0.1)
        self.assertTrue(online, "watch 启动后应在线上报心跳")

        status, _, _ = self.request_json("POST", "/api/messages", {"text": "触发任务的消息"}, token=token)
        self.assertEqual(status, 201)
        stdout, stderr = process.communicate(timeout=8)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("NEW_MESSAGE", stderr)

        # 退出处理任务后仍显示在线（后台心跳守护接管），而不是立刻离线
        time.sleep(1.0)
        _, me, _ = self.request_json("GET", "/api/me", token=token)
        self.assertIn("lead", [u["username"] for u in me["online"]])

        # 显式 presence --offline 应停止后台心跳守护并下线
        result = subprocess.run(
            [sys.executable, str(CHAT_SCRIPT), "presence", "--offline"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        _, me, _ = self.request_json("GET", "/api/me", token=token)
        self.assertNotIn("lead", [u["username"] for u in me["online"]])

    def test_message_validation(self) -> None:
        token, _, _ = self.login("lead", "leadpass")
        for payload, expected in (
            ({"text": ""}, 400),
            ({"text": "   \n  "}, 400),
            ({"text": "x" * 4001}, 400),
            ({"text": "ok"}, 201),
        ):
            status, _, _ = self.request_json("POST", "/api/messages", payload, token=token)
            self.assertEqual(status, expected, payload.get("text", "")[:20])

        status, _, _ = self.raw_request(
            "POST",
            "/api/messages",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        self.assertEqual(status, 400)

    def test_cookie_csrf_and_logout(self) -> None:
        _, cookie, _ = self.login("lead", "leadpass")
        status, _, _ = self.request_json(
            "POST", "/api/messages", {"text": "无校验头"}, cookie=cookie
        )
        self.assertEqual(status, 403)

        status, _, _ = self.request_json(
            "POST", "/api/messages", {"text": "带校验头"}, cookie=cookie, csrf=True
        )
        self.assertEqual(status, 201)

        status, data, _ = self.request_json("GET", "/api/me", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["username"], "lead")

        status, _, headers = self.request_json("POST", "/api/logout", {}, cookie=cookie, csrf=True)
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["set-cookie"])

    # ---- HTTPS 与语音输入安全上下文 ----

    def test_config_reports_https_port(self) -> None:
        status, config, _ = self.request_json("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertEqual(config["https_port"], 0)

    def test_tls_self_signed_cert_generation(self) -> None:
        import shutil

        from chatroom.tls import ensure_self_signed_cert

        if not shutil.which("openssl") and not Path("/usr/bin/openssl").exists():
            self.skipTest("openssl 不可用")
        cert, key = ensure_self_signed_cert(
            self.data_dir / "tls" / "cert.pem",
            self.data_dir / "tls" / "key.pem",
            san="DNS:localhost,IP:127.0.0.1",
        )
        self.assertTrue(cert.is_file() and key.is_file())
        # 已存在时直接复用，不重新生成
        self.assertEqual(ensure_self_signed_cert(cert, key, san="DNS:localhost"), (cert, key))

    def test_https_redirect_for_index_but_not_api(self) -> None:
        config = dataclasses.replace(self.make_config(), https_port=9443)
        with contextlib.redirect_stdout(io.StringIO()):
            server, _state = build_server(config)
        server.quiet = True
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("GET", "/?x=1")
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 302)
            self.assertEqual(response.getheader("Location"), "https://127.0.0.1:9443/?x=1")
            conn.close()

            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("GET", "/api/health")
            response = conn.getresponse()
            data = json.loads(response.read())
            conn.close()
            self.assertEqual(response.status, 200)
            self.assertTrue(data["ok"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
            time.sleep(0.05)

    # ---- 账号与权限 ----

    def test_self_registration(self) -> None:
        status, config, _ = self.request_json("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertTrue(config["allow_registration"])

        status, data, headers = self.request_json(
            "POST",
            "/api/register",
            {"username": "dora", "display_name": "朵拉", "password": "dorapass"},
        )
        self.assertEqual(status, 201, data)
        self.assertEqual(data["user"]["username"], "dora")
        self.assertEqual(data["user"]["display_name"], "朵拉")
        self.assertEqual(data["user"]["role"], "member")
        self.assertNotIn("password_hash", data["user"])
        self.assertIn("chat_session=", headers["set-cookie"])

        # 注册成功即可用返回的 token 发言，也可以正常登录
        status, _, _ = self.request_json(
            "POST", "/api/messages", {"text": "朵拉注册后的第一句话"}, token=data["token"]
        )
        self.assertEqual(status, 201)
        token, _, user = self.login("dora", "dorapass")
        self.assertEqual(user["username"], "dora")
        self.assertTrue(token)

        status, _, _ = self.request_json(
            "POST",
            "/api/register",
            {"username": "dora", "display_name": "另一个", "password": "anotherpass"},
        )
        self.assertEqual(status, 409)

        for payload in (
            {"username": "x", "password": "longenough"},
            {"username": "validname", "password": "123"},
            {"username": "validname", "password": "longenough", "display_name": "x" * 33},
        ):
            status, _, _ = self.request_json("POST", "/api/register", payload)
            self.assertEqual(status, 400, payload)

        # 普通自助注册用户不能获得管理员权限
        register_with_role = {"username": "mallory", "password": "mallorypass", "role": "admin"}
        status, data, _ = self.request_json("POST", "/api/register", register_with_role)
        self.assertEqual(status, 201)
        self.assertEqual(data["user"]["role"], "member")
        status, _, _ = self.request_json("GET", "/api/admin/users", token=data["token"])
        self.assertEqual(status, 403)

        # 页面包含注册表单和密码显示按钮
        status, raw, _ = self.raw_request("GET", "/")
        html = raw.decode("utf-8")
        self.assertIn('id="register-form"', html)
        self.assertIn('class="password-toggle"', html)
        self.assertIn('data-target="login-password"', html)

    def test_registration_can_be_disabled(self) -> None:
        self.stop_server()
        with contextlib.redirect_stdout(io.StringIO()):
            self.server, self.state = build_server(
                dataclasses.replace(self.make_config(), allow_registration=False)
            )
        self.server.quiet = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()

        status, config, _ = self.request_json("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertFalse(config["allow_registration"])
        status, data, _ = self.request_json(
            "POST", "/api/register", {"username": "eve", "password": "evepass1"}
        )
        self.assertEqual(status, 403)
        self.assertIn("关闭", data["error"])

    def test_admin_user_management(self) -> None:
        admin_token, admin_cookie, _ = self.login("admin", "adminpass")
        status, data, _ = self.request_json("GET", "/api/admin/users", token=admin_token)
        self.assertEqual(status, 200)
        self.assertEqual({u["username"] for u in data["users"]}, {"admin", "lead", "home"})

        # 浏览器 Cookie 方式读列表不要求 CSRF 头；写操作才要求
        status, data, _ = self.request_json("GET", "/api/admin/users", cookie=admin_cookie)
        self.assertEqual(status, 200)
        self.assertEqual({u["username"] for u in data["users"]}, {"admin", "lead", "home"})

        status, data, _ = self.request_json(
            "POST",
            "/api/admin/users",
            {
                "username": "charlie",
                "display_name": "查理",
                "password": "charliepass",
                "role": "member",
            },
            token=admin_token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(data["user"]["display_name"], "查理")
        self.assertEqual(data["user"]["role"], "member")

        status, _, _ = self.request_json(
            "POST",
            "/api/admin/users",
            {"username": "charlie", "password": "anotherpass"},
            token=admin_token,
        )
        self.assertEqual(status, 409)

        for payload in (
            {"username": "x", "password": "longenough"},
            {"username": "validname", "password": "123"},
            {"username": "validname", "password": "longenough", "display_name": "x" * 33},
            {"username": "validname", "password": "longenough", "role": "root"},
        ):
            status, _, _ = self.request_json("POST", "/api/admin/users", payload, token=admin_token)
            self.assertEqual(status, 400, payload)

        user_token, _, _ = self.login("charlie", "charliepass")
        status, _, _ = self.request_json("GET", "/api/admin/users", token=user_token)
        self.assertEqual(status, 403)
        status, _, _ = self.request_json(
            "POST", "/api/messages", {"text": "普通成员可发言"}, token=user_token
        )
        self.assertEqual(status, 201)

    # ---- 持久化与 SSE ----

    def test_history_persists_across_restart(self) -> None:
        token, _, _ = self.login("lead", "leadpass")
        status, _, _ = self.request_json(
            "POST", "/api/messages", {"text": "重启后还在"}, token=token
        )
        self.assertEqual(status, 201)
        self.stop_server()
        self.start_server()
        token, _, _ = self.login("lead", "leadpass")
        status, data, _ = self.request_json("GET", "/api/messages", token=token)
        self.assertEqual(status, 200)
        self.assertEqual([m["text"] for m in data["messages"]], ["重启后还在"])
        self.assertEqual(len(self.state.db.list_users()), 3)

    def test_sse_pushes_new_message(self) -> None:
        token, _, _ = self.login("lead", "leadpass")
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.settimeout(4)
        stream = sock.makefile("rb")
        found = False
        buffer = []
        try:
            request = (
                f"GET /api/events?after_id=0 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                f"Authorization: Bearer {token}\r\n"
                f"Connection: close\r\n\r\n"
            )
            sock.sendall(request.encode("ascii"))
            status_line = stream.readline().decode("utf-8")
            self.assertTrue(status_line.startswith("HTTP/1.1 200"), status_line)
            headers = {}
            while True:
                line = stream.readline().decode("utf-8")
                if line in ("\r\n", "\n", ""):
                    break
                key, _, value = line.partition(":")
                headers[key.strip().lower()] = value.strip()
            self.assertIn("text/event-stream", headers.get("content-type", ""))

            status, _, _ = self.request_json(
                "POST", "/api/messages", {"text": "SSE 实时消息"}, token=token
            )
            self.assertEqual(status, 201)

            deadline = time.time() + 4
            while time.time() < deadline:
                line = stream.readline().decode("utf-8")
                if not line:
                    break
                buffer.append(line)
                if line.startswith("data: "):
                    try:
                        payload = json.loads(line[6:])
                    except json.JSONDecodeError:
                        continue
                    message = payload.get("message")
                    if message and message.get("text") == "SSE 实时消息":
                        found = True
                        break
        finally:
            stream.close()
            sock.close()
        self.assertTrue(found, "".join(buffer))

    # ---- CLI ----

    def test_cli_roundtrip_and_config(self) -> None:
        config_file = self.data_dir / "cli-config.json"
        env = {
            "CHATROOM_CONFIG": str(config_file),
            "CHATROOM_URL": f"http://127.0.0.1:{self.port}",
            "CHATROOM_PASSWORD": "leadpass",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli_client.main(["login", "--username", "lead"])
            self.assertEqual(code, 0)
            self.assertIn("已登录", output.getvalue())
            self.assertTrue(config_file.exists())
            saved = json.loads(config_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["username"], "lead")
            self.assertTrue(saved["token"])

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli_client.main(["send", "来自 CLI 的消息"])
            self.assertEqual(code, 0)
            self.assertIn("来自 CLI 的消息", output.getvalue())

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli_client.main(["read", "--limit", "10"])
            self.assertEqual(code, 0)
            self.assertIn("来自 CLI 的消息", output.getvalue())

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = cli_client.main(["whoami"])
            self.assertEqual(code, 0)
            self.assertIn("@lead", output.getvalue())

    def test_client_url_validation(self) -> None:
        self.assertEqual(
            cli_client.validate_base_url("http://127.0.0.1:8787")[0], "http://127.0.0.1:8787"
        )
        for bad in (
            "ftp://127.0.0.1:8787",
            "http://user:pass@127.0.0.1:8787",
            "http://127.0.0.1:8787/path",
            "http://127.0.0.1:8787?x=1",
            "http://169.254.169.254:80",
            "http://0.0.0.0:8787",
        ):
            with self.assertRaises(ValueError, msg=bad):
                cli_client.validate_base_url(bad)

    def test_cli_accepts_url_after_subcommand(self) -> None:
        parser = cli_client.build_parser()
        trailing = parser.parse_args(["login", "--url", "http://127.0.0.1:8787", "--username", "lead"])
        self.assertEqual(trailing.url, "http://127.0.0.1:8787")
        self.assertEqual(trailing.username, "lead")
        leading = parser.parse_args(["--url", "http://127.0.0.1:8787", "read", "--limit", "5"])
        self.assertEqual(leading.url, "http://127.0.0.1:8787")
        self.assertEqual(leading.limit, 5)
        token_after = parser.parse_args(["read", "--token", "demo-token"])
        self.assertEqual(token_after.token, "demo-token")

    def test_long_poll_messages(self) -> None:
        token, _, _ = self.login("lead", "leadpass")

        started = time.monotonic()
        status, data, _ = self.request_json(
            "GET", "/api/messages?after_id=0&wait=0.5", token=token
        )
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertTrue(data["timed_out"])
        self.assertEqual(data["messages"], [])
        self.assertGreaterEqual(elapsed, 0.4)

        def post_later() -> None:
            time.sleep(0.25)
            self.request_json("POST", "/api/messages", {"text": "长轮询消息"}, token=token)

        poster = threading.Thread(target=post_later, daemon=True)
        poster.start()
        started = time.monotonic()
        status, data, _ = self.request_json(
            "GET", "/api/messages?after_id=0&wait=3", token=token
        )
        elapsed = time.monotonic() - started
        poster.join(timeout=3)
        self.assertEqual(status, 200)
        self.assertFalse(data["timed_out"])
        self.assertEqual([message["text"] for message in data["messages"]], ["长轮询消息"])
        self.assertLess(elapsed, 2.0)

        for query in ("wait=1", "after_id=0&wait=31", "after_id=0&wait=-1"):
            status, _, _ = self.request_json("GET", f"/api/messages?{query}", token=token)
            self.assertEqual(status, 400, query)

    # ---- 聊天室（多房间）与语音识别 ----

    def test_rooms_multi_room_and_stt(self) -> None:
        token, cookie, _ = self.login("lead", "leadpass")
        status, data, _ = self.request_json("GET", "/api/rooms", token=token)
        self.assertEqual(status, 200)
        self.assertEqual([room["name"] for room in data["rooms"]], ["大厅"])

        status, data, _ = self.request_json(
            "POST", "/api/rooms", {"name": "项目A"}, token=token, csrf=True
        )
        self.assertEqual(status, 201, data)
        room_id = data["room"]["id"]
        self.assertGreater(room_id, 1)

        status, _, _ = self.request_json(
            "POST", "/api/rooms", {"name": "项目A"}, token=token, csrf=True
        )
        self.assertEqual(status, 409)
        status, _, _ = self.request_json("POST", "/api/rooms", {"name": " "}, token=token, csrf=True)
        self.assertEqual(status, 400)

        for rid, text in ((1, "大厅消息"), (room_id, "房间消息")):
            status, data, _ = self.request_json(
                "POST", "/api/messages", {"text": text, "room_id": rid}, token=token
            )
            self.assertEqual(status, 201, data)
            self.assertEqual(data["message"]["room_id"], rid)

        status, data, _ = self.request_json("GET", f"/api/messages?room_id={room_id}", token=token)
        self.assertEqual([message["text"] for message in data["messages"]], ["房间消息"])
        self.assertEqual(data["room_id"], room_id)
        status, data, _ = self.request_json("GET", "/api/messages?room_id=1", token=token)
        self.assertEqual([message["text"] for message in data["messages"]], ["大厅消息"])
        status, _, _ = self.request_json("GET", "/api/messages?room_id=999", token=token)
        self.assertEqual(status, 404)

        # 语音识别：模型不可用时返回 503；可用时把识别文本返回并支持鉴权/CSRF 校验
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00\x00" * 1600)
        wav_bytes = buf.getvalue()

        self.state.stt = mock.Mock(available=False, recognize_wav=mock.Mock(return_value=""))
        status, _, _ = self.request_json(
            "POST", "/api/stt", raw_body=wav_bytes, content_type="audio/wav", token=token, csrf=True
        )
        self.assertEqual(status, 503)

        self.state.stt = mock.Mock(available=True, recognize_wav=mock.Mock(return_value="你好世界"))
        status, _, _ = self.request_json(
            "POST", "/api/stt", raw_body=wav_bytes, content_type="audio/wav", cookie=cookie
        )
        self.assertEqual(status, 403)
        status, data, _ = self.request_json(
            "POST", "/api/stt", raw_body=wav_bytes, content_type="audio/wav", cookie=cookie, csrf=True
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["text"], "你好世界")
        self.state.stt.recognize_wav.assert_called_once()

        from chatroom.stt import normalize_text, parse_wav

        self.assertEqual(normalize_text("你 好 世 界"), "你好世界")
        status, data, headers = self.request_json("GET", "/api/config")
        self.assertIn("stt", data)
        rate, frames = parse_wav(wav_bytes)
        self.assertEqual(rate, 16000)
        self.assertEqual(len(frames), 3200)

    # ---- MCP 与工具接入 ----

    def test_mcp_stdio_server(self) -> None:
        token, _, _ = self.login("lead", "leadpass")
        env = dict(os.environ)
        env.update(
            {
                "CHATROOM_URL": f"http://127.0.0.1:{self.port}",
                "CHATROOM_TOKEN": token,
                "CHATROOM_CONFIG": str(self.data_dir / "mcp-missing.json"),
                "CHATROOM_USERNAME": "",
                "CHATROOM_PASSWORD": "",
                "PYTHONIOENCODING": "utf-8",
            }
        )
        process = subprocess.Popen(
            [sys.executable, str(MCP_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.addCleanup(lambda: process.poll() is None and process.kill())

        def call(message: dict) -> dict:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            process.stdin.flush()
            line = process.stdout.readline()
            if not line:
                stderr = process.stderr.read() if process.stderr else ""
                raise AssertionError(f"MCP server closed unexpectedly: {stderr}")
            return json.loads(line)

        init = call(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test"}},
            }
        )
        self.assertEqual(init["result"]["serverInfo"]["name"], "agent-chatroom")
        self.assertIn("tools", init["result"]["capabilities"])

        assert process.stdin is not None
        process.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        process.stdin.flush()

        tools = call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {tool["name"] for tool in tools["result"]["tools"]}
        self.assertEqual(
            tool_names,
            {
                "chat_whoami",
                "chat_users",
                "chat_rooms",
                "chat_send",
                "chat_read",
                "chat_wait",
                "chat_presence",
            },
        )
        rooms = call(
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "chat_rooms", "arguments": {}}}
        )
        self.assertFalse(rooms["result"]["isError"])
        self.assertIn("大厅", rooms["result"]["content"][0]["text"])

        users = call(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "chat_users", "arguments": {}}}
        )
        self.assertFalse(users["result"]["isError"])
        self.assertIn("@lead", users["result"]["content"][0]["text"])

        whoami = call(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "chat_whoami", "arguments": {}}}
        )
        self.assertFalse(whoami["result"]["isError"])
        self.assertIn("@lead", whoami["result"]["content"][0]["text"])

        sent = call(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "chat_send",
                    "arguments": {"text": "MCP 发来的消息", "mentions": ["admin"]},
                },
            }
        )
        self.assertFalse(sent["result"]["isError"])
        message = sent["result"]["structuredContent"]["message"]
        self.assertEqual(message["text"], "MCP 发来的消息")
        self.assertEqual([u["username"] for u in message["mentions"]], ["admin"])

        sent_at = call(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "chat_send", "arguments": {"text": "@admin 请看这条"}},
            }
        )
        self.assertFalse(sent_at["result"]["isError"])
        self.assertEqual(
            [u["username"] for u in sent_at["result"]["structuredContent"]["message"]["mentions"]],
            ["admin"],
        )
        latest_id = sent_at["result"]["structuredContent"]["message"]["id"]

        read = call(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "chat_read", "arguments": {"limit": 10}},
            }
        )
        self.assertIn("MCP 发来的消息", read["result"]["content"][0]["text"])

        waited = call(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "chat_wait",
                    "arguments": {"after_id": latest_id, "timeout_seconds": 1},
                },
            }
        )
        self.assertFalse(waited["result"]["isError"])
        self.assertTrue(waited["result"]["structuredContent"]["timed_out"])
        # chat_wait 监听期间应上报心跳，网页侧栏可见该代理在线
        status, me_data, _ = self.request_json("GET", "/api/me", token=token)
        self.assertEqual(status, 200)
        self.assertIn("lead", [u["username"] for u in me_data["online"]])
        self.assertEqual(me_data["online"][0]["via"], "heartbeat")

        # chat_presence(offline=true) 停止自动心跳并立即下线；offline=false 恢复在线
        off = call(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "chat_presence", "arguments": {"offline": True}},
            }
        )
        self.assertFalse(off["result"]["isError"])
        status, me_data, _ = self.request_json("GET", "/api/me", token=token)
        self.assertNotIn("lead", [u["username"] for u in me_data["online"]])
        on = call(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {"name": "chat_presence", "arguments": {"offline": False}},
            }
        )
        self.assertFalse(on["result"]["isError"])
        status, me_data, _ = self.request_json("GET", "/api/me", token=token)
        self.assertIn("lead", [u["username"] for u in me_data["online"]])

        def post_later() -> None:
            time.sleep(0.2)
            self.request_json("POST", "/api/messages", {"text": "MCP 等待到的消息"}, token=token)

        poster = threading.Thread(target=post_later, daemon=True)
        poster.start()
        waited2 = call(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "chat_wait",
                    "arguments": {"after_id": latest_id, "timeout_seconds": 3},
                },
            }
        )
        poster.join(timeout=3)
        self.assertFalse(waited2["result"]["isError"])
        self.assertIn("MCP 等待到的消息", waited2["result"]["content"][0]["text"])

        resource = call(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "resources/read",
                "params": {"uri": "chatroom://recent"},
            }
        )
        self.assertIn("MCP 等待到的消息", resource["result"]["contents"][0]["text"])

        assert process.stdin is not None
        process.stdin.close()
        process.wait(timeout=5)
        self.assertEqual(process.returncode, 0)

    def test_mcp_check_command(self) -> None:
        token, _, _ = self.login("lead", "leadpass")
        env = dict(os.environ)
        env.update(
            {
                "CHATROOM_URL": f"http://127.0.0.1:{self.port}",
                "CHATROOM_TOKEN": token,
                "CHATROOM_CONFIG": str(self.data_dir / "mcp-missing.json"),
                "PYTHONIOENCODING": "utf-8",
            }
        )
        result = subprocess.run(
            [sys.executable, str(MCP_SCRIPT), "--check"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("@lead", result.stdout)

    def test_integration_packages_are_valid(self) -> None:
        integrations = PROJECT_ROOT / "integrations"
        json_files = [
            integrations / "zcode/agent-chatroom/.zcode-plugin/plugin.json",
            integrations / "zcode/agent-chatroom/.mcp.json",
            integrations / "workbuddy/agent-chatroom/.codebuddy-plugin/plugin.json",
            integrations / "workbuddy/agent-chatroom/.mcp.json",
            integrations / "antigravity/mcp_config.example.json",
            integrations / "dsh/bundle/package.json",
            integrations / "dsh/bundle/locale/zh.json",
            integrations / "dsh/bundle/locale/en.json",
        ]
        for path in json_files:
            self.assertTrue(path.exists(), path)
            json.loads(path.read_text(encoding="utf-8"))

        zcode_mcp = json.loads((integrations / "zcode/agent-chatroom/.mcp.json").read_text(encoding="utf-8"))
        server = zcode_mcp["mcpServers"]["agent-chatroom"]
        self.assertEqual(server["command"], "python")
        self.assertIn("${CLAUDE_PLUGIN_ROOT}", server["args"][0])
        self.assertTrue(server["args"][0].endswith("mcp_server.py"), server["args"][0])

        workbuddy_mcp = json.loads(
            (integrations / "workbuddy/agent-chatroom/.mcp.json").read_text(encoding="utf-8")
        )
        server = workbuddy_mcp["mcpServers"]["agent-chatroom"]
        self.assertIn("${CODEBUDDY_PLUGIN_ROOT}", server["args"][0])
        self.assertTrue(server["args"][0].endswith("mcp_server.py"), server["args"][0])

        dsh_patch = (integrations / "dsh/bundle/cordis.patch.yml").read_text(encoding="utf-8")
        self.assertIn("@deepseek-ai/dsh-mcp-client", dsh_patch)
        self.assertIn("serverName: agent_chatroom", dsh_patch)
        self.assertIn("mcp_server.py", dsh_patch)
        self.assertNotRegex(dsh_patch, r"[A-Za-z]:[\\/]")

        # 各平台插件包必须自带与根目录一致的 mcp_server.py，才能独立分发
        root_mcp = (PROJECT_ROOT / "mcp_server.py").read_bytes()
        for bundled in (
            integrations / "zcode/agent-chatroom/mcp_server.py",
            integrations / "workbuddy/agent-chatroom/mcp_server.py",
            integrations / "dsh/bundle/mcp_server.py",
        ):
            self.assertTrue(bundled.exists(), bundled)
            self.assertEqual(bundled.read_bytes(), root_mcp, bundled)

        for skill in integrations.glob("**/SKILL.md"):
            text = skill.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\nname: agent-chatroom\n"), skill)
            self.assertIn("chat_wait", text, skill)
            self.assertIn("chat_users", text, skill)
            self.assertIn("@", text, skill)

    def test_workbuddy_marketplace_skill_package(self) -> None:
        skill_dir = PROJECT_ROOT / "integrations/workbuddy/marketplace-skill/agent-chatroom"
        skill_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_text.startswith("---\nname: agent-chatroom\n"), skill_dir)
        for field in ("display_name", "display_name_en", "description_zh", "description_en", "version", "author"):
            self.assertRegex(skill_text, rf"(?m)^{field}: \S", field)
        self.assertIn("examples_zh:", skill_text)
        self.assertTrue((skill_dir / "references/cli.md").exists())

        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts/build_workbuddy_skill.py")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        from chatroom import __version__

        flat = PROJECT_ROOT / "dist" / f"workbuddy-agent-chatroom-{__version__}.zip"
        wrapped = PROJECT_ROOT / "dist" / f"workbuddy-agent-chatroom-{__version__}-wrapped.zip"
        for path, prefix in ((flat, ""), (wrapped, "agent-chatroom/")):
            self.assertTrue(path.exists(), path)
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
                self.assertIn(prefix + "SKILL.md", names)
                self.assertIn(prefix + "references/cli.md", names)
                self.assertIn(prefix + "scripts/chat.py", names)
                self.assertIn(prefix + "scripts/chatroom/client.py", names)
                self.assertNotIn("__pycache__", " ".join(names))
                self.assertEqual(
                    zf.read(prefix + "scripts/chatroom/client.py"),
                    (PROJECT_ROOT / "chatroom/client.py").read_bytes(),
                )
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(flat) as zf:
                zf.extractall(tmp)
            help_run = subprocess.run(
                [sys.executable, str(Path(tmp) / "scripts/chat.py"), "login", "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(help_run.returncode, 0, help_run.stderr)
            self.assertIn("--username", help_run.stdout)

    def test_no_private_paths_or_internal_ips(self) -> None:
        """仓库文本文件里不应出现本机用户目录、个人工作区路径或内网 IP。"""
        skip_dirs = {".git", ".workbuddy", "__pycache__", "dist", "models", "tests"}
        patterns = [
            re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+\d+"),
            re.compile(r"192\.168\.\d+\.\d+"),
            re.compile("zcode" + "-workspaces"),
        ]
        suffixes = {".py", ".md", ".json", ".yml", ".yaml", ".txt", ".js", ".html", ".css", ".svg", ".example"}
        offenders = []
        for path in PROJECT_ROOT.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in suffixes:
                continue
            rel = path.relative_to(PROJECT_ROOT)
            if skip_dirs & set(rel.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for pattern in patterns:
                if pattern.search(text):
                    offenders.append(f"{rel}: {pattern.pattern}")
        self.assertEqual(offenders, [])

    def test_manage_add_user_and_password(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            code = manage.main(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "add-user",
                    "bob",
                    "bobpass",
                    "--display-name",
                    "鲍勃",
                ]
            )
        self.assertEqual(code, 0)
        token, _, user = self.login("bob", "bobpass")
        self.assertEqual(user["display_name"], "鲍勃")

        with contextlib.redirect_stdout(io.StringIO()):
            code = manage.main(
                ["--data-dir", str(self.data_dir), "set-password", "bob", "newbobpass"]
            )
        self.assertEqual(code, 0)
        status, _, _ = self.request_json(
            "POST", "/api/login", {"username": "bob", "password": "bobpass"}
        )
        self.assertEqual(status, 401)
        token, _, _ = self.login("bob", "newbobpass")
        self.assertTrue(token)


if __name__ == "__main__":
    unittest.main()
