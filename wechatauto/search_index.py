# -*- coding: utf-8 -*-
"""本地消息全文搜索索引（SQLite FTS5 trigram，只读微信数据）。

索引文件默认位于平台应用数据目录下的 ``index.db``（macOS 为
``~/Library/Application Support/wechatauto-macos/index.db``，Windows 为
``%LOCALAPPDATA%\\wechatauto-macos\\index.db``），可用环境变量
``WECHATAUTO_INDEX_PATH`` 覆盖。
只读取微信数据库（通过公开的 ``WeChatDB`` API），绝不写入微信数据目录。

搜索策略：
- 查询长度 >= 3 个字符：FTS5 trigram 分词器做子串匹配（中文无需分词）；
- 查询长度 1-2 个字符：trigram 无法命中，回退到有界 ``LIKE`` 查询；
- 所有查询都会对 FTS 语法/LIKE 通配符做转义，结果上限 200。
"""

from __future__ import annotations

import html
import os
import re
import sqlite3
import tempfile
import threading
import time

from typing import Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

SCHEMA_VERSION = "2"
PAGE_SIZE = 1000      # 每页读取的消息数（有界分页）
BATCH_SIZE = 1000     # 每个事务批量写入的行数
DEFAULT_LIMIT_PER_CHAT = 1000  # 默认只索引每个会话最近 N 条，避免百万级群重建过慢
MAX_CONTENT_CHARS = 2000       # FTS 只索引清洗后的文本，限制单条长度
MAX_LIMIT = 200
DEFAULT_LIMIT = 50
TRIGRAM_MIN = 3
_APP_DIR = "wechatauto-macos"
_INDEX_FILE = "index.db"


def default_index_path() -> str:
    """索引文件默认路径（环境变量 ``WECHATAUTO_INDEX_PATH`` 优先）。"""
    env = os.environ.get("WECHATAUTO_INDEX_PATH")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    from wechatauto.platform_paths import app_support_dir
    return os.path.join(app_support_dir(_APP_DIR), _INDEX_FILE)


def _chmod(path: str, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _connect_ro(path: str) -> Optional[sqlite3.Connection]:
    """只读打开已有索引；文件不存在返回 None，绝不创建文件。"""
    if not os.path.exists(path):
        return None
    uri = "file:%s?mode=ro" % quote(os.path.abspath(path))
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _configure(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")


_SCHEMA_SQL = [
    """CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY,
        value TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS messages(
        id INTEGER PRIMARY KEY,
        chat TEXT NOT NULL,
        chat_name TEXT NOT NULL DEFAULT '',
        local_id INTEGER NOT NULL,
        shard TEXT NOT NULL DEFAULT '',
        type TEXT NOT NULL DEFAULT '',
        sender TEXT NOT NULL DEFAULT '',
        create_time INTEGER NOT NULL DEFAULT 0,
        content TEXT NOT NULL DEFAULT '',
        sort_seq INTEGER NOT NULL DEFAULT 0,
        UNIQUE(chat, local_id, shard)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_messages_chat_seq
        ON messages(chat, sort_seq, local_id)""",
    """CREATE INDEX IF NOT EXISTS idx_messages_time
        ON messages(create_time)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
        content,
        content='messages',
        content_rowid='id',
        tokenize='trigram'
    )""",
    """CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
        INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
    END""",
    """CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
        INSERT INTO messages_fts(messages_fts, rowid, content)
        VALUES('delete', old.id, old.content);
    END""",
    """CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
        INSERT INTO messages_fts(messages_fts, rowid, content)
        VALUES('delete', old.id, old.content);
        INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
    END""",
    """CREATE TABLE IF NOT EXISTS chat_state(
        chat TEXT PRIMARY KEY,
        chat_name TEXT NOT NULL DEFAULT '',
        last_summary TEXT,
        last_time INTEGER,
        max_sort_seq INTEGER NOT NULL DEFAULT 0,
        max_local_id INTEGER NOT NULL DEFAULT 0,
        msg_count INTEGER NOT NULL DEFAULT 0
    )""",
]


def _create_schema(conn: sqlite3.Connection) -> None:
    for sql in _SCHEMA_SQL:
        conn.execute(sql)


def _schema_ok(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()
        if not row or str(row[0]) != SCHEMA_VERSION:
            return False
        conn.execute("SELECT 1 FROM messages LIMIT 1").fetchone()
        conn.execute("SELECT 1 FROM messages_fts LIMIT 1").fetchone()
        return True
    except sqlite3.Error:
        return False


def _escape_like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fts_phrase(q: str) -> str:
    """把用户输入包成 FTS5 字符串字面量（双引号转义），避免语法注入。"""
    return '"%s"' % q.replace('"', '""')


def _make_snippet(content: str, query: str, radius: int = 40) -> str:
    """短查询 LIKE 回退时的片段（围绕首个命中位置截断并加省略号）。"""
    if not content:
        return ""
    lower_c = content.lower()
    lower_q = query.lower()
    idx = lower_c.find(lower_q)
    if idx < 0:
        return content[: radius * 2] + ("…" if len(content) > radius * 2 else "")
    start = max(0, idx - radius)
    end = min(len(content), idx + len(query) + radius)
    out = content[start:end]
    if start > 0:
        out = "…" + out
    if end < len(content):
        out = out + "…"
    return out


def _msg_sort_seq(msg: dict) -> int:
    val = msg.get("sort_seq")
    if val is None:
        val = msg.get("local_id", 0)
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def _msg_local_id(msg: dict) -> int:
    try:
        return int(msg.get("local_id", 0))
    except (TypeError, ValueError):
        return 0


_RE_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
_RE_TEXT_TAG = re.compile(
    r"<(?:title|des|content|template|plain|text)>(.*?)"
    r"</(?:title|des|content|template|plain|text)>", re.S)
_RE_TAG = re.compile(r"<[^>]+>")
_RE_WS = re.compile(r"\s+")


def _searchable_content(msg: dict) -> str:
    """只保留可搜索的人类文本；图片/语音/视频/表情的 XML 不塞进 FTS。

    这样 FTS5 trigram 的索引体积和写入成本会小很多；同时避免把整段
    XML 属性（aeskey/cdnurl 等）当正文索引。
    """
    mtype = str(msg.get("type") or "")
    content = msg.get("content", "")
    if isinstance(content, bytes):
        content = content.decode("utf-8", errors="replace")
    elif content is None:
        content = ""
    else:
        content = str(content)
    text = content.strip()
    if not text:
        return ""
    if mtype in ("图片", "语音", "视频", "动画表情"):
        return ""
    if (text.startswith("<?xml") or text.startswith("<msg")
            or text.startswith("<sysmsg") or "<msg" in text[:120]):
        parts: List[str] = []
        for raw in _RE_TEXT_TAG.findall(text)[:4]:
            cleaned = html.unescape(_RE_TAG.sub(" ", raw)).strip()
            if cleaned:
                parts.append(cleaned)
        if not parts:
            plain = _RE_CDATA.sub(r"\1", text)
            plain = _RE_TAG.sub(" ", plain)
            plain = html.unescape(plain)
            plain = _RE_WS.sub(" ", plain).strip()
            if plain:
                parts.append(plain)
        text = " · ".join(parts).strip()
        if not text:
            return ""
    if len(text) > MAX_CONTENT_CHARS:
        text = text[:MAX_CONTENT_CHARS]
    return text


def _row_from_message(chat: str, chat_name: str, msg: dict) -> Optional[Tuple]:
    content = _searchable_content(msg)
    if not content:
        return None
    sender = msg.get("sender_username") or msg.get("sender") or ""
    mtype = msg.get("type", "")
    create_time = msg.get("create_time") or 0
    try:
        create_time = int(create_time)
    except (TypeError, ValueError):
        create_time = 0
    return (
        chat,
        chat_name or chat,
        _msg_local_id(msg),
        str(msg.get("shard") or ""),
        str(mtype),
        str(sender),
        create_time,
        content,
        _msg_sort_seq(msg),
    )


_UPSERT_SQL = (
    "INSERT INTO messages(chat, chat_name, local_id, shard, type, sender, "
    "create_time, content, sort_seq) VALUES(?,?,?,?,?,?,?,?,?) "
    "ON CONFLICT(chat, local_id, shard) DO UPDATE SET "
    "chat_name=excluded.chat_name, type=excluded.type, sender=excluded.sender, "
    "create_time=excluded.create_time, content=excluded.content, "
    "sort_seq=excluded.sort_seq"
)


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class SearchIndex:
    """微信消息本地全文搜索索引（SQLite FTS5）。"""

    def __init__(self, db=None, path: Optional[str] = None):
        self.db = db
        self.path = os.path.abspath(os.path.expanduser(path)) if path else default_index_path()
        self._lock = threading.Lock()
        self._building = False
        self._closed = False

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------
    def _ensure_parent(self) -> None:
        parent = os.path.dirname(self.path)
        if not parent:
            return
        created = not os.path.isdir(parent)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        if created:
            _chmod(parent, 0o700)

    def _progress(self, cb: Optional[Callable[[dict], None]], payload: dict) -> None:
        if cb is not None:
            cb(payload)

    def _resolve_db(self):
        if self.db is not None:
            return self.db
        from wechatauto.db import WeChatDB
        return WeChatDB()

    def _list_chats(self, db) -> Tuple[List[dict], Dict[str, dict]]:
        """返回 (含消息的会话列表, 用户名->会话信息)；只调用公开 API。"""
        sessions: Dict[str, dict] = {}
        try:
            sess = db.get_sessions(limit=100000) or []
        except Exception:
            sess = []
        for s in sess:
            user = s.get("username")
            if user:
                sessions[user] = s

        chats: List[dict] = []
        seen = set()
        listed = None
        if hasattr(db, "list_message_chats"):
            try:
                listed = db.list_message_chats(include_count=False)
            except TypeError:
                try:
                    listed = db.list_message_chats()
                except Exception:
                    listed = None
            except Exception:
                listed = None
        if listed is not None:
            for c in listed:
                user = c.get("username")
                if not user or user in seen:
                    continue
                seen.add(user)
                s = sessions.get(user, {})
                chats.append({
                    "username": user,
                    "name": c.get("name") or s.get("last_sender") or user,
                    "summary": s.get("summary"),
                    "last_time": s.get("last_time"),
                })
        if not chats:
            # 回退：仅用会话表（可能有会话不含消息，get_messages 返回空即可）
            for user, s in sessions.items():
                if user in seen:
                    continue
                seen.add(user)
                chats.append({
                    "username": user,
                    "name": s.get("last_sender") or user,
                    "summary": s.get("summary"),
                    "last_time": s.get("last_time"),
                })
        return chats, sessions

    def _iter_messages(self, db, user: str, stop_key: Optional[Tuple[int, int]] = None,
                       progress: Optional[Callable[[dict], None]] = None,
                       chat: str = "") -> Iterable[dict]:
        """按页从新到旧读取消息；遇到 <= stop_key 的水位即停止（增量用）。"""
        offset = 0
        cursor = None
        use_cursor = callable(getattr(db, "get_messages_before", None))
        while True:
            try:
                if use_cursor:
                    page = db.get_messages_before(
                        user, before=cursor, limit=PAGE_SIZE) or []
                else:
                    page = db.get_messages(user, limit=PAGE_SIZE, offset=offset) or []
            except Exception:
                return
            if not page:
                return
            for msg in page:
                key = (_msg_sort_seq(msg), _msg_local_id(msg))
                if stop_key is not None and key < stop_key:
                    return
                yield msg
            if len(page) < PAGE_SIZE:
                return
            if use_cursor:
                last = page[-1]
                seq = last.get("sort_seq")
                shard = last.get("shard")
                lid = last.get("local_id")
                if seq is None or shard is None or lid is None:
                    return
                cursor = (seq, shard, lid)
            else:
                offset += len(page)

    def _write_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def _count(self, conn: sqlite3.Connection) -> int:
        try:
            return int(conn.execute("SELECT count(*) FROM messages").fetchone()[0])
        except sqlite3.Error:
            return 0

    # ------------------------------------------------------------------
    # 公共 API
    # ------------------------------------------------------------------
    def status(self) -> dict:
        """索引状态：{ready, count, last_build, building, path}。"""
        base = {
            "ready": False,
            "count": 0,
            "last_build": None,
            "building": bool(self._building),
            "path": self.path,
        }
        if self._closed:
            return base
        conn = None
        try:
            conn = _connect_ro(self.path)
            if conn is None:
                return base
            if not _schema_ok(conn):
                return base
            base["ready"] = True
            base["count"] = self._count(conn)
            row = conn.execute(
                "SELECT value FROM meta WHERE key='last_build'"
            ).fetchone()
            base["last_build"] = row[0] if row else None
            return base
        except sqlite3.Error:
            return base
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def rebuild(self, db=None, progress: Optional[Callable[[dict], None]] = None,
                limit_per_chat: Optional[int] = None) -> dict:
        """全量重建索引（写入临时库后原子替换，重建期间旧索引仍可读）。

        ``limit_per_chat`` 默认 :data:`DEFAULT_LIMIT_PER_CHAT`（每会话最近 1000
        条）；百万级消息的群只索引最近窗口，重建耗时可控。传 ``0``/``None``
        可关闭限制（全量，慢）。
        """
        if limit_per_chat is None:
            limit_per_chat = DEFAULT_LIMIT_PER_CHAT
        limit_per_chat = max(0, int(limit_per_chat))
        with self._lock:
            if self._closed:
                raise RuntimeError("SearchIndex 已关闭")
            self._building = True
            try:
                db = db if db is not None else self._resolve_db()
                return self._rebuild_locked(db, progress, limit_per_chat)
            finally:
                self._building = False

    def _rebuild_locked(self, db, progress, limit_per_chat: int = DEFAULT_LIMIT_PER_CHAT) -> dict:
        self._ensure_parent()
        parent = os.path.dirname(self.path) or "."
        fd, tmp_path = tempfile.mkstemp(
            prefix=".index.", suffix=".tmp", dir=parent
        )
        os.close(fd)
        _chmod(tmp_path, 0o600)
        conn = None
        try:
            conn = sqlite3.connect(tmp_path, timeout=30.0)
            _configure(conn)
            _create_schema(conn)
            conn.commit()

            chats, _ = self._list_chats(db)
            total_chats = len(chats)
            total_msgs = 0
            batch: List[Tuple] = []

            def flush() -> None:
                if not batch:
                    return
                conn.executemany(_UPSERT_SQL, batch)
                conn.commit()
                batch.clear()

            started = _now_str()
            for idx, chat in enumerate(chats):
                user = chat["username"]
                chat_name = chat.get("name") or user
                count = 0
                scanned = 0
                wm_seq = 0
                wm_local = 0
                for msg in self._iter_messages(db, user, chat=user):
                    if limit_per_chat and scanned >= limit_per_chat:
                        break
                    scanned += 1
                    row = _row_from_message(user, chat_name, msg)
                    if row is not None:
                        batch.append(row)
                        count += 1
                        total_msgs += 1
                    seq = _msg_sort_seq(msg)
                    lid = _msg_local_id(msg)
                    if seq > wm_seq or (seq == wm_seq and lid > wm_local):
                        wm_seq, wm_local = seq, lid
                    if len(batch) >= BATCH_SIZE:
                        flush()
                        self._progress(progress, {
                            "phase": "rebuild",
                            "chat": user,
                            "chats_done": idx,
                            "chats_total": total_chats,
                            "messages": total_msgs,
                        })
                flush()
                conn.execute(
                    "INSERT INTO chat_state(chat, chat_name, last_summary, last_time, "
                    "max_sort_seq, max_local_id, msg_count) VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(chat) DO UPDATE SET chat_name=excluded.chat_name, "
                    "last_summary=excluded.last_summary, last_time=excluded.last_time, "
                    "max_sort_seq=excluded.max_sort_seq, "
                    "max_local_id=excluded.max_local_id, "
                    "msg_count=excluded.msg_count",
                    (
                        user, chat_name, chat.get("summary"), chat.get("last_time"),
                        wm_seq, wm_local, count,
                    ),
                )
                conn.commit()
                self._progress(progress, {
                    "phase": "rebuild",
                    "chat": user,
                    "chats_done": idx + 1,
                    "chats_total": total_chats,
                    "messages": total_msgs,
                })

            finished = _now_str()
            self._write_meta(conn, "schema_version", SCHEMA_VERSION)
            self._write_meta(conn, "last_build", finished)
            self._write_meta(conn, "built_at", started)
            self._write_meta(conn, "count", str(total_msgs))
            self._write_meta(conn, "limit_per_chat", str(limit_per_chat))
            conn.commit()
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            conn.close()
            conn = None
            _chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
            _chmod(self.path, 0o600)
            # 清理旧索引残留的 WAL/SHM（新文件已完整落盘）
            for suffix in ("-wal", "-shm"):
                try:
                    os.remove(self.path + suffix)
                except OSError:
                    pass
            return {
                "chats": total_chats,
                "messages": total_msgs,
                "limit_per_chat": limit_per_chat,
                "path": self.path,
                "last_build": finished,
            }
        except Exception:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            for p in (tmp_path, tmp_path + "-wal", tmp_path + "-shm"):
                try:
                    os.remove(p)
                except OSError:
                    pass
            raise

    def update(self, db=None, progress: Optional[Callable[[dict], None]] = None,
               limit_per_chat: Optional[int] = None) -> dict:
        """增量更新：跳过未变化的会话，仅读取新消息；索引缺失/版本不符则全量重建。"""
        if limit_per_chat is None:
            limit_per_chat = DEFAULT_LIMIT_PER_CHAT
        limit_per_chat = max(0, int(limit_per_chat))
        with self._lock:
            if self._closed:
                raise RuntimeError("SearchIndex 已关闭")
            self._building = True
            try:
                db = db if db is not None else self._resolve_db()
                # 检查现有索引是否可用
                need_rebuild = True
                conn = None
                try:
                    if os.path.exists(self.path):
                        conn = sqlite3.connect(self.path, timeout=30.0)
                        conn.row_factory = sqlite3.Row
                        _configure(conn)
                        if _schema_ok(conn):
                            need_rebuild = False
                        else:
                            conn.close()
                            conn = None
                except sqlite3.Error:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                    conn = None
                if need_rebuild:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                    return self._rebuild_locked(db, progress, limit_per_chat)
                try:
                    return self._update_locked(db, conn, progress, limit_per_chat)
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass
            finally:
                self._building = False

    def _update_locked(self, db, conn: sqlite3.Connection, progress,
                       limit_per_chat: int = DEFAULT_LIMIT_PER_CHAT) -> dict:
        _chmod(self.path, 0o600)
        chats, _ = self._list_chats(db)
        total_chats = len(chats)
        states: Dict[str, sqlite3.Row] = {}
        for row in conn.execute(
            "SELECT chat, chat_name, last_summary, last_time, max_sort_seq, "
            "max_local_id, msg_count FROM chat_state"
        ).fetchall():
            states[row["chat"]] = row

        new_msgs = 0
        changed_chats = 0
        skipped_chats = 0
        batch: List[Tuple] = []

        def flush() -> None:
            if not batch:
                return
            conn.executemany(_UPSERT_SQL, batch)
            conn.commit()
            batch.clear()

        for idx, chat in enumerate(chats):
            user = chat["username"]
            chat_name = chat.get("name") or user
            summary = chat.get("summary")
            last_time = chat.get("last_time")
            state = states.get(user)
            if state is not None and summary is not None \
                    and state["last_summary"] == summary \
                    and state["last_time"] == last_time:
                # 会话摘要/时间未变：跳过读取消息；名称变化只更新名称列
                if state["chat_name"] != chat_name:
                    conn.execute(
                        "UPDATE messages SET chat_name=? WHERE chat=?", (chat_name, user)
                    )
                    conn.execute(
                        "UPDATE chat_state SET chat_name=? WHERE chat=?", (chat_name, user)
                    )
                    conn.commit()
                skipped_chats += 1
                self._progress(progress, {
                    "phase": "update",
                    "chat": user,
                    "chats_done": idx + 1,
                    "chats_total": total_chats,
                    "messages": new_msgs,
                    "skipped": True,
                })
                continue

            changed_chats += 1
            if state is not None and state["chat_name"] != chat_name:
                conn.execute(
                    "UPDATE messages SET chat_name=? WHERE chat=?", (chat_name, user)
                )
            stop_key = None
            wm_seq = 0
            wm_local = 0
            old_count = 0
            old_wm = None
            if state is not None:
                stop_key = (int(state["max_sort_seq"]), int(state["max_local_id"]))
                wm_seq, wm_local = stop_key
                old_wm = stop_key
                old_count = int(state["msg_count"] or 0)
            added = 0
            scanned = 0
            for msg in self._iter_messages(db, user, stop_key=stop_key, chat=user):
                if limit_per_chat and scanned >= limit_per_chat:
                    break
                scanned += 1
                seq = _msg_sort_seq(msg)
                lid = _msg_local_id(msg)
                key = (seq, lid)
                row = _row_from_message(user, chat_name, msg)
                if row is not None:
                    batch.append(row)
                    if old_wm is None or key > old_wm:
                        added += 1
                        new_msgs += 1
                if seq > wm_seq or (seq == wm_seq and lid > wm_local):
                    wm_seq, wm_local = seq, lid
                if len(batch) >= BATCH_SIZE:
                    flush()
            flush()
            conn.execute(
                "INSERT INTO chat_state(chat, chat_name, last_summary, last_time, "
                "max_sort_seq, max_local_id, msg_count) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(chat) DO UPDATE SET chat_name=excluded.chat_name, "
                "last_summary=excluded.last_summary, last_time=excluded.last_time, "
                "max_sort_seq=excluded.max_sort_seq, "
                "max_local_id=excluded.max_local_id, "
                "msg_count=excluded.msg_count",
                (
                    user, chat_name, summary, last_time,
                    wm_seq, wm_local, old_count + added,
                ),
            )
            conn.commit()
            self._progress(progress, {
                "phase": "update",
                "chat": user,
                "chats_done": idx + 1,
                "chats_total": total_chats,
                "messages": new_msgs,
            })

        finished = _now_str()
        self._write_meta(conn, "last_build", finished)
        self._write_meta(conn, "count", str(self._count(conn)))
        self._write_meta(conn, "limit_per_chat", str(limit_per_chat))
        conn.commit()
        return {
            "chats": changed_chats,
            "skipped_chats": skipped_chats,
            "messages": new_msgs,
            "count": self._count(conn),
            "limit_per_chat": limit_per_chat,
            "path": self.path,
            "last_build": finished,
        }

    def search(self, query: str, limit: int = DEFAULT_LIMIT) -> List[dict]:
        """搜索消息；返回按相关度排序的片段列表（最多 200 条）。"""
        if self._closed:
            return []
        q = (query or "").strip()
        if not q:
            return []
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = DEFAULT_LIMIT
        limit = max(1, min(limit, MAX_LIMIT))

        conn = None
        try:
            conn = _connect_ro(self.path)
            if conn is None:
                return []
            if not _schema_ok(conn):
                return []
            if len(q) >= TRIGRAM_MIN:
                try:
                    return self._search_fts(conn, q, limit)
                except sqlite3.Error:
                    pass  # FTS 语法/损坏回退到 LIKE
            return self._search_like(conn, q, limit)
        except sqlite3.Error:
            return []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _search_fts(self, conn: sqlite3.Connection, q: str, limit: int) -> List[dict]:
        sql = (
            "SELECT m.chat, m.chat_name, m.local_id, m.shard, m.type, m.sender, "
            "m.create_time, snippet(messages_fts, 0, '[', ']', '…', 16) AS snippet "
            "FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
            "WHERE messages_fts MATCH ? "
            "ORDER BY bm25(messages_fts), m.create_time DESC LIMIT ?"
        )
        rows = conn.execute(sql, (_fts_phrase(q), limit)).fetchall()
        return [self._result_row(r) for r in rows]

    def _search_like(self, conn: sqlite3.Connection, q: str, limit: int) -> List[dict]:
        pattern = "%" + _escape_like(q) + "%"
        sql = (
            "SELECT chat, chat_name, local_id, shard, type, sender, create_time, "
            "content FROM messages WHERE content LIKE ? ESCAPE '\\' "
            "ORDER BY create_time DESC, local_id DESC LIMIT ?"
        )
        rows = conn.execute(sql, (pattern, limit)).fetchall()
        out = []
        for r in rows:
            item = self._result_row(r)
            item["snippet"] = _make_snippet(r["content"], q)
            out.append(item)
        return out

    @staticmethod
    def _result_row(r: sqlite3.Row) -> dict:
        return {
            "chat": r["chat"],
            "chat_name": r["chat_name"],
            "local_id": r["local_id"],
            "shard": r["shard"],
            "type": r["type"],
            "sender": r["sender"],
            "create_time": r["create_time"],
            "snippet": (r["snippet"] if "snippet" in r.keys() else "") or "",
        }

    def close(self) -> None:
        """关闭索引（本类不持有长连接，仅标记关闭；幂等）。"""
        self._closed = True

    def __enter__(self) -> "SearchIndex":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
