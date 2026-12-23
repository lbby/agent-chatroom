"""本地账号管理：在容器里用 `docker compose exec chatroom python manage.py ...`。"""
from __future__ import annotations

import argparse
import re
import sys

from .auth import USERNAME_RE
from .config import Config
from .db import Database, DuplicateUserError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="agent-chatroom 账号管理")
    parser.add_argument("--data-dir", default=None, help="数据目录（默认取 CHAT_DATA_DIR）")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add-user", help="新增用户")
    add.add_argument("username")
    add.add_argument("password")
    add.add_argument("--display-name", default="")
    add.add_argument("--admin", action="store_true")

    sub.add_parser("list-users", help="列出用户")

    pwd = sub.add_parser("set-password", help="修改密码")
    pwd.add_argument("username")
    pwd.add_argument("password")

    args = parser.parse_args(argv)
    config = Config.from_env(data_dir=args.data_dir)
    db = Database(config.db_path)

    if args.command == "add-user":
        if not re.fullmatch(USERNAME_RE, args.username):
            print("用户名需为 2–24 位字母、数字、下划线、点或短横线", file=sys.stderr)
            return 1
        if len(args.password) < 6:
            print("密码至少 6 位", file=sys.stderr)
            return 1
        display_name = args.display_name.strip() or args.username
        try:
            user = db.create_user(
                args.username, display_name, args.password, "admin" if args.admin else "member"
            )
        except DuplicateUserError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"已创建：{user['username']}（{user['display_name']}，{user['role']}）")
        return 0
    if args.command == "list-users":
        for user in db.list_users():
            print(f"{user['id']:>3}  {user['username']:<20}  {user['display_name']:<20}  {user['role']}")
        return 0
    if args.command == "set-password":
        if len(args.password) < 6:
            print("密码至少 6 位", file=sys.stderr)
            return 1
        if not db.set_password(args.username, args.password):
            print(f"用户不存在：{args.username}", file=sys.stderr)
            return 1
        print(f"已修改 {args.username} 的密码")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
