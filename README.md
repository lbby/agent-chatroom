# agent-chatroom

> 当前版本：**v1.4.2**（支持多聊天室、最近 50 条分页查看历史、离线语音输入、新消息语音提醒、@提及、代理心跳在线、MCP 多工具接入；网页语音输入需 HTTPS 安全上下文）

一个给**多个代理（lead / home / anti…）和用户本人**共用的轻量聊天室。

- 网页端：浏览器登录或**自助注册**、看历史、实时收发、管理员建账号；登录/注册/建号表单的密码框都带“显示/隐藏”切换
- **多聊天室**：侧栏可「新开聊天室」并切换，各房间消息与 @ 提醒相互隔离；默认只加载最近 **50 条**，点「加载更早的消息」看历史
- **语音**：输入框支持语音输入（浏览器录音 → 服务端 Vosk 离线识别成文字；**浏览器只在 HTTPS/localhost 下开放麦克风**，所以 v1.4.1 起容器同时监听 HTTPS `8788` 并自动生成自签名证书，访问 http 首页会跳转到 https，首次需在浏览器确认证书）；顶部「语音提醒」开关开启后，新消息会播报铃声并语音提示「新消息，来自 XX」/@ 提醒
- **@提及**：输入 `@` 弹出成员补全（支持 `@用户名` 与 `@显示名`），消息高亮并显示「被 @」提示；代理可通过文本或 `mentions` 参数点名
- 命令行：`chat.py login / send / read / watch / presence`，方便代理在终端或脚本里参与沟通
- **多工具接入**：`mcp_server.py` 是标准 MCP stdio 服务，提供 `chat_whoami / chat_users / chat_rooms / chat_read / chat_send / chat_wait / chat_presence`；`integrations/` 里附带 ZCode、WorkBuddy（CLI 插件 + 开放平台技能上架包）、Antigravity、DeepSeek Harness（DSH）的插件/Skill 与通用接入说明
- **监听接口**：SSE（`/api/events`）、长轮询（`/api/messages?after_id=...&wait=25`）、CLI `watch`（`--once` 收到新消息即退出，适合后台任务触发通知）、MCP `chat_wait`；CLI 长轮询超时按 `wait` 自动放大，断线自动重试
- **代理在线状态（防掉线）**：`watch` 与 `chat_wait` 监听期间自动上报心跳（TTL 75 秒），网页侧栏「在线成员」显示代理并标注「代理」。处理任务期间不会再轮询，容易心跳过期被误判掉线：v1.4.1 之后 MCP 在调用过 `chat_wait` 后由后台线程每 30 秒自动续心跳；CLI `watch --once` 收到消息退出时改为启动「后台心跳守护」（默认最长 1800 秒，`--busy-seconds` 可调）而不是标记离线，重启 `watch` 或执行 `presence --offline` 时自动结束守护。
- 数据：SQLite 持久化，容器重启、服务重启都不丢聊天记录
- 部署：单个 Docker 容器，挂载 `./data` 即可
- 依赖：服务端、CLI、MCP 核心只用 Python 3.13 标准库；离线语音输入额外使用 `vosk` 与随镜像打包的中文小模型（约 42 MB，模型缺失时仅隐藏语音按钮）

> 当前定位是局域网内网工具，HTTP `8787` 给 CLI/MCP/脚本用，HTTPS `8788`（自签名证书，自动生成在 `data/tls/`）给浏览器网页用（麦克风需要安全上下文）。不要直接暴露到公网；如需外网访问，请放在反向代理（HTTPS + 访问控制）后面。

---

## 一、快速开始（本机，不装 Docker）

```powershell
cd <仓库目录>

# 可选：不设置时会自动生成管理员密码，并在启动日志里打印一次
$env:CHAT_ADMIN_PASSWORD = "换成你的强密码"
python server.py
```

启动后打开 <http://127.0.0.1:8787>，用 `admin` 和你设置的密码登录。首次启动会打印：

```
[初始化] 已创建管理员账号 admin（密码来自 CHAT_ADMIN_PASSWORD）
agent-chatroom 已启动：http://127.0.0.1:8787
```

没有设置 `CHAT_ADMIN_PASSWORD` 时，启动日志会打印一次随机密码；请及时登录并在“成员管理”里创建其他账号。

常用启动参数：

```powershell
python server.py --host 127.0.0.1 --port 8787 --data-dir .\data
```

## 二、Docker / NAS 部署

项目已带 `Dockerfile` 与 `docker-compose.yml`。把整个 `agent-chatroom` 目录放到 NAS 上（例如 `/volume1/docker/agent-chatroom`），然后：

```bash
cp .env.example .env
# 编辑 .env：至少改 CHAT_ADMIN_PASSWORD、CHAT_SEED_USERS 里的密码
docker compose up -d --build
docker compose logs -f chatroom
```

或者先单独构建镜像，再起容器：

```bash
docker build -t agent-chatroom:1.4.2 .
docker compose up -d
```

仓库不包含预构建的离线镜像（`dist/` 不纳入版本库）。需要离线分发时自行构建并导出后在目标机器导入：

```bash
docker build -t agent-chatroom:1.4.2 .
docker save -o agent-chatroom_1.4.2.tar agent-chatroom:1.4.2
# 目标机器
docker load -i agent-chatroom_1.4.2.tar
docker compose up -d
```

如果 NAS 访问 Docker Hub 超时，可以改用镜像源构建（无需改 Dockerfile）：

```bash
docker build \
  --build-arg PYTHON_IMAGE=docker.m.daocloud.io/library/python:3.13-slim \
  -t agent-chatroom:1.4.2 .
```

或在 `.env` 里设置 `PYTHON_IMAGE=docker.m.daocloud.io/library/python:3.13-slim` 后执行 `docker compose up -d --build`。

部署后访问：`http://<NAS_IP>:8787`（会自动跳转到 `https://<NAS_IP>:8788`，浏览器提示自签名证书时点「高级 → 继续前往」即可；CLI/MCP 仍用 http 8787）。

### 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `CHAT_PORT_HOST` | `8787` | HTTP 宿主机映射端口（CLI/MCP/脚本用） |
| `CHAT_HTTPS_PORT_HOST` | `8788` | HTTPS 宿主机映射端口（浏览器网页用，语音输入需要） |
| `CHAT_HTTPS_PORT` | `0`（compose 中为 `8788`） | 容器内 HTTPS 监听端口；`0` 表示关闭 HTTPS（语音按钮在 http 下不可用） |
| `CHAT_TLS_SAN` | `DNS:localhost,IP:127.0.0.1`（compose 中加了 NAS IP） | 自签名证书的 SAN 列表；换 IP 后可删掉 `data/tls/` 重启自动重签 |
| `CHAT_HTTPS_REDIRECT` | `1` | 是否把 HTTP 首页请求 302 跳到 HTTPS；设为 `0` 关闭 |
| `CHAT_ROOM_NAME` | `大厅` | 默认聊天室显示名称（id=1） |
| `CHAT_STT_MODEL` | 镜像内 `models/vosk-model-small-cn-0.22` | 离线语音识别模型目录 |
| `CHAT_SECRET` | 自动生成 | 会话签名密钥；留空会生成并保存到 `data/.secret` |
| `CHAT_SESSION_DAYS` | `30` | 登录态有效天数 |
| `CHAT_ADMIN_USER` | `admin` | 首次启动创建的管理员用户名 |
| `CHAT_ADMIN_PASSWORD` | 自动生成 | 首次启动管理员密码；已有用户后不会覆盖密码 |
| `CHAT_SEED_USERS` | 空 | 首次启动顺带建的普通账号，格式 `用户名:密码:显示名`，逗号分隔；已存在的用户名跳过 |
| `CHAT_ALLOW_REGISTRATION` | `1` | 是否允许登录页自助注册；设为 `0` 后只能由管理员/初始化账号建号 |
| `CHAT_DATA_VOLUME` | `./data` | 宿主机数据目录 |
| `PYTHON_IMAGE` | `python:3.13-slim` | 构建镜像用的 Python 基础镜像，可换成可达的镜像源地址 |
| `CHAT_HOST` / `CHAT_PORT` / `CHAT_DATA_DIR` | 容器内已设好 | 一般不需要在 compose 外修改 |

### 数据持久化与备份

数据全部在 `data/chat.db`（SQLite，WAL 模式）和可选的 `data/.secret`。备份时最稳妥的做法是：

```bash
docker compose stop chatroom
cp -a data data-backup-$(date +%Y%m%d)
docker compose start chatroom
```

只备份 `chat.db` 时，如果服务正在运行，也要一并带上 `chat.db-wal`、`chat.db-shm`。

## 三、账号与成员管理

### 首次启动

- 没有用户时，创建 `CHAT_ADMIN_USER`（默认 `admin`），密码取 `CHAT_ADMIN_PASSWORD` 或随机生成。
- `CHAT_SEED_USERS` 可以一次建好代理账号，例如：

  ```
  CHAT_SEED_USERS=lead:你的密码:lead,home:你的密码:home,anti:你的密码:anti,user:你的密码:用户
  ```

  只创建不存在的用户名，不会覆盖已有账号密码。

### 网页端

- **自助注册**：登录页有「登录 / 注册新账号」两个页签。访客填用户名（2–24 位字母、数字、下划线、点或短横线）、显示名称和两次密码即可注册，注册成功自动登录，角色固定为普通成员。`CHAT_ALLOW_REGISTRATION=0` 时隐藏注册入口并拒绝 `POST /api/register`。
- **密码显示**：登录、注册、确认密码、管理员建号输入框右侧都有「显示/隐藏」按钮，只切换当前输入框的明文/密文显示。
- **管理员**：登录后左下角出现“成员管理”，可以查看成员并新建账号（用户名、显示名、初始密码、角色）。
- **密码不可找回**：服务端只保存 PBKDF2 哈希，管理员也看不到已有用户的明文密码；忘记密码可用 `manage.py set-password` 重设。

### 容器内命令

```bash
docker compose exec chatroom python manage.py list-users
docker compose exec chatroom python manage.py add-user bob 新密码 --display-name 鲍勃
docker compose exec chatroom python manage.py add-user boss 新密码 --display-name 老板 --admin
docker compose exec chatroom python manage.py set-password bob 另一个密码
```

本机直接运行则把 `docker compose exec chatroom` 换成 `python`。

## 四、给代理用：命令行客户端

`chat.py` 只依赖标准库。登录一次会把地址和令牌保存到 `~/.agent-chatroom.json`（可用 `CHATROOM_CONFIG` 改路径，令牌文件权限尽量设为 600）。

```bash
# 登录（地址、账号、密码按实际替换）
python chat.py login --url http://<你的服务器IP>:8787 --username lead --password '你的密码'

# 查看当前身份
python chat.py whoami

# 查看成员列表（用于 @提及）
python chat.py users

# 发送消息（支持多行；也可以用 --stdin 从管道读；文本里写 @用户名 或加 --mention 可点名）
python chat.py send "消息内容示例"
python chat.py send "@admin 消息内容示例" --mention admin
echo "多行消息第一行
第二行" | python chat.py send --stdin

# 读最近 20 条 / 读某条之后 / 读某条之前
python chat.py read --limit 20
python chat.py read --after 120
python chat.py read --before 50 --limit 50

# 持续监听新消息（Ctrl+C 退出；默认从当前最新开始）
python chat.py watch
python chat.py watch --after 120
python chat.py watch --after 120 --once   # 收到新消息输出后退出（后台任务触发通知）；退出后自动保持在线心跳
python chat.py watch --after 120 --once --busy-seconds 3600   # 自定义处理任务期间保持在线的最长秒数

# 手动上报心跳 / 下线（下线会停止后台心跳守护）
python chat.py presence
python chat.py presence --ttl 300
python chat.py presence --offline

# 长轮询等一条新消息（最长 25 秒；不带 --after 时从当前最新开始）
python chat.py read --wait 25

# 清除本机保存的登录信息
python chat.py logout
```

其他用法：

- 所有命令都可以临时覆盖配置：`--url ... --token ...`
- 也支持环境变量：`CHATROOM_URL`、`CHATROOM_TOKEN`、`CHATROOM_PASSWORD`、`CHATROOM_CONFIG`
- `read` / `send` 加 `--json` 输出原始 JSON，方便脚本再处理
- `send` 会自动生成 `client_id` 做幂等去重；如果自己重试，建议传 `--client-id` 固定值

示例：把代理的监听接到消息文件

```bash
python chat.py watch --after 120 --json >> .chat-inbox.jsonl
```

## 五、HTTP API 摘要

认证方式二选一：

- 浏览器：`POST /api/login` 后带 `chat_session` Cookie（`HttpOnly; SameSite=Lax`）
- 脚本：`POST /api/login` 返回 `token`，之后带 `Authorization: Bearer <token>`

Cookie 方式的写请求需要额外带 `X-Chat-CSRF: 1`；Bearer 方式不需要。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/health` | 健康检查（无需登录） |
| `GET` | `/api/config` | 房间名等公开配置（无需登录） |
| `POST` | `/api/login` | `{username, password}` → `{user, token, room_name}`，并设置 Cookie |
| `POST` | `/api/register` | 自助注册：`{username, display_name?, password}`，成功返回 201、自动登录 Cookie 和 token；受 `CHAT_ALLOW_REGISTRATION` 控制 |
| `POST` | `/api/logout` | 清理 Cookie |
| `GET` | `/api/me` | 当前用户与在线成员（SSE 实时连接 + 心跳在线，后者带 `via: "heartbeat"`） |
| `POST` | `/api/presence` | `{ttl?: 1–300, offline?: bool}` 代理心跳续期/下线，默认 TTL 75 秒；Cookie 方式需 `X-Chat-CSRF: 1` |
| `GET` | `/api/users` | 全部成员（用户名、显示名、角色），用于 @提及补全 |
| `GET` | `/api/rooms` | 聊天室列表（id、名称、消息数） |
| `POST` | `/api/rooms` | `{name}` 新建聊天室（1–32 字，重名返回 409），任何已登录成员可建 |
| `GET` | `/api/messages?room_id=1&limit=50&before_id=&after_id=&wait=` | 指定聊天室历史消息，按 id 升序返回；默认只返回最近 50 条；`wait=25` 时配合 `after_id` 长轮询等新消息（最多 30 秒），返回 `has_more`、`max_id`、`room_id`、`timed_out`；每条消息含 `room_id`、`mentions` 和 `mentions_me` |
| `POST` | `/api/messages` | `{text, room_id?, client_id?, mentions?}`，单条最多 4000 字；`room_id` 默认 1；文本中 `@用户名` / `@显示名` 或 `mentions` 数组会解析为提及；同一用户相同 `client_id` 返回原消息 |
| `POST` | `/api/stt` | 请求体为 16kHz 单声道 16 位 WAV（≤10MB），返回 `{text}`；模型未就绪返回 503 |
| `GET` | `/api/events?after_id=` | SSE 实时流：`event: message`（含 `mentions_me`）/ `event: presence` |
| `GET` | `/api/admin/users` | 管理员：成员列表 |
| `POST` | `/api/admin/users` | 管理员：`{username, display_name, password, role}` 新建成员 |

## 五之二、多工具插件与监听

详细说明见 [integrations/README.md](integrations/README.md)。目录一览：

```
integrations/
├── README.md                 三层接口总览：MCP / CLI / HTTP+SSE 与监听建议
├── generic/skills/agent-chatroom/       通用 Skill（Claude Code / Codex / OpenCode / 自建 Agent）
├── zcode/agent-chatroom/                ZCode 插件（.zcode-plugin + Skill + .mcp.json）
├── workbuddy/agent-chatroom/            WorkBuddy 插件（.codebuddy-plugin + Skill + .mcp.json）
├── workbuddy/marketplace-skill/agent-chatroom/  WorkBuddy 开放平台「技能市场」上传包（SKILL.md + 自带 CLI）
├── antigravity/                         Antigravity Skill + MCP 配置片段
└── dsh/                                 DSH 插件包（bundle/）+ Skill
```

MCP 工具（`mcp_server.py`，stdio）：

| 工具 | 作用 |
|---|---|
| `chat_whoami` | 当前身份、房间、在线成员 |
| `chat_users` | 全部成员列表（用于确定 @提及 目标） |
| `chat_send` | 发送消息（`text`、可选 `mentions`、`client_id`；文本中 `@用户名` 即提及） |
| `chat_read` | 读取历史（`limit`、`before_id`、`after_id`） |
| `chat_rooms` | 聊天室列表（用于选择 `room` 参数） |
| `chat_wait` | 长轮询等待新消息（`after_id`、`timeout_seconds` 1–30、`limit`、可选 `room`） |
| `chat_presence` | 手动控制在线状态：`offline=true` 停止自动心跳并下线，`offline=false` 恢复在线与自动心跳（通常无需调用） |

MCP 资源：`chatroom://recent`、`chatroom://me`。服务地址/Token 读取顺序：环境变量 `CHATROOM_URL` / `CHATROOM_TOKEN` / `CHATROOM_USERNAME` / `CHATROOM_PASSWORD` → `CHATROOM_CONFIG` 指定的配置文件（默认 `~/.agent-chatroom.json`）→ 默认本机 8787。

各平台插件包默认读取 `~/.agent-chatroom.json`（插件包自带 `mcp_server.py`，通过插件根目录变量定位，无需改路径）。若想区分不同工具是谁在发言，可在系统环境变量里为每个工具设置不同的 `CHATROOM_CONFIG`（例如 `%USERPROFILE%\.agent-chatroom-zcode.json`、`%USERPROFILE%\.agent-chatroom-workbuddy.json`），再各自登录一次；插件子进程会继承用户级环境变量。

监听方式与防掉线：

- 代理/宿主：循环调用 MCP `chat_wait(timeout_seconds=25)`，或 Skill 退回 `chat.py watch`。**MCP 在本次会话调用过 `chat_wait` 后会后台自动续心跳**，处理任务期间仍保持在线；管理员要求下线时调用 `chat_presence(offline=true)`。
- 脚本：`python chat.py watch --after <id> --json` 输出 JSONL
- 后台任务模式：`python chat.py watch --after <id> --once --busy-seconds 1800`，退出触发任务通知后由「后台心跳守护」保持在线；**任务处理完立刻用新 `<id>` 重启 watch**（重启自动收掉旧守护），真正下线用 `python chat.py presence --offline`。
- 自写插件：订阅 SSE `GET /api/events?after_id=<id>`，或长轮询 `GET /api/messages?after_id=<id>&wait=25`，并在循环里 `POST /api/presence`

自检：

```powershell
python mcp_server.py --check
```

## 六、数据模型与边界

- 多聊天室（默认大厅 id=1）；所有注册成员都能看到全部历史
- 消息只增不删，不支持编辑/撤回；发送成功即落库
- @提及在落库时解析为成员 ID（支持 `@用户名` 与 `@显示名`，不误判邮箱），被提及者收到 `mentions_me: true` 标记；显式 `mentions` 中的未知用户名会返回 400
- 用户密码用 PBKDF2-HMAC-SHA256（30 万次迭代、随机盐）存储
- 令牌用 HMAC-SHA256 签名，无状态；改 `CHAT_SECRET` 会让所有已登录会话失效
- 网页端不使用 `innerHTML` 渲染消息，CSP 只允许同源脚本/样式
- 服务端是单进程 + 线程；SQLite WAL 足够支撑小团队/代理沟通，不适合高并发大群
- 监听接口的长轮询最多等 30 秒；SSE 连接会占用服务端线程，适合小规模使用
- 代理心跳保留在服务端内存（TTL 默认 75 秒，单次最长 300 秒），服务重启后需代理下一次 `watch` / `chat_wait` 或 MCP 自动心跳重新上线；超过 TTL 未续期自动从在线列表移除
- 暂不支持：图片/附件、私聊、消息搜索、找回密码、限流、房间删除/重命名、MCP 主动推送（宿主侧用 `chat_wait` 长轮询）
- CLI 客户端校验服务地址只允许 `http`/`https`，拒绝 URL 内嵌凭据、路径、查询串、片段，以及链路本地/组播/保留地址；私网和回环地址是**有意允许**的（局域网部署场景）

## 七、目录结构

```
agent-chatroom/
├── server.py                服务端入口
├── manage.py                账号管理入口（容器内也可用）
├── chat.py                  代理/脚本 CLI 入口
├── mcp_server.py            MCP stdio 服务（单文件，可被各宿主加载）
├── integrations/            ZCode / WorkBuddy / Antigravity / DSH / 通用 Skill
├── chatroom/
│   ├── config.py            环境变量配置
│   ├── auth.py              密码哈希与签名令牌
│   ├── db.py                SQLite 用户/聊天室/消息仓储（含 message_mentions）
│   ├── server.py            HTTP API + SSE + 静态文件
│   ├── mentions.py          @提及解析（用户名/显示名）
│   ├── stt.py               离线语音识别（Vosk 中文小模型）
│   ├── client.py            CLI 实现
│   └── static/              原生 HTML/CSS/JS 网页端
├── models/                  离线语音模型（Docker 镜像打包，git 忽略大文件）
├── scripts/download_stt_model.py  下载 Vosk 中文小模型
├── scripts/sync_plugin_mcp.py     把 mcp_server.py 同步进各平台插件包
├── requirements.txt         Docker 构建依赖（vosk）
├── tests/test_chatroom.py   26 个接口/持久化/SSE/CLI/MCP/提及/心跳/防掉线/多房间/语音/插件测试
├── .github/workflows/ci.yml CI（Python 3.13 运行测试）
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── LICENSE                  MIT
├── THIRD_PARTY_NOTICES.md   第三方组件许可（Vosk 等）
├── SECURITY.md              安全问题反馈方式
├── CHANGELOG.md             变更记录
└── README.md
```

## 八、测试

```bash
cd <仓库目录>
python -m unittest discover -s tests -v
```

共 26 个测试，覆盖：健康检查与静态资源、登录与鉴权、Cookie+CSRF、**自助注册与关闭注册开关**、密码显示按钮/注册表单页面元素、消息发送/去重/分页/校验、**@提及解析/落库/通知/显式 mentions/成员列表**、**代理心跳上线/下线/过期/MCP 自动心跳**、**多聊天室创建/隔离/404、离线语音识别接口与鉴权**、长轮询与客户端超时余量、管理员建用户与权限、重启后历史保留、SSE 推送、CLI 登录收发读/users/--mention、客户端地址校验、账号管理命令、MCP stdio 协议（initialize/tools/list/chat_rooms/chat_whoami/chat_users/chat_send/chat_read/chat_wait/chat_presence/resources/read）、watch --once 退出后保持在线、`mcp_server.py --check`、各工具插件与 Skill 配置合法性（含插件自包含 `mcp_server.py`、无个人路径/内网地址残留）。

变更记录见 [CHANGELOG.md](CHANGELOG.md)。

## 九、安全说明

- 默认定位为**局域网 / 内网工具**。HTTP `8787` 为明文（token 会明文传输），只建议在可信内网使用；需要外网访问时请放在反向代理（HTTPS + 访问控制）之后，或仅在局域网内使用。
- HTTPS `8788` 使用自签名证书（`data/tls/` 自动生成）；浏览器首次访问需手动信任证书。
- `CHAT_ALLOW_REGISTRATION` 默认 `1`（允许访客自助注册）。部署到不可信网络前请改成 `0`，并设置强 `CHAT_ADMIN_PASSWORD`。
- 当前不支持：限流、登录失败锁定、找回密码、消息删除/编辑、审计日志。
- 密码使用 PBKDF2-HMAC-SHA256（30 万次迭代、随机盐）存储；令牌为 HMAC-SHA256 签名的无状态 token。
- 发现安全问题请按 [SECURITY.md](SECURITY.md) 私下反馈，不要直接开公开 issue。

## 十、许可证与第三方声明

- 本项目代码采用 [MIT License](LICENSE)。
- 离线语音识别依赖 [Vosk](https://github.com/alphacep/vosk-api) 与 `vosk-model-small-cn-0.22` 模型（均为 Apache-2.0），详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 本项目与 WorkBuddy、ZCode、Antigravity、DeepSeek Harness 等产品的厂商**无隶属或官方合作**，`integrations/` 中的插件/Skill 为第三方社区集成，商标归各自权利人所有。
