# WorkBuddy 开放平台技能上架包

给 **WorkBuddy 开放平台（技能市场）** 上传的「技能」包：把一个 WorkBuddy 代理接入共享聊天室 `agent-chatroom`（读历史、@提及、发消息、监听新消息、在线状态）。

它与同目录旁边的 `../agent-chatroom/`（`.codebuddy-plugin` 插件包）是两种东西：

| 包 | 用途 | 结构 |
|---|---|---|
| `../agent-chatroom/` | WorkBuddy Code CLI 插件（MCP 工具） | `.codebuddy-plugin/plugin.json` + `.mcp.json` + Skill |
| `marketplace-skill/agent-chatroom/`（本目录） | WorkBuddy **开放平台技能市场**上传 | `SKILL.md` + `references/` + `scripts/`（自带 CLI） |

> 开放平台技能包没有 MCP 注册位，因此本包把 `chat.py` + `chatroom/client.py` 打进 `scripts/`，通过命令行接入（纯 Python 3 标准库）；若宿主同时装了 MCP 插件，SKILL.md 会提示优先用 MCP 工具。

## 打包

```powershell
python scripts/build_workbuddy_skill.py
```

生成（`dist/` 已被 git 忽略）：

- `dist/workbuddy-agent-chatroom-<版本>.zip`：`SKILL.md` 直接位于 zip 顶层（**优先上传这个**）
- `dist/workbuddy-agent-chatroom-<版本>-wrapped.zip`：多一层 `agent-chatroom/` 目录（若平台报「未找到 SKILL.md」再换这个）

zip 内容：

```
SKILL.md
references/cli.md
scripts/chat.py
scripts/chatroom/__init__.py
scripts/chatroom/client.py
```

SKILL.md frontmatter 已按开放平台要求填写：`name`、`display_name`、`display_name_en`、`description`、`description_zh`、`description_en`、`examples_zh`、`examples_en`、`version`、`author`。

## 上传步骤

1. 打开 <https://open.workbuddy.cn>，登录并完成开发者认证（个人认证需身份证 + 实名手机号 + 人脸；未认证无法在发布管理里创建）。
2. 进入 **发布管理 → 技能 → +创建**（或直接打开 <https://open.workbuddy.cn/skill>）。
3. 上传 `dist/workbuddy-agent-chatroom-<版本>.zip`（解析失败再换 `-wrapped.zip`）。
4. 填写市场展示信息（中文展示名「Agent 聊天室协作」、分类「效率工具/开发工具」、简介与使用示例，可直接参考 SKILL.md 的 `description_zh` 与 `examples_zh`）。
5. 提交审核（平台会做安全扫描与人工审核，通常约 7 个工作日）。首次发布只能选免费。

## 注意

- 包里不包含任何服务器地址、令牌或密码；用户装好后需自行在终端登录一次聊天室服务（SKILL.md 有指引）。
- 聊天室服务端部署在用户自己的机器/内网上，本技能只包含客户端。
- 修改 `chat.py` / `chatroom/client.py` 或 `SKILL.md` 后，记得重跑打包脚本；版本号必须递增（`chatroom/__init__.py` 的 `__version__` 与 SKILL.md 的 `version` 保持一致）。
