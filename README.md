# wechatauto-replica（macOS 只读版）

macOS 微信 4.x 本地数据读取库：SQLCipher 数据库解密、会话/消息/联系人/群成员读取、导出、本地图片/语音/文件解密、朋友圈读取、新消息监听，以及 macOS 专用的数据库密钥提取工具。

> 仅支持 **macOS**（密钥提取工具要求 Apple Silicon arm64）。只读，不修改微信数据，不驱动微信界面。

## 环境要求

- macOS，微信 4.x 已登录（读取时建议保持微信运行）
- Python 3.9+
- 给运行 Python 的终端/应用授予 **完全磁盘访问权限**（系统设置 → 隐私与安全性 → 完全磁盘访问权限）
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
- 搜索：首次启动后台建立本地 FTS5 trigram 索引（默认每会话最近 1000 条，约 22s / 8.5 万条；索引位于 `~/Library/Application Support/wechatauto-macos/index.db`），也可在“设置”或搜索结果页手动重建。
- 媒体：图片/语音/视频/文件只从本机缓存解密，不驱动微信界面；可保存并“打开”。原图/界面发送/朋友圈互动仍不在 macOS 版范围。

### JSON-RPC sidecar 协议

UI 与 Python 之间使用 stdio 上的按行 JSON-RPC 2.0（stdout 只有 JSON，日志走 stderr）：

```bash
printf '{"jsonrpc":"2.0","id":1,"method":"app.status"}\n' | .venv/bin/python -m wechatauto serve
```

支持 `ping`、`app.status`、`accounts.list`、`keys.status/keys.extract`、`chats.list`、`messages.page`（支持 `cursor=[sort_seq, shard, local_id]` 深翻不退化；每条消息带 `sender_name`，为通讯录备注/昵称，找不到回退 wxid）、`contacts.search`、`groups.*`、`labels.list`、`media.status/media.fetch`、`moments.*`、`search.*`、`export.run`、`listener.start/stop`、`settings.get/set`；事件通知包括 `message.new`、`keys.progress`、`export.progress`、`listener.status`。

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

# 下载某个会话的本机图片（解密本地缓存，不驱动界面）
.venv/bin/python -m wechatauto images 妈妈 --out /tmp/wechat_images

# 看朋友圈（本机缓存）
.venv/bin/python -m wechatauto moments --limit 20
.venv/bin/python -m wechatauto moments --limit 20 --json

# 监听新消息
.venv/bin/python -m wechatauto listen 妈妈
.venv/bin/python -m wechatauto listen --all
```

不带子命令时进入交互菜单（中文别名也支持：`体检` / `会话` / `消息` / `导出` / `图片` / `朋友圈` / `监听`）。

## Python API

```python
from wechatauto import WeChatDB, MomentDB, MediaDownloader

db = WeChatDB()                       # 自动定位账号并加载密钥

sessions = db.get_sessions(limit=20)
hits = db.search_contact("妈妈")       # 按昵称/备注/微信号搜索
username = hits[0]["username"]
msgs = db.get_messages(username, limit=20)   # 注意：传 username，不是显示名

moments = MomentDB(db).get_moments(limit=20)

media = MediaDownloader(db)
media.download_image(username, local_id=123, save_dir="/tmp/out")
media.download_media(username, local_id=123, save_dir="/tmp/out")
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
- 只读：不发送消息、不改备注、不操作朋友圈点赞/评论、不驱动微信窗口、不下载原图。
- 语音转 WAV 需要自备 `silkdec`：设置 `WECHATAUTO_SILKDEC=/path/to/silkdec` 或放到 `PATH`；找不到时保留 `.silk` 原文件。
- 微信大版本更新可能改变数据库/界面结构；密钥提取依赖 `CCKeyDerivationPBKDF` 与当前登录流程，若失败请先运行 `doctor` 查看状态。

## 测试

```bash
# Python：82 个离线测试
.venv/bin/python -m unittest discover -s tests -v

# Go/Viva UI：RPC 客户端、分页缓存、无头渲染测试
cd ui && go test ./... && go vet ./... && go build ./...
```

离线测试覆盖：SQLCipher 页 1 HMAC 校验、密钥缓存封装、消息内容格式化、媒体文件类型/身份、图片密钥探针、RPC 协议、FTS5 搜索索引等。

## 致谢与许可

本项目为 macOS 只读整理版；数据库解密与媒体格式研究来自上游开源项目（Apache-2.0）。许可证：Apache-2.0（见 `LICENSE`）。
