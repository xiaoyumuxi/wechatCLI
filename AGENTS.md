# AGENTS.md

macOS-only library for the **WeChat 4.x desktop client** (not web). Read paths are **read-only**; optional `sender.WeChatSender` drives the logged-in WeChat UI through Accessibility to send plain text. Message APIs take **usernames** (`wxid_*` or `xxx@chatroom`), **never nicknames** — convert with `db.search_contact()` / `db.group_name_to_id()`.

## Architecture
- **Read path**: `db.py` (`WeChatDB`, `Listener`, `GroupMemberWatcher`) decrypts SQLCipher-4 DBs into `$TMPDIR/wechatauto_db/<account>/` and queries with `sqlite3`. `media.py` (`MediaDownloader`) decrypts local image/voice/video/file caches. `moment.py` (`MomentDB`) reads `sns.db`. `recall.py`, `auto_download.py`, `moment_observer.py` build on the read path.
- **macOS keys**: `macos_keys.py` copies `WeChat.app` to a private temp dir, re-signs the copy with original entitlements + `get-task-allow`, launches it under LLDB, breaks on `CCKeyDerivationPBKDF`, verifies page-1 HMAC, deletes the copy and reopens the original. Installed app is never modified. Requires arm64 and normal WeChat quit first.
- **Optional send**: `sender.py` (`WeChatSender`, CLI `send`/`send-file`/`send-image`/`send-voice`, RPC `message.send*`) uses macOS Accessibility APIs and CGEvent input events to search a uniquely displayed chat, send text/file/image through WeChat UI, and record/send voice via the microphone button. Local 1–60s audio files go through `voice_route.py`: ffmpeg decodes and plays into BlackHole while the default input device is temporarily switched to BlackHole and restored. Requires Accessibility permission; refuses ambiguous display names and non-empty drafts; attachments require no open file picker.
- **RPC sidecar**: `rpc.py` serves newline-delimited JSON-RPC 2.0 on stdio (`python -m wechatauto serve`), stdout exclusively JSON, fast/slow thread pools, persistent `WeChatDB`, 2s TTL caches, listener/keys/export events.
- **Search index**: `search_index.py` owns `~/Library/Application Support/wechatauto-macos/index.db` (FTS5 trigram); default window is recent 1000 messages/chat, content is cleaned (no media XML), batched WAL transactions; rebuild is atomic temp-file swap.
- **Viva UI**: `ui/` is a Go module pinned to `github.com/vivaui/viva v0.6.12`, read-only three-pane app; virtualized `ui.List`, bounded 2000-row / 8-chat LRU timeline cache, cursor pagination via `messages.page` `next_cursor`, debounced search, background index build.
- **ChatLab sync**: `chatlab.py` streams decrypted message shards and pushes to ChatLab's local Push API (`POST /api/v1/imports/:sessionId`) in chronological batches, tracks per-chat `sort_seq` watermarks in `~/Library/Application Support/wechatauto-macos/chatlab_sync.json`; CLI entry is `wechatauto chatlab sync|status|schedule` (`--chat`, `--full`). Daily LaunchAgent `com.wechatauto.chatlab-sync` runs via a Ghostty one-shot wrapper (Ghostty has TCC Full Disk Access; direct launchd Python is denied). Token is read from `~/.chatlab/settings/api-server.json` or `CHATLAB_API_TOKEN`.
- **Multi-account**: keys live per account directory in `~/Library/Application Support/wechatauto_keys/<account>.json`; extract once per account with `wechatauto.macos_keys` while that account is logged in. ChatLab state v2 records `legacy_account`: first/historical account keeps `wechat_<username>` + bare state keys, other accounts use `wechat_<account>_<username>` + `<account>::<username>` keys; `chatlab sync --account <dir>` selects explicitly. Merged sessions can set state `merge.senders` / `merge.account_names`; sync applies mapping and skips meta/members payloads.
- **Key files**: `~/Library/Application Support/wechatauto_keys/<account>.json` (`0600`, plaintext JSON map `rel -> hex`), overridable with `WECHATAUTO_KEYS_DIR`; explicit `keys_file=` / `master_key=` / `WECHATAUTO_KEYS_FILE` also supported.
- **Platform**: macOS only. `wechatauto/__init__.py` is lazy (`__getattr__`). Removed Windows UI/send/UIA/Win32 modules by design.

## Running / verifying
- Install: `.venv/bin/python -m pip install -e .` (deps: Pillow, colorama, cryptography, imageio-ffmpeg, zstandard).
- Offline tests: `.venv/bin/python -m unittest discover -s tests -v` (110 tests: pure logic + media fixtures + RPC + FTS5 + ChatLab conversion/sync + sender/voice-route logic; no live WeChat needed). UI: `cd ui && go test ./... && go vet ./... && go build ./...`.
 - Live read check: `.venv/bin/python -m wechatauto doctor` → expect `数据库密钥：N/N 个库可解密`; then `sessions` / `messages` / `moments`.
 - Live ChatLab check: ChatLab API enabled (Settings → ChatLab API), then `.venv/bin/python -m wechatauto chatlab status`; manual incremental sync `.venv/bin/python -m wechatauto chatlab sync`; schedule `.venv/bin/python -m wechatauto chatlab schedule --install --time 05:00` (verify with `launchctl print gui/$(id -u)/com.wechatauto.chatlab-sync`). Logs: `~/Library/Logs/wechatauto-chatlab-sync.log`.
- Live key extraction (quits/relaunches WeChat): `.venv/bin/python -m wechatauto.macos_keys` — verified 23/23 DBs on WeChat 4.2.1 arm64.
- Reading the WeChat container needs Full Disk Access for the terminal/Python app (TCC). If `auto_detect_db_dir()` returns `None`, check that first.
- `macos_keys.py` uses `/usr/bin/python3` + `PYTHONPATH=$(/usr/bin/lldb -P)`; it avoids importing the package so it works without the venv.

## Conventions
- All module docstrings/comments are in **Chinese**; public API in English. Keep that style.
- Decrypted-DB cache is gated by `db.STAMP_VERSION`: bump it when changing WAL merge/decryption logic.
- `real_sender_id` is a rowid into the **row's own shard** `Name2Id` table, not `message_resource.db`; `db.py` resolves it per shard into `sender_username` (never compare the number against a constant).
- Keep deliberately-quirky fixes from upstream: WAL frame-salt filtering, skip `migrate/*`, `zstandard` long-text decode.
- Performance invariants: no full-DB materialization; new message pagination should use cursor (`get_messages_before`); search index must keep the per-chat window capped by default and never index raw media XML; UI caches must stay bounded.
- Version is synced in `pyproject.toml` `project.version` and `wechatauto/__init__.py` `__version__` (currently `1.3.0.10`).
