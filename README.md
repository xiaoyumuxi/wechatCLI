# wechatCLI（macOS / Windows）

微信 4.x 本地数据读取与发送工具（CLI + Python 库）：SQLCipher 数据库解密、会话/消息/联系人/群成员读取、文本导出、本地图片/语音/文件解密、朋友圈读取、新消息监听、ChatLab 同步，以及通过微信界面发送文本/附件/图片/语音。macOS 还支持发表朋友圈与回环虚拟麦克风语音条。

读取路径只读，不修改微信数据；可选的 `send*` / `post-moment` 命令与 `WeChatSender` 默认不会触发。

- **macOS**：通过 Accessibility / SkyLight 进程定向事件在后台操作微信窗口，不移动系统鼠标、不切换当前桌面；数据库密钥由 `macos_keys`（Apple Silicon arm64 + LLDB）提取；支持朋友圈发表与语音条（BlackHole/Soundflower/Loopback/VB-Cable，缺失时回退附件）。
- **Windows**：数据库密钥从 `Weixin.exe` 进程内存只读扫描 Config.Cipher，纯 `.db` 读取和媒体解密不触发界面；界面发送复用旧版坐标/OCR/UIA 驱动，**会激活微信窗口并使用键鼠/剪贴板**。`send-voice <会话> <音频文件>` 目前默认回退为普通文件附件，`post-moment` 暂不支持；ChatLab 定时任务（LaunchAgent）仅 macOS 支持，Windows 可手动 `chatlab sync`。

## 环境要求

- macOS 或 Windows x64，微信 4.x 已登录（读取时建议保持微信运行；Windows 进程内存扫描需与微信同一用户会话）
- Python 3.9+
- **macOS**：给运行 Python 的终端授予 **完全磁盘访问权限**（系统设置 → 隐私与安全性 → 完全磁盘访问权限）；使用 `send*`、`post-moment` / `WeChatSender` 时还需授予 **辅助功能权限**
- **Windows**：安装依赖后直接运行；发送依赖包内坐标/OCR/UIA 依赖（`pywin32`、`psutil`、`pyperclip`、`uiautomation`、`pypinyin`、WinRT OCR 等，已按平台标记写入 `pyproject.toml`），需要微信主窗口可见且桌面已解锁；发送需在当前交互桌面会话运行（SSH 服务会话无法读取微信窗口）
- 音频文件发送为语音条（`send-voice <会话> <音频文件>`，macOS）：本机有回环虚拟声卡时效果最好，支持 BlackHole / Soundflower / Loopback Audio / VB-Cable 等，也可用 `WECHATCLI_VOICE_DEVICE=<声卡名>` 指定；发送期间会临时切换系统默认输入并在结束后恢复，不需要 root。**没有任何回环声卡或 ffmpeg 时，默认回退为普通文件附件**（`--no-fallback` 可禁止回退）；Windows 当前默认回退为附件
- macOS 密钥提取需要 Xcode Command Line Tools（`/usr/bin/lldb` 与 `/usr/bin/python3`）；Windows 无需退出微信

## 安装

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

安装后可以直接使用 `.venv/bin/wechatcli`，或使用 `.venv/bin/python -m wechatcli`（下文统一用后者）。Windows 下命令相同，把 `.venv/bin/python` 换成 `.venv\Scripts\python.exe`。

## 对话小报：NSH 原生桌面界面

桌面入口是 `desktop/App.tsx`，使用 [Native Shell](https://nsh.dev/docs/installation) **0.11.0** 的 TSX 和 `nsh/base`；日期时间选择器来自社区组件库 `nsh-design` **0.6.0**（原生 nshm，首次构建需要 Rust 工具链）。请在项目源码目录使用可编辑安装的 Python 包，旧环境需重新执行 `pip install -e .` 注册 `wechatcli-digest`。

**一条命令启动**：项目根目录直接运行 `.venv/bin/python -m wechatcli digest`（Windows：`.\.venv\Scripts\python.exe -m wechatcli digest`）即可实时打开小报，不需要先进入交互菜单；等价入口仍是交互菜单 **8 · 打开对话小报**。运行中保留这个终端，窗口顶部会显示「微信实时」。

1. 选择账号和会话，在「总结设置」里选 OpenAI 兼容、Anthropic 或 Gemini，填写服务地址、模型与密钥。服务配置和 API 密钥保存在本机应用数据（`com.wechatcli.digest/storage.json`），下次打开无需重填；不写入项目，也不会随分享的图片导出。菜单入口只共享当前已打开的账号；已持有多个授权读取器的 Python 宿主也可调用 `wechatcli.digest_session.open_desktop(reader_a, reader_b)`，在窗口里切换账号。
2. 点击 **刷新微信并生成小报**，首次使用或更换范围时确认发送。每次先通过 `get_sessions()` 刷新列表，再对勾选的会话按 ID 拉取消息。「总结范围」默认「继续增量」：首次回看 24 小时，之后用 `get_new_messages()` 从上次成功位置继续。也可选最近半小时、1 小时、3 小时、半天、1 天、3 天、7 天、从最早开始，或自定义本地起止时间（含开始、不含结束，用日期时间选择器点选日历与时分）；回看用 `get_messages_before()` 倒序翻页。各范围的进度和最新图片按账号、会话、范围分别保存，回看历史不会改动日常增量进度。读取的是微信已同步到本机、项目可读的记录，不会强制触发手机或服务器同步。无需建立 `index.db` 或手动点「刷新微信」。
3. 每个会话单独总结和出图，默认上限 200 条有效文本，可调整为 1–5000 条。超出的消息按顺序留到下次；长对话按字数分批请求模型并按顺序拼接，任一批失败整次作废、不推进进度。小报按对话顺序分轮：每轮写具体主题、简要背景，以及「微信昵称：这人具体说了什么／怎么回应」；隔了别的话题再聊回来会另起一轮，不生成待办。昵称由程序按模型引用的原消息行号回填（群聊用本人昵称而非你的备注，自己用本人昵称），查不到名字时不猜。无新增不请求模型；刷新中断不回退旧索引，单会话失败可重试。可翻页查看和另存 PNG。关闭窗口后本次连接结束。

**离线入口**：执行 `.venv/bin/python -m wechatcli digest --offline`（或激活虚拟环境后 `nsh run desktop`）。这里可用虚构数据生成示例图，也可点「读取本机」或「添加索引」读取已有的 `index.db`（支持 `WECHATCLI_INDEX_PATH`）。此模式不刷新微信；旧索引缺少账号信息时按文件路径隔离，请勿将不同账号的数据轮流覆盖到同一文件。离线索引和实时账号不共用进度。

**独立打包与上游 API**：`nsh package desktop --target macos --out dist --sign -` 可生成可单独分发的 `dist/对话小报.app`（约 30 MB，无需项目源码目录即可打开）。桌面端通过 `desktop/upstream.ts` 访问上游：

- 默认（未配置 `WECHATCLI_DIGEST_API`）：启动 `wechatcli-digest`，用 stdin/stdout 交换一条 JSON 请求/应答；安装包内需保证它在 PATH 中。从 Finder 直接双击打包 App 时没有终端环境变量，可先用终端 `open -n dist/对话小报.app --env PATH="$PWD/.venv/bin:/usr/bin:/bin:/usr/sbin:/sbin" --env WECHATCLI_DIGEST_LIVE=1` 启动，或改用下面的 HTTP 上游。
- HTTP 上游：设置 `WECHATCLI_DIGEST_API=http://127.0.0.1:8756`（仅允许本机回环地址），请求为 `POST /` 的 JSON（与 stdin 协议相同），应答为 `{ok: true, ...}`。项目自带参考实现：`.venv/bin/python -m wechatcli digest-serve --port 8756`；实时读取加 `WECHATCLI_DIGEST_LIVE=1`，也可用 `.venv/bin/python -m wechatcli digest --api http://127.0.0.1:8756` 直接打开窗口。
- 后续新增自己的 API：实现同一 JSON 应答约定并通过 `WECHATCLI_DIGEST_API` 指向它；界面只依赖 `desktop/upstream.ts` 与 `client.ts` 的请求封装。

**进度与隐私**：确认后向所选服务发送本批消息的微信昵称、文字和时间（`wxid_*`、`@chatroom` 这类内部 ID 会被隐藏），正文可能含隐私；长对话可能分批、多次计费。API 密钥保存在本机应用数据中；如果电脑由他人共用，请在使用后于设置里清空密钥。只有 PNG 校验成功后，才按账号和会话保存最新一张图及消息游标。小报进度库为应用数据目录下的 `wechatcli/digest/reports.db`，独立于 ChatLab，可用 `WECHATCLI_DIGEST_DIR` 覆盖进度目录。图片含摘要，请妥善保管。

## 首次使用：提取数据库密钥

微信 4.x 的每个库用独立 AES-256 密钥加密（由账号主口令 + 库文件 salt 经 PBKDF2-SHA512 256000 轮派生）。

- **Windows**：保持微信已登录（无需退出），`WeChatDB` 会从 `Weixin.exe` 进程内存只读扫描 `com.Tencent.WCDB.Config.Cipher` 提取各库密钥；密钥缓存用当前用户 DPAPI 加密，保存到 `%LOCALAPPDATA%\wechatcli_keys\<account>.json`。跨版本或进程异常时运行：

```powershell
.\.venv\Scripts\python.exe -m wechatcli doctor
```

- **macOS**：官方微信带 Hardened Runtime，普通进程读不到内存，因此用「临时副本 + LLDB」提取：

```bash
# 1. 正常退出微信（Cmd+Q）
# 2. 提取密钥（原版 /Applications/WeChat.app 不会被修改）
.venv/bin/python -m wechatcli.macos_keys
# 3. 自检
.venv/bin/python -m wechatcli doctor
```

`macos_keys` 会：

1. 把 `WeChat.app` 复制到私有临时目录；
2. 保留原 entitlements 并追加 `get-task-allow` 后重签副本；
3. 用 LLDB 启动副本，在 `CCKeyDerivationPBKDF` 下断点，自动进入登录确认页；
4. 用每个库的页 1 HMAC-SHA512 校验捕获的密钥；
5. 写入 `~/Library/Application Support/wechatcli_keys/<account>.json`（`0600`）；
6. 删除临时副本并重新打开原版微信。

已在微信 Mac 4.2.1（arm64）实测：23/23 个库通过校验。

也可以显式提供密钥：`WeChatDB(keys_file="/path/keys.json")`、`WeChatDB(master_key="<64位hex>")` 或环境变量 `WECHATCLI_KEYS_FILE=/path/keys.json`（格式：`{"<db相对路径>": "<64位hex>"}`）。

## CLI 用法

所有命令都在项目根目录执行。会话参数 `chat` 支持会话显示名、联系人备注/昵称、`wxid_*` 或 `xxx@chatroom` 群号。

```text
python -m wechatcli [-h] [--version] 子命令 ...
```

### doctor — 体检

```bash
.venv/bin/python -m wechatcli doctor
```

显示账号、数据库密钥可解密数量、图片密钥状态。

### sessions — 列出会话

```bash
.venv/bin/python -m wechatcli sessions [--limit 20] [--json]
```

### messages — 查看某个会话最近的消息

```bash
.venv/bin/python -m wechatcli messages <chat> [--limit 20] [--offset 0] [--type TYPE] [--json]
```

`--type` 支持 `text/image/voice/video/file/link/system` 或对应中文名。

### export — 导出会话为文本

```bash
.venv/bin/python -m wechatcli export <chat> [--limit 500] [--type TYPE] [--out FILE]
```

不传 `--out` 时默认写入 `<会话名>_<日期>.txt`（UTF-8）。

### send — 发送文本

```bash
.venv/bin/python -m wechatcli send <chat> <text> [--dry-run] [--json]
```

- `--dry-run`：只校验目标、输入与附件，不发送。
- **macOS**：需要辅助功能权限；默认后台定向操作微信，不移动鼠标、不切换当前桌面/前台应用；发送成功后尝试切回原会话。目标会话在左侧当前可见会话列表时直接点开；不在可见范围时会后台滚动会话列表查找。后台无法定位且微信不在前台时会报错，不会自动切换桌面。
- **Windows**：会激活可见的微信主窗口并使用键鼠/剪贴板完成 UI 自动化；未打开微信主窗口会报错。`send-file` / `send-image` 通过剪贴板粘贴路线，目标会话输入框不能有草稿。

### send-file — 发送本地附件

```bash
.venv/bin/python -m wechatcli send-file <chat> <path> [--dry-run] [--json]
```

通过微信「发送文件」选择框发送任意本地文件；要求目标会话输入框为空，且微信没有未关闭的文件选择框。文件选择框在后台通过列视图选择文件，不移动鼠标、不切换桌面。

### send-image — 发送图片

```bash
.venv/bin/python -m wechatcli send-image <chat> <path> [--dry-run] [--json]
```

校验常见图片扩展名（jpg/jpeg/png/gif/webp/bmp/heic/heif/tif/tiff），通过微信文件选择框发送，微信会作为图片消息接收。

### send-voice — 发送语音 / 语音条

```bash
# 麦克风现场录制 3 秒后发送
.venv/bin/python -m wechatcli send-voice <chat> [--duration 3] [--dry-run] [--json]

# 把本地 1–60 秒音频文件切成语音条发送
.venv/bin/python -m wechatcli send-voice <chat> <path> [--dry-run] [--no-fallback] [--json]
```

- 省略 `path`：点击微信「发语音」按钮，用当前麦克风录制 `--duration`（1–60 秒，默认 3）后点击「发送语音」。
- 提供 `path`：解码音频（wav/mp3/m4a/aiff 等 ffmpeg 支持的格式；`.silk` 需设置 `WECHATCLI_SILKDEC` 或 PATH 中有 `silkdec`），校验 1–60 秒，经临时回环虚拟声卡（BlackHole 等）录成微信语音条。发送期间系统默认输入会短暂切换并恢复。
- 找不到回环声卡/ffmpeg 时默认回退为普通文件附件，结果标记 `fallback="attachment"`；`--no-fallback` 强制报错并给出安装提示。
- 指定其它回环声卡：
  ```bash
  WECHATCLI_VOICE_DEVICE="Soundflower (2ch)" \
    .venv/bin/python -m wechatcli send-voice 文件传输助手 /tmp/voice.wav
  ```
- 安装 BlackHole 2ch 参考：`brew install --cask blackhole-2ch`，之后重启 CoreAudio（`sudo killall coreaudiod`）或重新登录。

### post-moment — 发表朋友圈

```bash
# 纯文字
.venv/bin/python -m wechatcli post-moment "今天天气不错"

# 文字 + 图片（--image 可重复，最多 9 张）
.venv/bin/python -m wechatcli post-moment "图文测试" --image /tmp/a.png --image /tmp/b.jpg

# 只发图片
.venv/bin/python -m wechatcli post-moment --image /tmp/a.png

# 只校验参数/发表入口，不打开编辑窗口
.venv/bin/python -m wechatcli post-moment "dry run" --image /tmp/a.png --dry-run --json
```

- 通过微信「发现 → 朋友圈」的发表入口操作：纯文字使用右键「发表文字」；带图走文件选择框并可用「添加图片」继续添加。
- 正文最多 8192 个 UTF-16 字符，图片最多 9 张，至少提供文字或一张图片。
- 发布后用本地 `sns.db` 确认出现新朋友圈，返回 `moment_id` / `create_time`；如果原本不在朋友圈页，结束后切回会话页。
- 微信已有朋友圈草稿/发表窗口或未关闭的选择框时会拒绝，不覆盖已有内容。

### images — 下载会话的本机图片

```bash
.venv/bin/python -m wechatcli images <chat> [--limit 50] [--out DIR] [--tier {original,full,best,mid,thumb}]
```

只解密本机已缓存的图片，不驱动微信界面；默认保存到 `~/Documents/wechatcli_media`（Windows 为 `%USERPROFILE%\Documents\wechatcli_media`）。

### listen — 监听新消息

```bash
.venv/bin/python -m wechatcli listen <chat> [--interval 1.0]
.venv/bin/python -m wechatcli listen --all [--interval 1.0]
```

持续打印新消息，`Ctrl+C` 退出。

### moments — 查看朋友圈缓存

```bash
.venv/bin/python -m wechatcli moments [--limit 10] [--me] [--json]
```

只读取本机已有的朋友圈缓存；`--me` 只看自己发布的。

### chatlab — 同步到 ChatLab

```bash
# 首次全量 + 之后增量（默认 action=sync）
.venv/bin/python -m wechatcli chatlab sync [--account ACCOUNT] [--chat CHAT] [--full] [--state FILE] [--batch-size 5000] [--no-ensure] [--config FILE] [--json] [--verbose]

# 查看 ChatLab API / 游标状态
.venv/bin/python -m wechatcli chatlab status

# 安装 / 卸载每日定时同步（仅 macOS LaunchAgent）
.venv/bin/python -m wechatcli chatlab schedule --install [--time 05:00] [--python PYTHON]
.venv/bin/python -m wechatcli chatlab schedule --uninstall
```

- `--account` 指定微信账号目录名（默认最近活跃账号）。
- `--chat` 只同步某一会话；`--full` 忽略已有游标重新全量推送（ChatLab 按 `platformMessageId` 去重）。
- 日常增量按 `sort_seq` 游标同步，中断可续跑；状态文件默认在 `~/Library/Application Support/wechatcli/chatlab_sync.json`（Windows 为 `%LOCALAPPDATA%\wechatcli\chatlab_sync.json`）；Windows 可手动运行 `chatlab sync`。
- 多账号按账号目录隔离密钥与状态键；支持 `merge.senders` / `merge.account_names` 合并会话映射。
- 日志：`~/Library/Logs/wechatcli-chatlab-sync.log`；LaunchAgent：`~/Library/LaunchAgents/com.wechatcli.chatlab-sync.plist`。
- ChatLab API 默认 `127.0.0.1:3110`，Token 从 `~/.chatlab/settings/api-server.json` 或 `CHATLAB_API_TOKEN` 读取；API 未启动时会尝试 `open -a ChatLab`。

### serve — JSON-RPC 2.0 stdio sidecar

```bash
printf '{"jsonrpc":"2.0","id":1,"method":"app.status"}\n' | \
  .venv/bin/python -m wechatcli serve [--account ACCOUNT] [--workers 4] [--python PYTHON]
```

stdout 只输出一行一个 JSON，日志走 stderr。支持 `ping`、`app.status`、`accounts.list`、`keys.status/keys.extract`、`chats.list`、`messages.page`、`contacts.search`、`groups.*`、`labels.list`、`media.status/media.fetch`、`moments.page` / `moments.interactions` / `moments.post`、`search.*`、`export.run`、`listener.start/stop`、`settings.get/set`，以及发送方法：

- `message.send`：文本
- `message.send_file`：附件（`chat`、`path`）
- `message.send_image`：图片（`chat`、`path`）
- `message.send_voice`：语音（`chat` + `duration` 或 `path`；带 `path` 时支持 `fallback` 布尔值）
- `moments.post`：发表朋友圈（`text` 可选、`images` 图片路径数组最多 9 张、`dry_run`）
- 所有发送方法支持 `dry_run=true`

`messages.page` 支持 `cursor=[sort_seq, shard, local_id]` 游标翻页，每条消息带 `sender_name`。

### 别名与交互菜单

中文/短别名：`体检`/`诊断`、`会话`/`列表`/`ls`、`消息`/`看消息`/`msg`/`读`、`导出`/`存`、`图片`/`下载图片`/`图`/`dl`、`听`/`监听`、`朋友圈`、`发送`/`发`、`发送文件`/`发文件`、`发送图片`/`发图片`、`发送语音`/`发语音`、`发朋友圈`/`发表朋友圈`/`朋友圈发送`。

不带子命令运行 `.venv/bin/python -m wechatcli` 会进入交互菜单。

## Python API

```python
from wechatcli import WeChatDB, MomentDB, MediaDownloader, WeChatSender

db = WeChatDB()                       # 自动定位账号并加载密钥

sessions = db.get_sessions(limit=20)
hits = db.search_contact("妈妈")       # 按昵称/备注/微信号搜索
username = hits[0]["username"]
msgs = db.get_messages(username, limit=20)   # 注意：传 username，不是显示名

moments = MomentDB(db).get_moments(limit=20)

media = MediaDownloader(db)
media.download_image(username, local_id=123, save_dir="/tmp/out")
media.download_media(username, local_id=123, save_dir="/tmp/out")

# 可选：通过微信界面发送（默认后台定向操作，不移动鼠标，需要辅助功能权限）
WeChatSender(db).send_text("filehelper", "hello", dry_run=True)
WeChatSender(db).send_text("filehelper", "hello")
WeChatSender(db).send_file("filehelper", "/tmp/report.pdf")
WeChatSender(db).send_image("filehelper", "/tmp/photo.png")
WeChatSender(db).send_voice("filehelper", duration=3.0)          # 麦克风现场录制
WeChatSender(db).send_voice_file("filehelper", "/tmp/voice.wav") # 1–60 秒音频→语音条
WeChatSender(db).post_moment("今天天气不错")                       # 纯文字朋友圈
WeChatSender(db).post_moment("图文", images=["/tmp/a.png"])        # 朋友圈图片最多 9 张
```

其他只读接口：

- `WeChatDB.export_history(...)`、`list_message_chats()`、`get_groups()`、`get_group_members()`、`get_group_member_watcher()`、`list_labels()`
- `Listener`（`from wechatcli import Listener`）：按 `sort_seq` 水位增量轮询
- `AutoFileDownloader`：监听新消息并自动复制落盘文件
- `RecallGuard`：增量镜像库，检测撤回并保留原文
- `MomentObserver`：朋友圈缓存快照/持久化导出
- `MediaDownloader`：图片（v1/v2/wxgf）、语音（SILK）、视频、文件、转发文件本地解密

## 性能相关实现

- 消息分页：`WeChatDB.get_messages_before()` 游标分页，每个分片始终 `LIMIT limit`，深翻历史不随 offset 线性变慢；`messages.page` 返回 `next_cursor`。
- 会话枚举：`list_message_chats(include_count=False)` 跳过逐表 `count(*)`，实测 369 个会话从 3.07s 降到 0.038s。
- 搜索索引：只索引清洗后的可搜索文本（跳过图片/语音/视频/表情 XML），默认每会话最近 1000 条；SQLite WAL + 1000 行批量事务；FTS5 trigram 查询 10 条实测 2–7ms。长期未变化会话增量更新直接跳过。
- DB 缓存：同一 sidecar 复用 `WeChatDB`，解密结果/图片密钥缓存复用；快请求与慢请求分线程池。

## 数据与缓存位置

- 微信数据：
  - macOS：`~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/<account>/db_storage`
  - Windows：`%USERPROFILE%\xwechat_files\<account>\db_storage`（也可由微信配置/注册表指向）
- 稳定密钥：
  - macOS：`~/Library/Application Support/wechatcli_keys/<account>.json`（`0600`，明文 JSON，请勿提交或外传）
  - Windows：`%LOCALAPPDATA%\wechatcli_keys\<account>.json`（DPAPI 当前用户加密）
- 解密工作缓存：`$TMPDIR/wechatcli_db/<account>/`（Windows 为 `%TEMP%\wechatcli_db\<account>\`，自动重建）
- 图片密钥缓存：`$TMPDIR/wechatcli_db/<account>/image_keys.json`
- 运行日志：`wechatcli_logs/`（已加入 `.gitignore`）

## 限制

- **macOS**：`macos_keys` 仅支持 Apple Silicon（arm64）原生运行。
- **Windows**：读取路径依赖与微信同用户会话的只读进程内存扫描；界面发送为旧版坐标/OCR/UIA 驱动，会抢占焦点/使用键鼠和剪贴板。`send-voice` 音频文件目前回退为文件附件，`post-moment` 暂不支持，ChatLab 定时任务仅 macOS 支持。
- 读取路径只读：不改备注、不操作朋友圈点赞/评论、不下载原图。
- macOS 发送需要「辅助功能」权限；默认通过 SkyLight 进程定向事件操作，鼠标光标不会移动，也不会主动切换桌面或抢占前台应用。其他桌面的微信窗口通过 AX 远程 token 读取；后台滚动会话列表仍找不到目标且微信不在前台时会直接报错，避免切走用户桌面。
- 按显示名定位会话且要求结果唯一，重名会话需先改备注/昵称；目标会话输入框必须为空。
- macOS 支持发送文本、本地附件、图片、麦克风录制语音（1–60 秒）和本地音频文件语音条（1–60 秒，ffmpeg 可解码格式）。音频文件语音条依赖回环虚拟声卡（BlackHole/Soundflower/Loopback/VB-Cable 或 `WECHATCLI_VOICE_DEVICE`）；没有可用声卡/ffmpeg 时默认回退为普通文件附件（不是语音条），可用 `--no-fallback` / `fallback=false` 禁止回退。`.silk` 需自备 `silkdec`；Windows 包内自带 `wechatcli/bin/silkdec.exe`，不支持超过 60 秒。
- 朋友圈发表支持纯文字或文字 + 1–9 张图片（jpg/jpeg/png/gif/webp/bmp/heic/heif/tif/tiff），正文最多 8192 个 UTF-16 字符；通过「发现 → 朋友圈」界面发表，并读取本地 `sns.db` 确认新动态。已有朋友圈草稿或未关闭的选择框时会拒绝操作。
- 语音转 WAV 需要 `silkdec`（Windows 包内已附带）：设置 `WECHATCLI_SILKDEC=/path/to/silkdec` 或放到 `PATH`；找不到时保留 `.silk` 原文件。
- 微信大版本更新可能改变数据库/界面结构；macOS 密钥提取依赖 `CCKeyDerivationPBKDF`，Windows 内存扫描锚点也可能随版本变化；若失败请先运行 `doctor` 查看状态。

## 测试

```bash
# Python：115 个离线测试
.venv/bin/python -m unittest discover -s tests -v
```

离线测试覆盖：SQLCipher 页 1 HMAC 校验、密钥缓存封装、消息内容格式化、媒体文件类型/身份、图片密钥探针、RPC 协议、FTS5 搜索索引、ChatLab 转换/同步、发送目标解析/虚拟声卡路由与兜底逻辑、朋友圈参数校验等。

## 致谢与许可

本项目为 macOS / Windows 本地整理版；数据库解密、Windows GUI 驱动与媒体格式研究来自上游开源项目（Apache-2.0）。许可证：Apache-2.0（见 `LICENSE`）。
