"""把仓库根目录的 mcp_server.py 同步到各平台插件包内，保证插件自包含可分发。

用法：python scripts/sync_plugin_mcp.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "mcp_server.py"
TARGETS = [
    ROOT / "integrations/workbuddy/agent-chatroom/mcp_server.py",
    ROOT / "integrations/zcode/agent-chatroom/mcp_server.py",
    ROOT / "integrations/dsh/bundle/mcp_server.py",
]


def sync() -> int:
    changed = 0
    for dst in TARGETS:
        if dst.exists() and dst.read_bytes() == SRC.read_bytes():
            print(f"已是最新：{dst.relative_to(ROOT)}")
            continue
        shutil.copyfile(SRC, dst)
        print(f"已同步：{dst.relative_to(ROOT)}")
        changed += 1
    return changed


if __name__ == "__main__":
    sys.exit(0 if sync() >= 0 else 1)
