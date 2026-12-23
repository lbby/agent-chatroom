"""SQLite 持久化：用户与聊天记录。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .auth import hash_password


class DuplicateUserError(Exception):
    pass


class DuplicateRoomError(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL DEFAULT 1 REFERENCES rooms(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL,
    client_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (user_id, client_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_id ON messages(id);

CREATE TABLE IF NOT EXISTS message_mentions (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    PRIMARY KEY (message_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_message_mentions_user ON message_mentions(user_id, message_id);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    @contextmanager
    def _connection(self):
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            # 兼容旧库：messages 表缺少 room_id 时补列，已有消息归入默认房间 1
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
            if "room_id" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN room_id INTEGER NOT NULL DEFAULT 1")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_room_id ON messages(room_id, id)")
            if not conn.execute("SELECT 1 FROM rooms LIMIT 1").fetchone():
                conn.execute(
                    "INSERT INTO rooms (id, name, created_by, created_at) VALUES (1, ?, NULL, ?)",
                    ("大厅", now_iso()),
                )

    # ---- rooms ----

    def ensure_default_room(self, name: str) -> dict:
        """确保默认房间（id=1）存在；单房间部署且配置了自定义名称时同步改名。"""
        name = (name or "大厅").strip() or "大厅"
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM rooms WHERE id = 1").fetchone()
            if row:
                count = conn.execute("SELECT COUNT(*) AS n FROM rooms").fetchone()["n"]
                if count == 1 and row["name"] != name:
                    conn.execute("UPDATE rooms SET name = ? WHERE id = 1", (name,))
            else:
                conn.execute(
                    "INSERT INTO rooms (id, name, created_by, created_at) VALUES (1, ?, NULL, ?)",
                    (name, now_iso()),
                )
        return self.get_room(1)  # type: ignore[return-value]

    def get_room(self, room_id: int) -> dict | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM rooms WHERE id = ?", (int(room_id),)).fetchone()
        return _room_row(row) if row else None

    def get_room_by_name(self, name: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM rooms WHERE name = ?", (name.strip(),)).fetchone()
        return _room_row(row) if row else None

    def list_rooms(self) -> list[dict]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT r.*, COUNT(m.id) AS message_count, MAX(m.id) AS last_message_id"
                " FROM rooms r LEFT JOIN messages m ON m.room_id = r.id"
                " GROUP BY r.id ORDER BY r.id ASC"
            ).fetchall()
        rooms = []
        for row in rows:
            room = _room_row(row)
            room["message_count"] = int(row["message_count"] or 0)
            room["last_message_id"] = row["last_message_id"]
            rooms.append(room)
        return rooms

    def create_room(self, name: str, created_by: int | None = None) -> dict:
        name = name.strip()
        try:
            with self._connection() as conn:
                cur = conn.execute(
                    "INSERT INTO rooms (name, created_by, created_at) VALUES (?, ?, ?)",
                    (name, created_by, now_iso()),
                )
                room_id = int(cur.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise DuplicateRoomError(f"聊天室已存在：{name}") from exc
        return self.get_room(room_id)  # type: ignore[return-value]

    # ---- users ----

    def count_users(self) -> int:
        with self._connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
            return int(row["n"])

    def create_user(
        self,
        username: str,
        display_name: str,
        password: str,
        role: str = "member",
    ) -> dict:
        username = username.strip()
        display_name = display_name.strip() or username
        if role not in ("admin", "member"):
            raise ValueError("role 只能是 admin 或 member")
        try:
            with self._connection() as conn:
                cur = conn.execute(
                    "INSERT INTO users (username, display_name, password_hash, role, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (username, display_name, hash_password(password), role, now_iso()),
                )
                user_id = int(cur.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise DuplicateUserError(f"用户名已存在：{username}") from exc
        return self.get_user(user_id)

    def get_user(self, user_id: int) -> dict | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _user_row(row) if row else None

    def get_user_by_username(self, username: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
        return _user_row(row) if row else None

    def get_user_auth(self, username: str) -> dict | None:
        """登录校验用：只返回给服务端内部，含 password_hash。"""
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
        if not row:
            return None
        user = _user_row(row)
        user["password_hash"] = row["password_hash"]
        return user

    def list_users(self) -> list[dict]:
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY id ASC").fetchall()
        return [_user_row(row) for row in rows]

    def set_password(self, username: str, password: str) -> bool:
        with self._connection() as conn:
            cur = conn.execute(
                "UPDATE users SET password_hash = ? WHERE username = ?",
                (hash_password(password), username.strip()),
            )
            return cur.rowcount > 0

    # ---- messages ----

    def create_message(
        self,
        user_id: int,
        body: str,
        client_id: str | None = None,
        mention_user_ids: list[int] | None = None,
        room_id: int = 1,
    ) -> tuple[dict, bool]:
        """返回 (message, created)；client_id 重复时返回原消息，用于重试去重。"""
        created = False
        if client_id:
            existing = self._find_by_client_id(user_id, client_id)
            if existing:
                return existing, False
        try:
            with self._connection() as conn:
                cur = conn.execute(
                    "INSERT INTO messages (room_id, user_id, body, client_id, created_at) VALUES (?, ?, ?, ?, ?)",
                    (int(room_id), user_id, body, client_id or None, now_iso()),
                )
                message_id = int(cur.lastrowid)
                for target_id in dict.fromkeys(mention_user_ids or ()):
                    conn.execute(
                        "INSERT OR IGNORE INTO message_mentions (message_id, user_id) VALUES (?, ?)",
                        (message_id, int(target_id)),
                    )
                created = True
        except sqlite3.IntegrityError:
            existing = self._find_by_client_id(user_id, client_id) if client_id else None
            if existing:
                return existing, False
            raise
        return self._get_message(message_id), created

    def _find_by_client_id(self, user_id: int, client_id: str) -> dict | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT m.*, u.username, u.display_name FROM messages m"
                " JOIN users u ON u.id = m.user_id"
                " WHERE m.user_id = ? AND m.client_id = ?",
                (user_id, client_id),
            ).fetchone()
            if not row:
                return None
            message = _message_row(row)
            message["mentions"] = self._mentions_for(conn, [message["id"]]).get(message["id"], [])
        return message

    def _get_message(self, message_id: int) -> dict:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT m.*, u.username, u.display_name FROM messages m"
                " JOIN users u ON u.id = m.user_id WHERE m.id = ?",
                (message_id,),
            ).fetchone()
            message = _message_row(row)
            message["mentions"] = self._mentions_for(conn, [message_id]).get(message_id, [])
        return message

    @staticmethod
    def _mentions_for(conn: sqlite3.Connection, message_ids: list[int]) -> dict[int, list[dict]]:
        if not message_ids:
            return {}
        placeholders = ",".join("?" for _ in message_ids)
        rows = conn.execute(
            "SELECT mm.message_id, u.id, u.username, u.display_name FROM message_mentions mm"
            " JOIN users u ON u.id = mm.user_id"
            f" WHERE mm.message_id IN ({placeholders}) ORDER BY u.id ASC",
            message_ids,
        ).fetchall()
        result: dict[int, list[dict]] = {message_id: [] for message_id in message_ids}
        for row in rows:
            result[row["message_id"]].append(
                {
                    "id": int(row["id"]),
                    "username": row["username"],
                    "display_name": row["display_name"],
                }
            )
        return result

    def max_message_id(self, room_id: int | None = None) -> int:
        with self._connection() as conn:
            if room_id is None:
                row = conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM messages").fetchone()
            else:
                row = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) AS m FROM messages WHERE room_id = ?", (int(room_id),)
                ).fetchone()
            return int(row["m"])

    def list_messages(
        self,
        *,
        limit: int = 80,
        before_id: int | None = None,
        after_id: int | None = None,
        room_id: int | None = None,
    ) -> tuple[list[dict], bool]:
        """按 id 升序返回；has_more 表示更早（before/默认）或更晚（after）还有。"""
        limit = max(1, min(limit, 200))
        room_clause = " AND m.room_id = ?" if room_id is not None else ""
        room_params: tuple = (int(room_id),) if room_id is not None else ()
        with self._connection() as conn:
            if after_id is not None:
                rows = conn.execute(
                    "SELECT m.*, u.username, u.display_name FROM messages m"
                    " JOIN users u ON u.id = m.user_id WHERE m.id > ?" + room_clause +
                    " ORDER BY m.id ASC LIMIT ?",
                    (after_id, *room_params, limit + 1),
                ).fetchall()
                has_more = len(rows) > limit
                rows = rows[:limit]
            elif before_id is not None:
                rows = conn.execute(
                    "SELECT m.*, u.username, u.display_name FROM messages m"
                    " JOIN users u ON u.id = m.user_id WHERE m.id < ?" + room_clause +
                    " ORDER BY m.id DESC LIMIT ?",
                    (before_id, *room_params, limit + 1),
                ).fetchall()
                has_more = len(rows) > limit
                rows = list(reversed(rows[:limit]))
            else:
                rows = conn.execute(
                    "SELECT m.*, u.username, u.display_name FROM messages m"
                    " JOIN users u ON u.id = m.user_id WHERE 1 = 1" + room_clause +
                    " ORDER BY m.id DESC LIMIT ?",
                    (*room_params, limit + 1),
                ).fetchall()
                has_more = len(rows) > limit
                rows = list(reversed(rows[:limit]))
            messages = [_message_row(row) for row in rows]
            mentions = self._mentions_for(conn, [m["id"] for m in messages])
            for message in messages:
                message["mentions"] = mentions.get(message["id"], [])
        return messages, has_more


def annotate_mentions_me(messages: list[dict], viewer_id: int | None) -> list[dict]:
    """给每条消息补充 mentions_me 标记（按查看者区分）。"""
    for message in messages:
        message["mentions_me"] = bool(
            viewer_id is not None
            and any(target["id"] == viewer_id for target in message.get("mentions", []))
        )
    return messages


def _user_row(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "created_at": row["created_at"],
    }


def _room_row(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
    }


def _message_row(row: sqlite3.Row) -> dict:
    keys = row.keys()
    return {
        "id": int(row["id"]),
        "room_id": int(row["room_id"]) if "room_id" in keys else 1,
        "text": row["body"],
        "client_id": row["client_id"],
        "created_at": row["created_at"],
        "mentions": [],
        "user": {
            "id": int(row["user_id"]),
            "username": row["username"],
            "display_name": row["display_name"],
        },
    }
