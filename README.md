# wechatauto-replica（macOS）

macOS 微信 4.x 本地数据读取库：SQLCipher 数据库解密、会话/消息/联系人/群成员读取、导出、本地图片/语音/文件解密、朋友圈读取、新消息监听，以及 macOS 专用的数据库密钥提取工具。

> 仅支持 **macOS**（密钥提取工具要求 Apple Silicon arm64）。读取路径只读，不修改微信数据；可选的 `send*` 命令/`WeChatSender` 通过 macOS Accessibility 接口操作已登录微信窗口发送文本、附件/图片；语音支持麦克风录制或把 1–60 秒本地音频经临时回环虚拟声卡（BlackHole 等）录成语音条，找不到虚拟声卡时默认回退为文件附件（默认不会触发）。

## 环境要求

- macOS，微信 4.x 已登录（读取时建议保持微信运行）
- Python 3.9+
- 给运行 Python 的终端/应用授予 **完全磁盘访问权限**（系统设置 → 隐私与安全性 → 完全磁盘访问权限）
- 使用 `send` / `WeChatSender` 时，还需给终端授予 **辅助功能权限**（系统设置 → 隐私与安全性 → 辅助功能）
- 发送本地音频文件为语音条（`send-voice <会话> <音频文件>` 或 `WeChatSender.send_voice_file`）优先自动识别 **BlackHole 2ch**（也支持 BlackHole/Soundflower/Loopback Audio/VB-Cable 等回环声卡，或 `WECHATAUTO_VOICE_DEVICE=<声卡名>` 指定）；发送期间临时切换系统默认输入并在结束后恢复，不需要 root。**未安装任何回环声卡时默认回退为普通文件附件**（结果带 `fallback="attachment"`；`--no-fallback` / RPC `fallback=false` 可强制报错）
- 密钥提取需要 Xcode Command Line Tools（`/usr/bin/lldb` 与 `/usr/bin/python3`）
- 桌面 UI（可选）：Go 1.26+（自动拉取 `github.com/vivaui/viva v0.6.12`）

## 安装

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

## 首次使用：提取数据库密钥

微信 4.x 的每个库用独立 AES-256 密钥加密（由账号主口令 + 库文件 salt 经 PBKDF2-SHA512 256000 轮派生）。macOS 官方微信带 Hardened Runtime，普通进程读不到内存，因此用「临时副本 + LLDB」提取：

```bash
# 1. 正常退出微信（Cmd+Q）
# 2. 提取密钥（原版 /Applications/WeChat.app 不会被修改）
.venv/bin/python -m wechatauto.macos_keys
# 3. 自检
.venv/bin/python -m wechatauto doctor
```

`macos_keys` 会：

1. 把 `WeChat.app` 复制到私有临时目录；
2. 保留原 entitlements 并追加 `get-task-allow` 后重签副本；
3. 用 LLDB 启动副本，在 `CCKeyDerivationPBKDF` 下断点，自动进入登录确认页；
4. 用每个库的页 1 HMAC-SHA512 校验捕获的密钥；
5. 写入 `~/Library/Application Support/wechatauto_keys/<account>.json`（`0600`）；
6. 删除临时副本并重新打开原版微信。

已在微信 Mac 4.2.1（arm64）实测：23/23 个库通过校验。

也可以显式提供密钥：`WeChatDB(keys_file="/path/keys.json")`、`WeChatDB(master_key="<64位hex>")` 或环境变量 `WECHATAUTO_KEYS_FILE=/path/keys.json`（格式：`{"<db相对路径>": "<64位hex>"}`）。

## 桌面 UI（Viva）

仓库内 `ui/` 是基于 [Viva](https://github.com/vivaui/viva) 的原生 macOS 只读桌面端：

```bash
cd ui
go run .
# 或 go build -o /tmp/wechatauto-ui . && /tmp/wechatauto-ui
```

- 启动时自动拉起 Python sidecar：`<repo>/.venv/bin/python -m wechatauto serve`（可用 `WECHATAUTO_PYTHON` 覆盖，`WECHATAUTO_SERVE_ARGS` 传额外参数如 `--account wxid_... --workers 4`）。
- 三栏布局：左侧导航（会话 / 朋友圈 / 设置）、会话列表、消息时间线、右侧会话详情与导出。
- 性能设计：`ui.List` 虚拟列表；消息首屏只加载 50 条，按需“加载更早”；每会话缓存上限 2000 条、最多缓存 8 个会话（LRU）；搜索 250ms 防抖；切换会话用 generation 丢弃过期响应；长文本/XML 在 UI 层清洗成可读摘要。
- ChatLab 同步：`wechatauto/chatlab.py` 直接流式读取解密消息分片，按时间顺序批量推送 ChatLab（不落地全量导出文件）；`wechatauto chatlab sync/status/schedule` 分别负责同步、查看状态和安装每日 LaunchAgent。
- 可选发送：`wechatauto/sender.py` 使用系统 Accessibility API 在微信搜索框按唯一显示名打开会话、写入文本框/文件选择框/语音按钮并发送，不注入微信进程、不修改安装目录；CLI 为 `send`、`send-file`、`send-image`、`send-voice`，RPC 为 `message.send`、`message.send_file`、`message.send_image`、`message.send_voice`（带 `path` 时走音频文件→语音条）。`wechatauto/voice_route.py` 负责 ffmpeg 解码、回环声卡自动识别（BlackHole/Soundflower/Loopback/VB-Cable，支持 `WECHATAUTO_VOICE_DEVICE` 覆盖）与临时切换默认输入；缺设备/ffmpeg 时上层可回退为附件。
- 搜索：首次启动后台建立本地 FTS5 trigram 索引（默认每会话最近 1000 条，约 22s / 8.5 万条；索引位于 `~/Library/Application Support/wechatauto-macos/index.db`），也可在“设置”或搜索结果页手动重建。
- 媒体：图片/语音/视频/文件只从本机缓存解密，不驱动微信界面；可保存并“打开”。原图/朋友圈互动仍不在 macOS 版范围。

### JSON-RPC sidecar 协议

UI 与 Python 之间使用 stdio 上的按行 JSON-RPC 2.0（stdout 只有 JSON，日志走 stderr）：

```bash
printf '{"jsonrpc":"2.0","id":1,"method":"app.status"}\n' | .venv/bin/python -m wechatauto serve
```

支持 `ping`、`app.status`、`accounts.list`、`keys.status/keys.extract`、`chats.list`、`messages.page`（支持 `cursor=[sort_seq, shard, local_id]` 深翻不退化；每条消息带 `sender_name`，为通讯录备注/昵称，找不到回退 wxid）、`message.send`（通过微信界面发送文本）、`message.send_file` / `message.send_image`（附件/图片）、`message.send_voice`（无 `path` 时录制麦克风 `duration` 1–60 秒；带 `path` 时把本地 1–60 秒音频经回环虚拟声卡切成语音条，`fallback=false` 可禁用无设备时的附件回退），均支持 `dry_run=true`；`contacts.search`、`groups.*`、`labels.list`、`media.status/media.fetch`、`moments.*`、`search.*`、`export.run`、`listener.start/stop`、`settings.get/set`；事件通知包括 `message.new`、`keys.progress`、`export.progress`、`listener.status`。

### 性能相关实现

- 消息分页：新增 `WeChatDB.get_messages_before()` 游标分页，每个分片始终 `LIMIT limit`，深翻历史不随 offset 线性变慢；`messages.page` 返回 `next_cursor`，UI 优先用游标。
- 会话枚举：`list_message_chats(include_count=False)` 跳过逐表 `count(*)`，实测 369 个会话从 3.07s 降到 0.038s。
- 搜索索引：只索引清洗后的可搜索文本（跳过图片/语音/视频/表情 XML），默认每会话最近 1000 条；SQLite WAL + 1000 行批量事务；FTS5 trigram 查询 10 条实测 2–7ms。长期未变化会话增量更新直接跳过。
- DB 缓存：同一 sidecar 复用 `WeChatDB`，解密结果/图片密钥缓存复用；快请求与慢请求分线程池，慢操作不堵会话列表/消息翻页。

## 命令行

以下命令均在项目根目录执行（也可以用已安装的 `.venv/bin/wechatauto`）：

```bash
# 体检：账号 / 数据库密钥 / 图片密钥
.venv/bin/python -m wechatauto doctor

# 列出会话
.venv/bin/python -m wechatauto sessions --limit 20

# 看某个会话最近消息（会话名 / 备注 / wxid / 群号都行）
.venv/bin/python -m wechatauto messages 妈妈 --limit 20
.venv/bin/python -m wechatauto messages 妈妈 --limit 20 --json

# 导出会话为文本
.venv/bin/python -m wechatauto export 妈妈 --limit 500 --out /tmp/妈妈.txt

# 通过微信界面发送文本/附件/图片/语音（需要辅助功能权限；先 dry-run 校验）
.venv/bin/python -m wechatauto send 文件传输助手 "hello" --dry-run
.venv/bin/python -m wechatauto send 文件传输助手 "hello"
.venv/bin/python -m wechatauto send-file 文件传输助手 /tmp/report.pdf
.venv/bin/python -m wechatauto send-image 文件传输助手 /tmp/photo.png
.venv/bin/python -m wechatauto send-voice 文件传输助手 --duration 3
.venv/bin/python -m wechatauto send-voice 文件传输助手 /tmp/voice.wav
.venv/bin/python -m wechatauto send-voice 文件传输助手 /tmp/voice.m4a --dry-run
.venv/bin/python -m wechatauto send-voice 文件传输助手 /tmp/voice.wav --no-fallback
# 指定其它已安装的回环声卡（如 Soundflower/自定义虚拟声卡）
WECHATAUTO_VOICE_DEVICE="Soundflower (2ch)" .venv/bin/python -m wechatauto send-voice 文件传输助手 /tmp/voice.wav

# 下载某个会话的本机图片（解密本地缓存，不驱动界面）
.venv/bin/python -m wechatauto images 妈妈 --out /tmp/wechat_images

# 看朋友圈（本机缓存）
.venv/bin/python -m wechatauto moments --limit 20
.venv/bin/python -m wechatauto moments --limit 20 --json

# 监听新消息
.venv/bin/python -m wechatauto listen 妈妈
.venv/bin/python -m wechatauto listen --all

# ChatLab：首次全量导入 + 之后只同步新消息
.venv/bin/python -m wechatauto chatlab sync

# 看 ChatLab API / 游标状态
.venv/bin/python -m wechatauto chatlab status

# 安装每天 05:00 自动增量同步（macOS LaunchAgent）
.venv/bin/python -m wechatauto chatlab schedule --install --time 05:00
```

### ChatLab 同步运行说明

1. **开启 ChatLab API**：ChatLab 桌面端打开「设置 → ChatLab API」，开启本地服务（默认 `127.0.0.1:3110`）。CLI 会自动读取 `~/.chatlab/settings/api-server.json` 里的端口和 Token，不把 Token 写进游标文件。
2. **首次全量 + 手动增量**：在项目根目录运行 `.venv/bin/python -m wechatauto chatlab sync`。首次会导入全部会话；之后每次只推送新消息。多账号用 `--account <账号目录名>` 指定，单会话同步用 `--chat <会话名/wxid/群号>`，需要忽略游标重推全量用 `--full`（由 ChatLab 按 `platformMessageId` 去重）。
3. **查看状态**：`.venv/bin/python -m wechatauto chatlab status` 查看 API 版本、ChatLab 会话数、已记录游标数。
4. **每日定时同步**：已安装 LaunchAgent `com.wechatauto.chatlab-sync`，每天 `05:00` 执行 `chatlab sync`。改时间用 `.venv/bin/python -m wechatauto chatlab schedule --install --time 06:30`，卸载用 `... chatlab schedule --uninstall`。
5. **查看日志 / 排查**：日志在 `~/Library/Logs/wechatauto-chatlab-sync.log`；任务配置在 `~/Library/LaunchAgents/com.wechatauto.chatlab-sync.plist`，可用 `launchctl print gui/$(id -u)/com.wechatauto.chatlab-sync` 查看状态。API 未启动时同步会尝试 `open -a ChatLab` 并等待服务就绪。

同步实现细节：

- `chatlab sync` 通过 ChatLab Push 导入协议 `/api/v1/imports/:sessionId` 分批推送，每批 5000 条；`platformMessageId` 由微信 `server_id`（缺失时用 `local:<timestamp>:<local_id>`）生成，重跑由 ChatLab 去重。游标保存在 `~/Library/Application Support/wechatauto-macos/chatlab_sync.json`。
- 已由文件导入且同名同类型的微信会话会被沿用（消息数一致时直接从当前最大 `sort_seq` 续跑），不会产生重复会话；孤儿 `Msg_<md5>` 群聊表会从消息内容反推 `@chatroom` 后正常导入。
- 日常增量按 `sort_seq` 游标只取新消息；同一秒的多条消息不会被批次拆开，提交一批才推进游标，中断后可安全续跑。
- 多账号隔离：微信账号密钥按目录分别保存在 `~/Library/Application Support/wechatauto_keys/<账号目录>.json`，每个账号首次登录提取一次；状态文件会记录 `legacy_account`，历史首账号沿用 `wechat_<username>` 会话 ID 与裸键，其他账号使用 `wechat_<账号目录>_<username>` 和 `<账号目录>::<username>` 状态键，避免共同好友/群聊跨账号串会话。日常定时任务同步当前最近活跃账号；也可手动 `chatlab sync --account <账号目录>`。
- 合并会话：状态项可用 `merge.senders` / `merge.account_names` 把不同微信号的自身映射到同一 owner、统一联系人账号名；后续增量同步沿用映射并跳过 `meta/members` 覆盖，避免拆回多个会话。
- macOS TCC 不允许 LaunchAgent 直接运行 Python 读取微信容器；安装定时任务时会生成一次性 runner（`~/.local/bin/wechatauto-chatlab-sync`），由已获完全磁盘访问权限的 Ghostty 以 1×1 透明窗口执行后自动关闭。没有 Ghostty 时回退为直接运行 Python，届时需把 `.venv/bin/python` 加入「完全磁盘访问权限」。

不带子命令时进入交互菜单（中文别名也支持：`体检` / `会话` / `消息` / `导出` / `图片` / `朋友圈` / `监听`）。

## Python API

```python
from wechatauto import WeChatDB, MomentDB, MediaDownloader, WeChatSender

db = WeChatDB()                       # 自动定位账号并加载密钥

sessions = db.get_sessions(limit=20)
hits = db.search_contact("妈妈")       # 按昵称/备注/微信号搜索
username = hits[0]["username"]
msgs = db.get_messages(username, limit=20)   # 注意：传 username，不是显示名

moments = MomentDB(db).get_moments(limit=20)

media = MediaDownloader(db)
media.download_image(username, local_id=123, save_dir="/tmp/out")
media.download_media(username, local_id=123, save_dir="/tmp/out")

# 可选：通过微信界面发送文本/附件/图片/语音（会激活微信窗口，需要辅助功能权限）
WeChatSender(db).send_text("filehelper", "hello", dry_run=True)
WeChatSender(db).send_text("filehelper", "hello")
WeChatSender(db).send_file("filehelper", "/tmp/report.pdf")
WeChatSender(db).send_image("filehelper", "/tmp/photo.png")
WeChatSender(db).send_voice("filehelper", duration=3.0)          # 麦克风现场录制
WeChatSender(db).send_voice_file("filehelper", "/tmp/voice.wav") # 1–60 秒音频→语音条
```

其他只读接口：

- `WeChatDB.export_history(...)`、`list_message_chats()`、`get_groups()`、`get_group_members()`、`get_group_member_watcher()`、`list_labels()`
- `Listener`（`from wechatauto import Listener`）：按 `sort_seq` 水位增量轮询
- `AutoFileDownloader`：监听新消息并自动复制落盘文件
- `RecallGuard`：增量镜像库，检测撤回并保留原文
- `MomentObserver`：朋友圈缓存快照/持久化导出
- `MediaDownloader`：图片（v1/v2/wxgf）、语音（SILK）、视频、文件、转发文件本地解密

## 数据与缓存位置

- 微信数据：`~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/<account>/db_storage`
- 稳定密钥：`~/Library/Application Support/wechatauto_keys/<account>.json`（`0600`，明文 JSON，请勿提交或外传）
- 解密工作缓存：`$TMPDIR/wechatauto_db/<account>/`（自动重建）
- 图片密钥缓存：`$TMPDIR/wechatauto_db/<account>/image_keys.json`（由 kvcomm 文件名离线派生，不需要微信进程内存）
- 运行日志：`wechatauto_logs/`（已加入 `.gitignore`）

## 限制

- 仅支持 macOS；`macos_keys` 仅支持 Apple Silicon（arm64）原生运行。
- 读取路径只读：不改备注、不操作朋友圈点赞/评论、不下载原图。
- 发送会驱动本机微信界面，需要授予终端「辅助功能」权限；按显示名搜索且要求唯一，重名会话需先改备注/昵称；支持文本、本地附件、图片（jpg/png/gif 等）、麦克风录制语音（1–60 秒）以及本地音频文件语音条（1–60 秒，ffmpeg 可解码的 wav/mp3/m4a/aiff 等）。音频文件语音条通过临时回环虚拟声卡（BlackHole/Soundflower/Loopback/VB-Cable 或 `WECHATAUTO_VOICE_DEVICE` 指定）实现，发送期间会短暂切换系统默认输入设备并恢复；`.silk` 需自备 `silkdec`；不支持超过 60 秒或朋友圈发布。**没有可用虚拟声卡/ffmpeg 时默认回退为普通文件附件（不是语音条），可提前用 `--dry-run` 或 `fallback=false`/`--no-fallback` 检查与禁止回退。** 附件/图片发送要求微信没有未关闭的文件选择框，目标会话输入框为空。
- 语音转 WAV 需要自备 `silkdec`：设置 `WECHATAUTO_SILKDEC=/path/to/silkdec` 或放到 `PATH`；找不到时保留 `.silk` 原文件。
- 微信大版本更新可能改变数据库/界面结构；密钥提取依赖 `CCKeyDerivationPBKDF` 与当前登录流程，若失败请先运行 `doctor` 查看状态。

## 测试

```bash
# Python：113 个离线测试
.venv/bin/python -m unittest discover -s tests -v

# Go/Viva UI：RPC 客户端、分页缓存、无头渲染测试
cd ui && go test ./... && go vet ./... && go build ./...
```

离线测试覆盖：SQLCipher 页 1 HMAC 校验、密钥缓存封装、消息内容格式化、媒体文件类型/身份、图片密钥探针、RPC 协议、FTS5 搜索索引等。

## 致谢与许可

本项目为 macOS 本地整理版；数据库解密与媒体格式研究来自上游开源项目（Apache-2.0）。许可证：Apache-2.0（见 `LICENSE`）。
