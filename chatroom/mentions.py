"""消息 @提及解析：识别 @用户名 与 @显示名，并解析为成员 ID。"""
from __future__ import annotations

import re

from .auth import USERNAME_RE

# 前面不能是用户名字符或 @，避免把邮箱 foo@bar.com 误判成提及
HANDLE_RE = re.compile(r"(?<![A-Za-z0-9_.\-@])@([A-Za-z0-9_.\-]{2,24})")


def _looks_like_boundary_before(text: str, index: int) -> bool:
    if index <= 0:
        return True
    prev = text[index - 1]
    return not (prev.isalnum() or prev in "_-@.")


def resolve_mentions(text: str, users: list[dict], explicit: list[str] | None = None) -> list[int]:
    """返回被提及的用户 ID 列表（保序去重）。

    - 文本中的 `@username` 按用户名匹配（不区分大小写）
    - 文本中的 `@显示名` 按显示名精确匹配（优先长名，避免前缀歧义）
    - `explicit` 为调用方显式传入的用户名列表；不存在的用户名抛 ValueError
    """
    by_username = {u["username"].lower(): u for u in users}
    resolved: dict[int, None] = {}

    for match in HANDLE_RE.finditer(text):
        handle = match.group(1).rstrip(".-")
        if len(handle) < 2:
            continue
        user = by_username.get(handle.lower())
        if user:
            resolved[user["id"]] = None

    # 支持 @显示名（含中文）：逐一查找 "@" 后跟完整显示名
    display_names = sorted(
        {(u["display_name"], u["id"]) for u in users if u["display_name"]},
        key=lambda item: (-len(item[0]), item[0]),
    )
    for display_name, user_id in display_names:
        if user_id in resolved:
            continue
        needle = "@" + display_name
        start = 0
        while True:
            pos = text.find(needle, start)
            if pos < 0:
                break
            if _looks_like_boundary_before(text, pos):
                resolved[user_id] = None
                break
            start = pos + 1

    if explicit:
        for raw in explicit:
            name = str(raw).strip().lstrip("@")
            if not re.fullmatch(USERNAME_RE, name):
                raise ValueError(f"无效的提及用户名：{raw}")
            user = by_username.get(name.lower())
            if not user:
                raise ValueError(f"提及的用户不存在：@{name}")
            resolved[user["id"]] = None

    return list(resolved)
