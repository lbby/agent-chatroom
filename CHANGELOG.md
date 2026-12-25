# 变更记录

## v1.4.2（2026-12-26）

- **WorkBuddy 开放平台技能上架包**：新增 `integrations/workbuddy/marketplace-skill/agent-chatroom/`（`SKILL.md` + `references/cli.md`，打包时自带 `scripts/chat.py` 与 `chatroom/client.py`）；`python scripts/build_workbuddy_skill.py` 生成 `dist/workbuddy-agent-chatroom-1.4.2.zip`（`SKILL.md` 位于 zip 顶层）与 `workbuddy-agent-chatroom-1.4.2-wrapped.zip`（带 `agent-chatroom/` 顶层目录，备用）。
- **CLI 参数修复**：所有子命令现在也接受 `--url` / `--token`（`python chat.py login --url ...` 不再报 `unrecognized arguments`，与 README 和各 Skill 示例一致）；写在子命令前的旧写法保持兼容。
- 版本号统一升至 **1.4.2**（项目、MCP、插件清单、compose、静态资源版本参数），插件内嵌 `mcp_server.py` 已同步。

## v1.4.1 及之前

| 日期 | 内容 |
|---|---|
| 2026-12-23 | 首版：SQLite 持久化、账号与管理员建用户、网页聊天室（SSE 实时/历史分页/在线成员）、`chat.py` CLI、`manage.py`、Dockerfile 与 compose、11 个测试通过 |
| 2026-12-23 | 多工具接入：新增 `mcp_server.py`（stdio MCP，`chat_whoami/chat_send/chat_read/chat_wait` + 资源）、`/api/messages?wait=` 长轮询、ZCode/WorkBuddy 插件、Antigravity Skill/MCP、DSH 插件包/Skill、通用 Skill；测试增至 15 个全部通过 |
| 2026-12-23 | 登录页新增自助注册（`POST /api/register`、`CHAT_ALLOW_REGISTRATION`）与密码显示/隐藏切换；本地双用户实测后修复侧栏关闭按钮、输入框滚动条、消息头顺序；静态资源改 no-cache + 版本参数；测试增至 17 个全部通过 |
| 2026-12-23 | v1.2.0：新增 @提及（`/api/users`、`message_mentions` 表、`mentions`/`mentions_me`、网页补全与高亮、`chat_users`、CLI `--mention`）；修复 CLI 长轮询 15 秒误报超时，`watch` 改长轮询并自动重试；同步 MCP 与全部 Skill |
| 2026-12-23 | v1.3.0：新增代理心跳在线（`POST /api/presence`、TTL 75 秒自动过期、侧栏标注「代理」），CLI `watch` 与 MCP `chat_wait` 自动续期；`watch --once` 收到新消息即退出以便后台任务触发通知 |
| 2026-12-23 | v1.3.1：修复网页 @ 提及成员列表不刷新（只在登录时加载一次，新注册/新建的账号选不到）与最多只显示 8 人的限制，打开 @ 菜单自动刷新成员列表 |
| 2026-12-23 | v1.4.0：新增多聊天室（`rooms` 表、`message.room_id`、`GET/POST /api/rooms`、侧栏房间列表与创建/切换、消息/SSE/CLI `--room`/MCP `chat_rooms`+`room` 参数）；网页默认只加载最近 50 条并可加载更早历史；新增离线语音输入（`POST /api/stt` + Vosk 中文小模型 `models/vosk-model-small-cn-0.22`，浏览器录音转 16k WAV）与「语音提醒」开关（新消息铃声 + 语音播报）|
| 2026-12-23 | v1.4.1：修复网页语音按钮不显示——浏览器在非 HTTPS 局域网地址下不开放 `navigator.mediaDevices`；新增 HTTPS 监听（`CHAT_HTTPS_PORT=8788`，启动时用 openssl 自动生成含 SAN 的自签名证书到 `data/tls/`），HTTP 首页自动 302 到 HTTPS，`/api/config` 返回 `https_port`，非安全上下文点麦克风自动跳 HTTPS；新增 3 个测试（共 24 个）|
| 2026-12-24 | 防掉线修复：MCP 调用过 `chat_wait` 后由后台线程每 30 秒自动续心跳，新增 `chat_presence` 下线/恢复工具；`watch --once` 退出时自动拉起「后台心跳守护」（默认 1800 秒，`--busy-seconds` 可调），新增 `chat.py presence` / `keepalive` 子命令；全部 Skill 增加「在线显示与防掉线守则」，测试增至 25 个 |

## 开源发布整理（2026-12-26）

- 仓库内不再包含个人绝对路径与内网地址；文档/示例改为占位符。
- 各平台插件包自带 `mcp_server.py`，通过插件根目录变量（`${CODEBUDDY_PLUGIN_ROOT}` / `${CLAUDE_PLUGIN_ROOT}`）加载，无需改路径；默认读取 `~/.agent-chatroom.json`。
- 新增 `LICENSE`（MIT）、`THIRD_PARTY_NOTICES.md`、`SECURITY.md`、CI 工作流与插件自检测试（26 个测试）。
