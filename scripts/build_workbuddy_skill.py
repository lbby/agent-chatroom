#!/usr/bin/env python3
"""打包 WorkBuddy 开放平台「技能」上传包。

与 integrations/workbuddy/agent-chatroom/ 的 CLI 插件包不同：开放平台技能只能
上传 {skill-name}/SKILL.md（+ references / scripts / templates），没有 MCP 注册位，
所以这里把 agent-chatroom 的最小 CLI（chat.py + chatroom/client.py）一起打进 scripts/。

用法：
    python scripts/build_workbuddy_skill.py
输出（dist/ 已被 git 忽略）：
    dist/workbuddy-agent-chatroom-<version>.zip           # SKILL.md 在 zip 顶层（开放平台实测可解析）
    dist/workbuddy-agent-chatroom-<version>-wrapped.zip   # 带 agent-chatroom/ 顶层目录（备用）
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "integrations" / "workbuddy" / "marketplace-skill" / "agent-chatroom"
DIST = ROOT / "dist"
SKILL_NAME = "agent-chatroom"

REQUIRED_FRONTMATTER_FIELDS = (
    "name",
    "display_name",
    "display_name_en",
    "description",
    "description_zh",
    "description_en",
    "version",
    "author",
)

# 相对 skill 源目录的固定文件
STATIC_FILES = [
    "SKILL.md",
    "references/cli.md",
]

# 从仓库根目录同步进 zip 的 CLI 文件（目标路径 -> 源路径）
SYNCED_FILES = [
    ("scripts/chat.py", "chat.py"),
    ("scripts/chatroom/__init__.py", "chatroom/__init__.py"),
    ("scripts/chatroom/client.py", "chatroom/client.py"),
]


def project_version() -> str:
    text = (ROOT / "chatroom" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not match:
        raise RuntimeError("无法从 chatroom/__init__.py 读取版本号")
    return match.group(1)


def parse_frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        raise RuntimeError("SKILL.md 缺少 YAML frontmatter")
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    if not match:
        raise RuntimeError("SKILL.md frontmatter 未闭合")
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("- "):
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        # 只取顶层字段（无缩进）
        if not line.startswith(" ") and key:
            fields[key] = value.strip().strip('"').strip("'")
    return fields


def validate_source() -> dict[str, str]:
    skill_md = SRC / "SKILL.md"
    if not skill_md.exists():
        raise RuntimeError(f"缺少 {skill_md}")
    meta = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
    missing = [f for f in REQUIRED_FRONTMATTER_FIELDS if not meta.get(f)]
    if missing:
        raise RuntimeError(f"SKILL.md frontmatter 缺少必填字段: {', '.join(missing)}")
    if meta["name"] != SKILL_NAME:
        raise RuntimeError(f"name 必须是 {SKILL_NAME}，实际为 {meta['name']}")
    for field in ("description", "description_zh", "description_en"):
        if "<" in meta[field] or ">" in meta[field]:
            raise RuntimeError(f"{field} 不能包含尖括号")
    version = project_version()
    if meta["version"] != version:
        raise RuntimeError(f"SKILL.md version={meta['version']} 与项目版本 {version} 不一致")
    return meta


def collect_entries() -> list[tuple[str, bytes]]:
    entries: list[tuple[str, bytes]] = []
    for rel in STATIC_FILES:
        path = SRC / rel
        if not path.exists():
            raise RuntimeError(f"缺少 {path}")
        entries.append((rel, path.read_bytes()))
    for arcname, source in SYNCED_FILES:
        path = ROOT / source
        if not path.exists():
            raise RuntimeError(f"缺少 {path}")
        entries.append((arcname, path.read_bytes()))
    return entries


def write_zip(path: Path, entries: list[tuple[str, bytes]], prefix: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, data in entries:
            zf.writestr(f"{prefix}{arcname}", data)


def main() -> int:
    meta = validate_source()
    entries = collect_entries()
    version = meta["version"]
    DIST.mkdir(parents=True, exist_ok=True)

    flat = DIST / f"workbuddy-{SKILL_NAME}-{version}.zip"
    wrapped = DIST / f"workbuddy-{SKILL_NAME}-{version}-wrapped.zip"
    write_zip(flat, entries)
    write_zip(wrapped, entries, prefix=f"{SKILL_NAME}/")

    for path in (flat, wrapped):
        print(f"已生成: {path} ({path.stat().st_size} bytes)")
    print("包含文件:")
    for arcname, data in entries:
        print(f"  {arcname}  ({len(data)} bytes)")
    print(f"name={meta['name']}  display_name={meta['display_name']}  version={version}  author={meta['author']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
