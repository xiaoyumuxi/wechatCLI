# AGENTS.md

macOS-only **read-only** library for the **WeChat 4.x desktop client** (not web). Message APIs take **usernames** (`wxid_*` or `xxx@chatroom`), **never nicknames** — convert with `db.search_contact()` / `db.group_name_to_id()`.

## Architecture
- **Read path**: `db.py` (`WeChatDB`, `Listener`, `GroupMemberWatcher`) decrypts SQLCipher-4 DBs into `$TMPDIR/wechatauto_db/<account>/` and queries with `sqlite3`. `media.py` (`MediaDownloader`) decrypts local image/voice/video/file caches. `moment.py` (`MomentDB`) reads `sns.db`. `recall.py`, `auto_download.py`, `moment_observer.py` build on the read path.
- **macOS keys**: `macos_keys.py` copies `WeChat.app` to a private temp dir, re-signs the copy with original entitlements + `get-task-allow`, launches it under LLDB, breaks on `CCKeyDerivationPBKDF`, verifies page-1 HMAC, deletes the copy and reopens the original. Installed app is never modified. Requires arm64 and normal WeChat quit first.
- **Key files**: `~/Library/Application Support/wechatauto_keys/<account>.json` (`0600`, plaintext JSON map `rel -> hex`), overridable with `WECHATAUTO_KEYS_DIR`; explicit `keys_file=` / `master_key=` / `WECHATAUTO_KEYS_FILE` also supported.
- **Platform**: macOS only. `wechatauto/__init__.py` is lazy (`__getattr__`). Removed Windows UI/send/UIA/Win32 modules by design.

## Running / verifying
- Install: `.venv/bin/python -m pip install -e .` (deps: Pillow, colorama, cryptography, imageio-ffmpeg, zstandard).
- Offline tests: `.venv/bin/python -m unittest discover -s tests -v` (pure logic + media fixtures; no live WeChat needed).
- Live read check: `.venv/bin/python -m wechatauto doctor` → expect `数据库密钥：N/N 个库可解密`; then `sessions` / `messages` / `moments`.
- Live key extraction (quits/relaunches WeChat): `.venv/bin/python -m wechatauto.macos_keys` — verified 23/23 DBs on WeChat 4.2.1 arm64.
- Reading the WeChat container needs Full Disk Access for the terminal/Python app (TCC). If `auto_detect_db_dir()` returns `None`, check that first.
- `macos_keys.py` uses `/usr/bin/python3` + `PYTHONPATH=$(/usr/bin/lldb -P)`; it avoids importing the package so it works without the venv.

## Conventions
- All module docstrings/comments are in **Chinese**; public API in English. Keep that style.
- Decrypted-DB cache is gated by `db.STAMP_VERSION`: bump it when changing WAL merge/decryption logic.
- `real_sender_id` is a rowid into the **row's own shard** `Name2Id` table, not `message_resource.db`; `db.py` resolves it per shard into `sender_username` (never compare the number against a constant).
- Keep deliberately-quirky fixes from upstream: WAL frame-salt filtering, skip `migrate/*`, `zstandard` long-text decode.
- Version is synced in `pyproject.toml` `project.version` and `wechatauto/__init__.py` `__version__` (currently `1.3.0.10`).
