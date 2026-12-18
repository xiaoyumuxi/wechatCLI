# -*- coding: utf-8 -*-
"""JSON-RPC 2.0 stdio sidecar（macOS / Windows 客户端使用）。

协议：stdin/stdout 上按行分隔的 JSON-RPC 2.0（UTF-8）。
- stdout 只写 JSON-RPC 行（响应与 ``event`` 通知），日志/警告一律去 stderr。
- 请求由线程池并发处理，响应可乱序，写 stdout 用锁串行化。
- 同一账号复用同一个 :class:`wechatauto.db.WeChatDB` 实例；不写微信数据目录。
- 慢操作（媒体解密、导出、密钥提取、重建索引）走独立线程池，不堵快请求。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import logging
import os
import subprocess
import sys
import threading
import time
import traceback
from typing import Any, Callable, Dict, List, Optional, Set

from wechatauto.platform_paths import app_support_dir

APP_NAME = "wechatauto-macos"
APP_SUPPORT_DIR = app_support_dir(APP_NAME)
SETTINGS_PATH = os.path.join(APP_SUPPORT_DIR, "settings.json")
MEDIA_CACHE_DIR = os.path.join(APP_SUPPORT_DIR, "media")

DEFAULT_SETTINGS = {
    "silkdec_path": "",
    "theme": "system",
    "last_account": "",
}
ALLOWED_SETTINGS = frozenset(DEFAULT_SETTINGS)

# 与 cli._TYPE_ALIASES 保持一致；消息类型在库里是中文名。
TYPE_ALIASES = {
    "text": "文本", "文本": "文本",
    "image": "图片", "pic": "图片", "图片": "图片",
    "voice": "语音", "audio": "语音", "语音": "语音",
    "video": "视频", "视频": "视频",
    "file": "文件/链接/卡片", "文件": "文件/链接/卡片",
    "link": "文件/链接/卡片", "card": "文件/链接/卡片",
    "sticker": "动画表情", "表情": "动画表情",
    "system": "系统消息", "系统": "系统消息",
    "redpacket": "红包", "红包": "红包",
}

_MISS = object()
_SLOW_METHODS = frozenset({
    "media.fetch", "media.status", "export.run", "keys.extract",
    "search.rebuild", "moments.page", "moments.interactions", "moments.post",
    "message.send", "message.send_file", "message.send_image",
    "message.send_voice",
})


# ---------------------------------------------------------------------------
# 错误与工具
# ---------------------------------------------------------------------------
class RpcError(Exception):
    """带 JSON-RPC 错误码的异常。"""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.data = data


def _json_default(obj: Any) -> Any:
    """保证任何返回值都能序列化成 JSON（绝不把 bytes 直接丢给 json）。"""
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return bytes(obj).decode("utf-8", "replace")
    if isinstance(obj, (set, frozenset)):
        return list(obj)
    if isinstance(obj, tuple):
        return list(obj)
    return str(obj)


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("wechatauto-replica")
    except Exception:
        try:
            import wechatauto
            return getattr(wechatauto, "__version__", "unknown")
        except Exception:
            return "unknown"


def _log_err(msg: str) -> None:
    try:
        sys.stderr.write("[wechatauto-rpc] %s\n" % msg)
        sys.stderr.flush()
    except Exception:
        pass


def _int_param(params: dict, name: str, default: Optional[int] = None,
               minimum: Optional[int] = None,
               maximum: Optional[int] = None) -> int:
    v = params.get(name)
    if v is None or v == "":
        if default is None:
            raise RpcError(-32602, "缺少参数: %s" % name)
        v = default
    if isinstance(v, bool):
        raise RpcError(-32602, "参数 %s 必须是整数" % name)
    try:
        iv = int(v)
    except (TypeError, ValueError):
        raise RpcError(-32602, "参数 %s 必须是整数" % name)
    if minimum is not None and iv < minimum:
        iv = minimum
    if maximum is not None and iv > maximum:
        iv = maximum
    return iv


def _float_param(params: dict, name: str, default: float,
                 minimum: Optional[float] = None,
                 maximum: Optional[float] = None) -> float:
    v = params.get(name)
    if v is None or v == "":
        v = default
    if isinstance(v, bool):
        raise RpcError(-32602, "参数 %s 必须是数字" % name)
    try:
        fv = float(v)
    except (TypeError, ValueError):
        raise RpcError(-32602, "参数 %s 必须是数字" % name)
    if minimum is not None and fv < minimum:
        fv = minimum
    if maximum is not None and fv > maximum:
        fv = maximum
    return fv


def _require_str(params: dict, name: str, allow_empty: bool = False) -> str:
    v = params.get(name)
    if not isinstance(v, str):
        raise RpcError(-32602, "缺少参数: %s" % name)
    v = v.strip()
    if not v and not allow_empty:
        raise RpcError(-32602, "缺少参数: %s" % name)
    return v


def _parse_types(value: Any) -> Optional[Set[str]]:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        raw = [x.strip() for x in value.split(",")]
    elif isinstance(value, (list, tuple)):
        raw = [str(x).strip() for x in value]
    else:
        raw = [str(value).strip()]
    out: Set[str] = set()
    for t in raw:
        if not t:
            continue
        out.add(TYPE_ALIASES.get(t.lower(), t))
    return out or None


def _read_settings_file(path: str) -> dict:
    data = dict(DEFAULT_SETTINGS)
    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            for k in ALLOWED_SETTINGS:
                if k in loaded:
                    data[k] = loaded[k]
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return data


def _write_settings_file(path: str, data: dict) -> None:
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 懒加载工厂（测试可替换）
# ---------------------------------------------------------------------------
def _new_db(account: Optional[str] = None):
    from wechatauto import WeChatDB
    if account:
        return WeChatDB(account=account)
    return WeChatDB()


def _new_media_downloader(db, save_dir: Optional[str] = None):
    from wechatauto.media import MediaDownloader
    return MediaDownloader(db, save_dir=save_dir)


def _new_moment_db(db):
    from wechatauto import MomentDB
    return MomentDB(db)


def _new_listener(db, interval: float = 1.0):
    from wechatauto.db import Listener
    return Listener(db, interval=interval)


def _new_search_index(db):
    from wechatauto.search_index import SearchIndex
    return SearchIndex(db=db)


# ---------------------------------------------------------------------------
# 服务端
# ---------------------------------------------------------------------------
class RpcServer:
    """按行读取 JSON-RPC 请求并并发执行的 sidecar 服务。"""

    def __init__(self, account: Optional[str] = None, workers: int = 4,
                 python: Optional[str] = None, stream=None, stdin=None,
                 db_factory: Optional[Callable] = None,
                 listener_factory: Optional[Callable] = None,
                 settings_path: Optional[str] = None,
                 media_dir: Optional[str] = None):
        self.account = account or None
        self.workers = max(1, int(workers or 1))
        self.python = python or sys.executable
        self._out = stream
        self._stdin = stdin
        self._db_factory = db_factory or _new_db
        self._listener_factory = listener_factory or _new_listener
        self.settings_path = settings_path or SETTINGS_PATH
        self.media_dir = media_dir or MEDIA_CACHE_DIR

        self._write_lock = threading.Lock()
        self._closed = False
        self._shutdown_done = False
        self._shutdown_lock = threading.Lock()

        self._db_lock = threading.Lock()
        self._db = None
        self._db_error: Optional[str] = None
        self._db_error_at = 0.0

        self._cache_lock = threading.Lock()
        self._cache: Dict[Any, tuple] = {}
        self._cache_ttl = 2.0

        self._listener_lock = threading.Lock()
        self._listener = None
        self._listener_info = {"running": False, "chats": [], "all": False,
                               "interval": 1.0}

        self._search_lock = threading.Lock()
        self._search_index = None
        self._search_error: Optional[str] = None

        self._settings_lock = threading.Lock()

        self._pending_lock = threading.Lock()
        self._pending: Set[concurrent.futures.Future] = set()

        self._fast_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.workers, thread_name_prefix="wxrpc")
        slow_workers = max(1, self.workers)
        self._slow_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=slow_workers, thread_name_prefix="wxrpc-slow")

        self._apply_settings_env(self._load_settings())

    # ------------------------------------------------------------------ 设置
    def _load_settings(self) -> dict:
        with self._settings_lock:
            return _read_settings_file(self.settings_path)

    def _apply_settings_env(self, settings: dict) -> None:
        silk = settings.get("silkdec_path")
        if isinstance(silk, str) and silk.strip():
            os.environ["WECHATAUTO_SILKDEC"] = silk.strip()

    # ------------------------------------------------------------------ 输出
    def _write_obj(self, obj: Any) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=_json_default,
                          separators=(",", ":"))
        with self._write_lock:
            out = self._out
            if out is None:
                return
            try:
                out.write(line + "\n")
                out.flush()
            except Exception:
                pass

    def _write_result(self, req_id: Any, result: Any) -> None:
        self._write_obj({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _write_error(self, req_id: Any, code: int, message: str,
                     data: Any = None) -> None:
        err = {"code": int(code), "message": str(message)}
        if data is not None:
            err["data"] = data
        self._write_obj({"jsonrpc": "2.0", "id": req_id, "error": err})

    def _notify(self, event_type: str, data: Any) -> None:
        self._write_obj({
            "jsonrpc": "2.0",
            "method": "event",
            "params": {"type": event_type, "data": data},
        })

    # ------------------------------------------------------------------ 缓存
    def _cache_get(self, key: Any):
        now = time.time()
        with self._cache_lock:
            item = self._cache.get(key)
            if item is None:
                return _MISS
            if item[0] <= now:
                self._cache.pop(key, None)
                return _MISS
            return item[1]

    def _cache_set(self, key: Any, value: Any, ttl: Optional[float] = None) -> None:
        with self._cache_lock:
            self._cache[key] = (time.time() + (self._cache_ttl if ttl is None else ttl),
                                value)

    def _cache_clear(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    # ------------------------------------------------------------------ DB
    def _get_db(self):
        with self._db_lock:
            if self._db is not None:
                return self._db
            now = time.time()
            if self._db_error and now - self._db_error_at < 2.0:
                raise RpcError(-32000, "无法打开微信本地库: %s" % self._db_error)
            try:
                db = self._db_factory(self.account)
            except Exception as e:
                self._db_error = "%s: %s" % (type(e).__name__, e)
                self._db_error_at = now
                raise RpcError(-32000, "无法打开微信本地库: %s" % self._db_error)
            self._db = db
            self._db_error = None
            return db

    def _reset_db(self) -> None:
        with self._search_lock:
            idx = self._search_index
            self._search_index = None
            self._search_error = None
        if idx is not None:
            try:
                idx.close()
            except Exception:
                pass
        with self._db_lock:
            self._db = None
            self._db_error = None
            self._db_error_at = 0.0
        self._cache_clear()

    def _nick_map(self, db) -> dict:
        fn = getattr(db, "nickname_map", None)
        if callable(fn):
            try:
                m = fn()
                if isinstance(m, dict):
                    return m
            except Exception:
                pass
        return {}

    def _display_name(self, db, user: str, fallback: Optional[str] = None) -> str:
        nicks = self._nick_map(db)
        if user in nicks and nicks[user]:
            return str(nicks[user])
        try:
            n = db.get_nickname(user)
            if n:
                return str(n)
        except Exception:
            pass
        return fallback or user

    def _name_resolver(self, db):
        """返回 username -> 备注/昵称 的解析函数（复用 nickname_map 缓存）。"""
        nicks = self._nick_map(db)
        own = getattr(db, "wxid", "") or ""
        own_name = nicks.get(own, "")
        if own and not own_name:
            try:
                own_name = db.get_nickname(own) or ""
            except Exception:
                own_name = ""

        def resolve(username: str) -> str:
            u = username or ""
            if not u:
                return ""
            if own and u == own and own_name:
                return own_name
            return nicks.get(u) or u

        return resolve

    def _resolve_chat(self, db, who: str) -> str:
        who = (who or "").strip()
        if not who:
            raise RpcError(-32602, "缺少参数: chat")
        if who == "filehelper" or who.endswith("@chatroom") or who.startswith("wxid_"):
            return who
        hits = []
        try:
            hits = db.search_contact(who) or []
        except Exception:
            hits = []
        exact = [h for h in hits if who in (h.get("nick_name"), h.get("remark"))]
        if len(exact) == 1:
            return str(exact[0].get("username") or who)
        if len(exact) > 1:
            raise RpcError(-32602, "「%s」同时匹配 %d 个联系人，请改用 wxid 或群号"
                           % (who, len(exact)))
        try:
            gid = db.group_name_to_id(who)
            if gid:
                return str(gid)
        except Exception:
            pass
        return who

    # ------------------------------------------------------------------ 方法表
    _METHODS = {
        "ping": "_m_ping",
        "app.status": "_m_app_status",
        "accounts.list": "_m_accounts_list",
        "keys.status": "_m_keys_status",
        "keys.extract": "_m_keys_extract",
        "chats.list": "_m_chats_list",
        "messages.page": "_m_messages_page",
        "message.send": "_m_message_send",
        "message.send_file": "_m_message_send_file",
        "message.send_image": "_m_message_send_image",
        "message.send_voice": "_m_message_send_voice",
        "contacts.search": "_m_contacts_search",
        "groups.list": "_m_groups_list",
        "groups.members": "_m_groups_members",
        "labels.list": "_m_labels_list",
        "media.status": "_m_media_status",
        "media.fetch": "_m_media_fetch",
        "moments.page": "_m_moments_page",
        "moments.interactions": "_m_moments_interactions",
        "moments.post": "_m_moments_post",
        "search.query": "_m_search_query",
        "search.status": "_m_search_status",
        "search.rebuild": "_m_search_rebuild",
        "export.run": "_m_export_run",
        "listener.start": "_m_listener_start",
        "listener.stop": "_m_listener_stop",
        "settings.get": "_m_settings_get",
        "settings.set": "_m_settings_set",
    }

    # ------------------------------------------------------------------ 基础方法
    def _m_ping(self, params: dict) -> dict:
        return {"pong": True, "ok": True, "time": time.time(),
                "version": _version()}

    def _keys_status_for(self, db) -> dict:
        files = getattr(db, "_db_files", []) or []
        total = len(files)
        valid = 0
        missing: List[str] = []
        for entry in files:
            rel = entry[0]
            try:
                ok = bool(db._key_works(rel))
            except Exception:
                ok = False
            if ok:
                valid += 1
            else:
                missing.append(rel)
        image_key = False
        try:
            md = _new_media_downloader(db, save_dir=self.media_dir)
            image_key = bool(md.detect_image_key())
        except Exception:
            image_key = False
        return {
            "account": getattr(db, "account", None),
            "total": total,
            "valid": valid,
            "ready": bool(total > 0 and valid == total),
            "missing": missing,
            "image_key": image_key,
        }

    def _m_keys_status(self, params: dict) -> dict:
        try:
            db = self._get_db()
        except RpcError as e:
            return {"account": self.account, "total": 0, "valid": 0,
                    "ready": False, "missing": [], "image_key": False,
                    "error": e.message}
        key = ("keys_status", getattr(db, "account", None))
        cached = self._cache_get(key)
        if cached is not _MISS:
            return cached
        st = self._keys_status_for(db)
        self._cache_set(key, st)
        return st

    def _m_app_status(self, params: dict) -> dict:
        version = _version()
        base = {
            "version": version,
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "account": None,
            "wxid": None,
            "nick_name": "",
            "db_dir": None,
            "ready": False,
            "keys": {"total": 0, "valid": 0, "ready": False},
            "image_key": False,
            "listener": dict(self._listener_info),
            "search": self._search_status_safe(),
        }
        try:
            db = self._get_db()
        except RpcError as e:
            base["error"] = e.message
            return base
        account = getattr(db, "account", None)
        key = ("app_status", account)
        cached = self._cache_get(key)
        if cached is not _MISS:
            cached = dict(cached)
            cached["listener"] = dict(self._listener_info)
            return cached
        ks = self._keys_status_for(db)
        nick = ""
        try:
            info = db.get_self_info() or {}
            nick = info.get("nick_name") or info.get("remark") or ""
        except Exception:
            nick = ""
        st = dict(base)
        st.update({
            "account": account,
            "wxid": getattr(db, "wxid", None),
            "nick_name": nick,
            "db_dir": getattr(db, "db_dir", None),
            "ready": bool(ks.get("ready")),
            "keys": {"total": ks.get("total", 0), "valid": ks.get("valid", 0),
                     "ready": bool(ks.get("ready"))},
            "image_key": bool(ks.get("image_key")),
        })
        self._cache_set(key, st)
        out = dict(st)
        out["listener"] = dict(self._listener_info)
        return out

    def _m_accounts_list(self, params: dict) -> dict:
        db_dir = None
        active = self.account
        try:
            db = self._get_db()
            db_dir = getattr(db, "db_dir", None)
            active = getattr(db, "account", None) or active
        except RpcError:
            pass
        key = ("accounts", db_dir)
        cached = self._cache_get(key)
        if cached is _MISS:
            items = []
            try:
                from wechatauto.db import auto_detect_db_dir, list_accounts
                if not db_dir:
                    db_dir = auto_detect_db_dir()
                raw = list_accounts(db_dir) if db_dir else []
                for it in raw or []:
                    items.append({
                        "account": it.get("account"),
                        "wxid": it.get("wxid"),
                        "path": it.get("path"),
                        "last_activity": it.get("last_activity"),
                    })
            except Exception:
                items = []
            self._cache_set(key, items)
        else:
            items = cached
        out_items = [dict(it, active=(it.get("account") == active))
                     for it in items]
        return {"items": out_items, "active": active}

    # ------------------------------------------------------------------ 会话/消息
    def _sessions(self, db, fetch_limit: int) -> List[dict]:
        key = ("sessions", getattr(db, "account", None), fetch_limit)
        cached = self._cache_get(key)
        if cached is not _MISS:
            return cached
        rows = db.get_sessions(limit=fetch_limit) or []
        self._cache_set(key, rows)
        return rows

    def _m_chats_list(self, params: dict) -> dict:
        limit = _int_param(params, "limit", 50, 1, 500)
        offset = _int_param(params, "offset", 0, 0)
        query = (params.get("query") or "").strip()
        db = self._get_db()
        if query:
            fetch_limit = min(1000, max(offset + limit + 1, 500))
        else:
            fetch_limit = min(1000, offset + limit + 1)
        sessions = self._sessions(db, fetch_limit)
        nicks = self._nick_map(db)
        items = []
        q = query.lower()
        for s in sessions:
            username = s.get("username") or ""
            name = nicks.get(username) or self._display_name(db, username)
            item = {
                "username": username,
                "name": name,
                "unread": s.get("unread", 0),
                "summary": s.get("summary") or "",
                "last_time": s.get("last_time"),
                "last_sender": s.get("last_sender") or "",
            }
            if q:
                hay = " ".join(str(item.get(k) or "") for k in
                               ("username", "name", "summary", "last_sender")).lower()
                if q not in hay:
                    continue
            items.append(item)
        page = items[offset:offset + limit]
        has_more = len(items) > offset + len(page)
        return {
            "items": page,
            "has_more": has_more,
            "next_offset": (offset + limit) if has_more else None,
        }

    def _m_messages_page(self, params: dict) -> dict:
        chat = _require_str(params, "chat")
        limit = _int_param(params, "limit", 50, 1, 500)
        offset = _int_param(params, "offset", 0, 0)
        before_seq = params.get("before_seq")
        if before_seq is not None and before_seq != "":
            before_seq = _int_param(params, "before_seq", None, 0)
        else:
            before_seq = None
        cursor = params.get("cursor")
        if isinstance(cursor, dict):
            cursor = [cursor.get("sort_seq"), cursor.get("shard"),
                      cursor.get("local_id")]
        if isinstance(cursor, (list, tuple)) and len(cursor) == 3 \
                and cursor[0] is not None and cursor[1] is not None \
                and cursor[2] is not None:
            try:
                cursor = (int(cursor[0]), str(cursor[1]), int(cursor[2]))
            except (TypeError, ValueError):
                cursor = None
        else:
            cursor = None
        types = _parse_types(params.get("types"))
        db = self._get_db()
        user = self._resolve_chat(db, chat)
        name = self._display_name(db, user, chat)

        if cursor is not None and not types \
                and callable(getattr(db, "get_messages_before", None)):
            rows = db.get_messages_before(user, before=cursor,
                                          limit=limit + 1) or []
            has_more = len(rows) > limit
            page = rows[:limit]
            next_offset = None
        elif before_seq is None and not types:
            rows = db.get_messages(user, limit=limit + 1, offset=offset) or []
            has_more = len(rows) > limit
            page = rows[:limit]
            next_offset = (offset + limit) if has_more else None
        else:
            batch_size = max(limit + 1, 100)
            cursor = offset
            matched: List[dict] = []
            consumed_after_limit: Optional[int] = None
            scanned = 0
            max_scan = max(limit * 20, 2000)
            while scanned < max_scan:
                batch = db.get_messages(user, limit=batch_size, offset=cursor) or []
                if not batch:
                    break
                scanned += len(batch)
                for i, row in enumerate(batch):
                    seq = row.get("sort_seq")
                    if before_seq is not None and seq is not None and seq >= before_seq:
                        continue
                    if types and row.get("type") not in types:
                        continue
                    matched.append(row)
                    if len(matched) == limit:
                        consumed_after_limit = cursor + i + 1
                    if len(matched) > limit:
                        break
                if len(matched) > limit:
                    break
                cursor += len(batch)
                if len(batch) < batch_size:
                    break
            has_more = len(matched) > limit
            page = matched[:limit]
            next_offset = consumed_after_limit if has_more else None

        resolve_name = self._name_resolver(db)
        items = []
        for row in page:
            m = dict(row)
            m["content"] = m.get("content") if isinstance(m.get("content"), str) \
                else (str(m.get("content")) if m.get("content") is not None else "")
            m["chat"] = user
            m["sender_name"] = resolve_name(m.get("sender_username") or "")
            items.append(m)
        next_cursor = None
        if has_more and items:
            last = items[-1]
            if last.get("sort_seq") is not None and last.get("shard") is not None \
                    and last.get("local_id") is not None:
                next_cursor = [last["sort_seq"], last["shard"], last["local_id"]]
        return {
            "chat": user,
            "name": name,
            "items": items,
            "has_more": has_more,
            "next_offset": next_offset,
            "next_cursor": next_cursor,
        }

    # ------------------------------------------------------------------ 联系人/群/标签
    def _m_message_send(self, params: dict) -> dict:
        chat = params.get("chat") or params.get("username")
        if not isinstance(chat, str) or not chat.strip():
            raise RpcError(-32602, "缺少参数: chat")
        text = params.get("text")
        if not isinstance(text, str) or not text.strip():
            raise RpcError(-32602, "缺少参数: text")
        timeout = _float_param(params, "timeout", 5.0, 1.0, 60.0)
        db = self._get_db()
        from wechatauto.sender import WeChatSender
        try:
            return WeChatSender(db, timeout=timeout).send_text(
                chat.strip(), text, dry_run=bool(params.get("dry_run")))
        except RpcError:
            raise
        except Exception as exc:
            raise RpcError(-32000, "发送失败: %s" % exc)

    def _m_message_send_file(self, params: dict) -> dict:
        return self._m_message_send_attachment(params, image=False)

    def _m_message_send_image(self, params: dict) -> dict:
        return self._m_message_send_attachment(params, image=True)

    def _m_message_send_attachment(self, params: dict, image: bool) -> dict:
        chat = params.get("chat") or params.get("username")
        if not isinstance(chat, str) or not chat.strip():
            raise RpcError(-32602, "缺少参数: chat")
        path = params.get("path")
        if not isinstance(path, str) or not path.strip():
            raise RpcError(-32602, "缺少参数: path")
        timeout = _float_param(params, "timeout", 5.0, 1.0, 60.0)
        db = self._get_db()
        from wechatauto.sender import WeChatSender
        try:
            sender = WeChatSender(db, timeout=timeout)
            fn = sender.send_image if image else sender.send_file
            return fn(chat.strip(), path, dry_run=bool(params.get("dry_run")))
        except RpcError:
            raise
        except Exception as exc:
            raise RpcError(-32000, "发送失败: %s" % exc)

    def _m_message_send_voice(self, params: dict) -> dict:
        chat = params.get("chat") or params.get("username")
        if not isinstance(chat, str) or not chat.strip():
            raise RpcError(-32602, "缺少参数: chat")
        timeout = _float_param(params, "timeout", 5.0, 1.0, 60.0)
        db = self._get_db()
        from wechatauto.sender import WeChatSender
        sender = WeChatSender(db, timeout=timeout)
        try:
            if "path" in params and params.get("path") is not None:
                path = params.get("path")
                if not isinstance(path, str) or not path.strip():
                    raise RpcError(-32602, "缺少参数: path")
                fallback = params.get("fallback", True)
                if not isinstance(fallback, bool):
                    raise RpcError(-32602, "参数 fallback 必须是布尔值")
                return sender.send_voice_file(
                    chat.strip(), path, dry_run=bool(params.get("dry_run")),
                    fallback=fallback)
            duration = _float_param(params, "duration", 3.0, 1.0, 60.0)
            return sender.send_voice(
                chat.strip(), duration=duration,
                dry_run=bool(params.get("dry_run")))
        except RpcError:
            raise
        except Exception as exc:
            raise RpcError(-32000, "发送失败: %s" % exc)

    def _m_contacts_search(self, params: dict) -> dict:
        query = params.get("query")
        if not isinstance(query, str) or not query.strip():
            return {"items": [], "has_more": False}
        query = query.strip()
        limit = _int_param(params, "limit", 50, 1, 200)
        db = self._get_db()
        raw = db.search_contact(query) or []
        items = []
        for h in raw:
            username = h.get("username") or ""
            nick = h.get("nick_name") or ""
            remark = h.get("remark") or ""
            items.append({
                "username": username,
                "nick_name": nick,
                "remark": remark,
                "name": remark or nick or username,
            })
        return {"items": items[:limit], "has_more": len(items) > limit}

    def _m_groups_list(self, params: dict) -> dict:
        limit = _int_param(params, "limit", 100, 1, 500)
        offset = _int_param(params, "offset", 0, 0)
        db = self._get_db()
        key = ("groups", getattr(db, "account", None))
        cached = self._cache_get(key)
        if cached is _MISS:
            raw = db.get_groups() or []
            cached = [{
                "username": g.get("username"),
                "name": g.get("name") or g.get("username"),
                "owner": g.get("owner"),
                "member_count": g.get("member_count",
                                       len(g.get("members") or [])),
            } for g in raw]
            self._cache_set(key, cached)
        page = cached[offset:offset + limit]
        has_more = len(cached) > offset + len(page)
        return {
            "items": page,
            "has_more": has_more,
            "next_offset": (offset + limit) if has_more else None,
        }

    def _m_groups_members(self, params: dict) -> dict:
        chatroom = _require_str(params, "chatroom")
        limit = _int_param(params, "limit", 500, 1, 1000)
        offset = _int_param(params, "offset", 0, 0)
        db = self._get_db()
        if not chatroom.endswith("@chatroom"):
            resolved = self._resolve_chat(db, chatroom)
            chatroom = resolved
        raw = db.get_group_members(chatroom) or []
        total = len(raw)
        page = raw[offset:offset + limit]
        has_more = offset + len(page) < total
        items = [{
            "username": m.get("username"),
            "nick_name": m.get("nick_name") or "",
            "remark": m.get("remark") or "",
            "is_owner": bool(m.get("is_owner")),
        } for m in page]
        return {
            "chatroom": chatroom,
            "items": items,
            "total": total,
            "has_more": has_more,
            "next_offset": (offset + limit) if has_more else None,
        }

    def _m_labels_list(self, params: dict) -> dict:
        db = self._get_db()
        key = ("labels", getattr(db, "account", None))
        cached = self._cache_get(key)
        if cached is _MISS:
            raw = db.list_labels() or []
            cached = [{
                "label_id": x.get("label_id"),
                "name": x.get("name"),
                "sort_order": x.get("sort_order"),
            } for x in raw]
            self._cache_set(key, cached)
        return {"items": cached}

    # ------------------------------------------------------------------ 媒体
    def _m_media_status(self, params: dict) -> dict:
        chat = _require_str(params, "chat")
        kind = (params.get("kind") or "image").strip().lower()
        db = self._get_db()
        user = self._resolve_chat(db, chat)
        md = _new_media_downloader(db, save_dir=self.media_dir)
        local_id = params.get("local_id")
        if local_id is None or local_id == "":
            limit = _int_param(params, "limit", 300, 1, 1000)
            if kind == "voice":
                items = md.list_voice_status(user, limit=limit) or []
            else:
                kind = "image"
                items = md.list_image_status(user, limit=limit) or []
            return {"chat": user, "kind": kind, "items": items}
        lid = _int_param(params, "local_id", None, 0)
        if kind == "voice":
            st = md.voice_status(user, lid) or {}
            return dict({"chat": user, "kind": "voice"}, **st)
        shard = params.get("shard") or None
        st = md.image_status(user, lid, shard=shard) or {}
        return dict({"chat": user, "kind": "image"}, **st)

    def _m_media_fetch(self, params: dict) -> dict:
        chat = _require_str(params, "chat")
        lid = _int_param(params, "local_id", None, 0)
        kind = (params.get("kind") or "media").strip().lower()
        if kind not in ("image", "voice", "video", "file", "forward", "media"):
            raise RpcError(-32602, "不支持的媒体类型: %s" % kind)
        shard = params.get("shard") or None
        tier = params.get("tier") or None
        if tier is not None and tier not in ("original", "full", "best", "mid", "thumb"):
            raise RpcError(-32602, "不支持的图片档位: %s" % tier)
        to_wav = bool(params.get("to_wav"))
        save_dir = params.get("save_dir")
        if not isinstance(save_dir, str) or not save_dir.strip():
            save_dir = self.media_dir
        save_dir = os.path.expanduser(save_dir)
        try:
            os.makedirs(save_dir, exist_ok=True)
        except OSError as e:
            raise RpcError(-32000, "无法创建保存目录: %s" % e)

        settings = self._load_settings()
        silk = settings.get("silkdec_path")
        if isinstance(silk, str) and silk.strip():
            os.environ["WECHATAUTO_SILKDEC"] = silk.strip()

        db = self._get_db()
        user = self._resolve_chat(db, chat)
        md = _new_media_downloader(db, save_dir=save_dir)
        path = None
        manifest = None
        reason = None
        try:
            if kind == "image":
                path = md.download_image(user, lid, save_dir=save_dir,
                                         tier=tier, shard=shard)
            elif kind == "voice":
                path = md.download_voice(user, lid, save_dir=save_dir,
                                         shard=shard, to_wav=to_wav)
            elif kind == "video":
                path = md.download_video(user, lid, save_dir=save_dir, shard=shard)
            elif kind == "file":
                path = md.download_file(user, lid, save_dir=save_dir, shard=shard)
            elif kind == "forward":
                manifest = md.download_forward_files(user, lid, save_dir=save_dir,
                                                     shard=shard)
            else:
                path = md.download_media(user, lid, save_dir=save_dir)
        except Exception as e:
            if type(e).__name__ == "ImageKeyUnavailable":
                reason = "image_key_unavailable"
            else:
                raise RpcError(-32000, "媒体读取失败: %s: %s"
                               % (type(e).__name__, e))
        found = bool(path) or (kind == "forward" and manifest is not None)
        if not found and reason is None:
            reason = "not_found"
        out = {
            "chat": user,
            "local_id": lid,
            "kind": kind,
            "found": found,
            "path": path,
            "reason": reason,
        }
        if kind == "forward":
            out["manifest"] = manifest
        return out

    # ------------------------------------------------------------------ 朋友圈
    def _m_moments_page(self, params: dict) -> dict:
        limit = _int_param(params, "limit", 20, 1, 200)
        offset = _int_param(params, "offset", 0, 0)
        mine = bool(params.get("mine"))
        db = self._get_db()
        mo = _new_moment_db(db)
        kwargs = {"limit": limit + 1, "offset": offset}
        if mine:
            kwargs["username"] = getattr(db, "wxid", "")
        feeds = mo.get_moments(**kwargs) or []
        has_more = len(feeds) > limit
        items = feeds[:limit]
        return {
            "items": items,
            "has_more": has_more,
            "next_offset": (offset + limit) if has_more else None,
            "mine": mine,
        }

    def _m_moments_post(self, params: dict) -> dict:
        text = params.get("text", "")
        if text is None:
            text = ""
        if not isinstance(text, str):
            raise RpcError(-32602, "参数 text 必须是字符串")
        images = params.get("images", [])
        if images is None:
            images = []
        if not isinstance(images, list) or not all(isinstance(p, str) for p in images):
            raise RpcError(-32602, "参数 images 必须是图片路径数组")
        timeout = _float_param(params, "timeout", 5.0, 1.0, 60.0)
        db = self._get_db()
        from wechatauto.sender import WeChatSender
        try:
            return WeChatSender(db, timeout=timeout).post_moment(
                text, images=images, dry_run=bool(params.get("dry_run")))
        except RpcError:
            raise
        except Exception as exc:
            raise RpcError(-32000, "发送失败: %s" % exc)

    def _m_moments_interactions(self, params: dict) -> dict:
        limit = _int_param(params, "limit", 50, 1, 200)
        offset = _int_param(params, "offset", 0, 0)
        db = self._get_db()
        mo = _new_moment_db(db)
        rows = mo.get_interactions(limit=limit + 1, offset=offset) or []
        has_more = len(rows) > limit
        return {
            "items": rows[:limit],
            "has_more": has_more,
            "next_offset": (offset + limit) if has_more else None,
        }

    # ------------------------------------------------------------------ 搜索索引
    def _get_search_index(self):
        with self._search_lock:
            if self._search_index is not None:
                return self._search_index
        try:
            db = self._get_db()
            idx = _new_search_index(db)
        except Exception as e:
            self._search_error = "%s: %s" % (type(e).__name__, e)
            return None
        with self._search_lock:
            if self._search_index is None:
                self._search_index = idx
                self._search_error = None
            else:
                try:
                    idx.close()
                except Exception:
                    pass
            return self._search_index

    def _search_unavailable(self, reason: Optional[str] = None) -> dict:
        return {
            "available": False,
            "ready": False,
            "indexed": 0,
            "count": 0,
            "reason": reason or self._search_error or "search_index 不可用",
        }

    def _safe_search_status(self, idx) -> dict:
        try:
            st = idx.status()
            if isinstance(st, dict):
                st = dict(st)
                st.setdefault("available", True)
                if "indexed" not in st:
                    st["indexed"] = int(st.get("count") or 0)
                if "count" not in st:
                    st["count"] = int(st.get("indexed") or 0)
                return st
            return {"available": True, "status": st}
        except Exception as e:
            return {"available": True, "error": "%s: %s" % (type(e).__name__, e)}

    def _search_status_safe(self) -> dict:
        idx = self._get_search_index()
        if idx is None:
            return self._search_unavailable()
        return self._safe_search_status(idx)

    def _contact_search_items(self, db, query: str, limit: int) -> List[dict]:
        try:
            raw = db.search_contact(query) or []
        except Exception:
            raw = []
        out = []
        for h in raw[:limit]:
            username = h.get("username") or ""
            nick = h.get("nick_name") or ""
            remark = h.get("remark") or ""
            out.append({
                "kind": "contact",
                "username": username,
                "nick_name": nick,
                "remark": remark,
                "name": remark or nick or username,
            })
        return out

    def _m_search_query(self, params: dict) -> dict:
        query = params.get("query")
        if not isinstance(query, str) or not query.strip():
            raise RpcError(-32602, "缺少参数: query")
        query = query.strip()
        limit = _int_param(params, "limit", 50, 1, 500)
        kind = (params.get("kind") or "messages").strip().lower()
        if kind not in ("messages", "contacts", "all"):
            raise RpcError(-32602, "不支持的搜索类型: %s" % kind)
        idx = self._get_search_index()
        if idx is None:
            return {"items": [], "available": False, "kind": kind,
                    "index": self._search_unavailable()}
        if kind == "contacts":
            db = self._get_db()
            items = self._contact_search_items(db, query, limit)
        else:
            try:
                res = idx.search(query, limit=limit)
            except TypeError:
                res = idx.search(query, limit)
            except Exception as e:
                raise RpcError(-32000, "搜索失败: %s: %s" % (type(e).__name__, e))
            items = list(res) if isinstance(res, (list, tuple)) else []
            if kind == "all":
                db = self._get_db()
                items = items + self._contact_search_items(db, query, limit)
        return {
            "items": items[:limit],
            "available": True,
            "kind": kind,
            "index": self._safe_search_status(idx),
        }

    def _m_search_status(self, params: dict) -> dict:
        idx = self._get_search_index()
        if idx is None:
            return self._search_unavailable()
        return self._safe_search_status(idx)

    def _m_search_rebuild(self, params: dict) -> dict:
        idx = self._get_search_index()
        if idx is None:
            return {"ok": False, "available": False,
                    "index": self._search_unavailable()}
        try:
            db = self._get_db()
            try:
                result = idx.rebuild(db=db)
            except TypeError:
                result = idx.rebuild()
        except RpcError:
            raise
        except Exception as e:
            raise RpcError(-32000, "重建索引失败: %s: %s" % (type(e).__name__, e))
        return {
            "ok": True,
            "available": True,
            "result": result,
            "index": self._safe_search_status(idx),
        }

    # ------------------------------------------------------------------ 导出
    def _m_export_run(self, params: dict) -> dict:
        chat = _require_str(params, "chat")
        limit = _int_param(params, "limit", 500, 1, 5000)
        types = _parse_types(params.get("types"))
        fmt = (params.get("format") or "text").strip().lower()
        if fmt not in ("text", "json"):
            raise RpcError(-32602, "不支持的导出格式: %s" % fmt)
        db = self._get_db()
        user = self._resolve_chat(db, chat)
        display = self._display_name(db, user, chat)

        fetch_limit = limit if not types else min(max(limit * 5, limit), 5000)
        rows = db.get_messages(user, limit=fetch_limit, offset=0) or []
        if types:
            rows = [r for r in rows if r.get("type") in types][:limit]
        rows = list(reversed(rows))

        out = params.get("out")
        if not isinstance(out, str) or not out.strip():
            ext = "json" if fmt == "json" else "txt"
            safe_name = "".join(c if c not in '/\\:*?"<>|' else "_"
                                for c in (display or user)) or "export"
            out = os.path.join(
                APP_SUPPORT_DIR, "exports",
                "%s_%s.%s" % (safe_name, time.strftime("%Y%m%d_%H%M%S"), ext))
        out = os.path.expanduser(out.strip())
        if out.endswith(os.sep) or os.path.isdir(out):
            ext = "json" if fmt == "json" else "txt"
            out = os.path.join(out, "export_%s.%s"
                               % (time.strftime("%Y%m%d_%H%M%S"), ext))
        parent = os.path.dirname(os.path.abspath(out))
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as e:
            raise RpcError(-32000, "无法创建导出目录: %s" % e)

        total = len(rows)
        self._notify("export.progress",
                     {"chat": user, "path": out, "done": 0, "total": total})
        try:
            if fmt == "json":
                payload = {
                    "chat": user,
                    "name": display,
                    "count": total,
                    "messages": rows,
                }
                with open(out, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=1,
                              default=_json_default)
                self._notify("export.progress",
                             {"chat": user, "path": out, "done": total,
                              "total": total})
            else:
                try:
                    from wechatauto.cli import _fmt_line as fmt_line
                except Exception:
                    fmt_line = None
                step = max(1, total // 10)
                with open(out, "w", encoding="utf-8", newline="\n") as f:
                    for i, m in enumerate(rows, 1):
                        if fmt_line is not None:
                            line = fmt_line(m)
                        else:
                            line = "%s %s" % (
                                m.get("create_time"),
                                (m.get("content") or "").replace("\n", " "))
                        f.write(line + "\n")
                        if i == total or i % step == 0:
                            self._notify("export.progress",
                                         {"chat": user, "path": out,
                                          "done": i, "total": total})
        except OSError as e:
            raise RpcError(-32000, "写入导出文件失败: %s" % e)
        return {"path": os.path.abspath(out), "count": total,
                "chat": user, "format": fmt}

    # ------------------------------------------------------------------ 监听
    def _normalize_event_message(self, msg: dict, fallback_chat: str = "") -> dict:
        m = dict(msg) if isinstance(msg, dict) else {"content": str(msg)}
        username = m.get("username") or m.get("chat") or fallback_chat or ""
        m["username"] = username
        m["chat"] = username
        if not isinstance(m.get("content"), str) and m.get("content") is not None:
            m["content"] = str(m.get("content"))
        return m

    def _listener_status_data(self) -> dict:
        with self._listener_lock:
            return dict(self._listener_info)

    def _stop_listener(self, emit: bool = True) -> dict:
        with self._listener_lock:
            lst = self._listener
            old = dict(self._listener_info)
            self._listener = None
            self._listener_info = {
                "running": False,
                "chats": [],
                "all": False,
                "interval": old.get("interval", 1.0),
            }
        if lst is not None:
            try:
                lst.stop()
            except Exception as e:
                _log_err("listener stop error: %s: %s" % (type(e).__name__, e))
        info = self._listener_status_data()
        if emit and lst is not None:
            self._notify("listener.status", info)
        return old

    def _m_listener_start(self, params: dict) -> dict:
        all_chats = bool(params.get("all"))
        chat = params.get("chat")
        if not all_chats and (not isinstance(chat, str) or not chat.strip()):
            raise RpcError(-32602, "listener.start 需要 chat 或 all=true")
        interval = _float_param(params, "interval", 1.0, 0.05, 60.0)
        # 先停旧监听，避免重复推送。
        self._stop_listener(emit=True)
        db = self._get_db()
        user = None if all_chats else self._resolve_chat(db, chat.strip())
        try:
            lst = self._listener_factory(db, interval)
        except Exception as e:
            raise RpcError(-32000, "无法创建监听器: %s: %s"
                           % (type(e).__name__, e))

        resolve_name = self._name_resolver(db)

        def on_msg(msg, _listener):
            try:
                data = self._normalize_event_message(msg, user or "")
                if not data.get("sender_name"):
                    data["sender_name"] = resolve_name(
                        data.get("sender_username") or "")
                self._notify("message.new", data)
            except Exception as e:
                _log_err("listener notify error: %s: %s" % (type(e).__name__, e))

        try:
            if all_chats:
                lst.add_all(on_msg)
            else:
                lst.add_listener(user, on_msg)
            lst.start()
        except Exception as e:
            try:
                lst.stop()
            except Exception:
                pass
            raise RpcError(-32000, "启动监听失败: %s: %s"
                           % (type(e).__name__, e))
        info = {
            "running": True,
            "chats": [] if all_chats else [user],
            "all": all_chats,
            "interval": interval,
        }
        with self._listener_lock:
            self._listener = lst
            self._listener_info = dict(info)
        self._notify("listener.status", dict(info))
        return info

    def _m_listener_stop(self, params: dict) -> dict:
        old = self._stop_listener(emit=True)
        info = self._listener_status_data()
        if not info.get("interval") and old.get("interval"):
            info["interval"] = old["interval"]
        return info

    # ------------------------------------------------------------------ 密钥提取
    def _pump_stream(self, stream, name: str) -> None:
        try:
            for raw in iter(stream.readline, ""):
                line = raw.rstrip("\r\n")
                data = {"stream": name, "line": line}
                if line.startswith("{"):
                    try:
                        parsed = json.loads(line)
                        if isinstance(parsed, dict):
                            data["event"] = parsed
                    except Exception:
                        pass
                self._notify("keys.progress", data)
        except Exception as e:
            _log_err("keys pump error: %s: %s" % (type(e).__name__, e))
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _m_keys_extract(self, params: dict) -> dict:
        if params.get("confirm") is not True:
            raise RpcError(-32602, "keys.extract 需要 params.confirm=true")
        account = params.get("account") or self.account
        if not account:
            try:
                account = getattr(self._get_db(), "account", None)
            except RpcError:
                account = None
        if sys.platform == "win32":
            # Windows 在创建 WeChatDB 时自动从 Weixin.exe 进程内存只读提取，
            # 不需要退出微信；这里刷新实例后返回最新状态。
            self._stop_listener(emit=True)
            self._reset_db()
            try:
                status = self._keys_status_for(self._get_db())
                ok = bool(status.get("ready"))
            except RpcError as e:
                status = {
                    "account": account,
                    "total": 0, "valid": 0, "ready": False,
                    "missing": [], "image_key": False,
                    "error": e.message,
                }
                ok = False
            return {"ok": ok, "returncode": 0 if ok else 1,
                    "status": status}
        cmd = [self.python, "-m", "wechatauto.macos_keys"]
        if account:
            cmd += ["--account", str(account)]
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        old_pp = env.get("PYTHONPATH")
        env["PYTHONPATH"] = root + (os.pathsep + old_pp if old_pp else "")
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                bufsize=1, env=env)
        except OSError as e:
            raise RpcError(-32000, "无法启动密钥提取: %s" % e)

        threads = [
            threading.Thread(target=self._pump_stream,
                             args=(proc.stdout, "stdout"), daemon=True),
            threading.Thread(target=self._pump_stream,
                             args=(proc.stderr, "stderr"), daemon=True),
        ]
        for t in threads:
            t.start()
        rc = proc.wait()
        for t in threads:
            t.join(timeout=10)

        # 提取完成后刷新 DB 实例与缓存；旧监听器基于旧 DB，停掉。
        self._stop_listener(emit=True)
        self._reset_db()
        try:
            status = self._keys_status_for(self._get_db())
        except RpcError as e:
            status = {
                "account": account,
                "total": 0, "valid": 0, "ready": False,
                "missing": [], "image_key": False,
                "error": e.message,
            }
        return {"ok": rc == 0, "returncode": rc, "status": status}

    # ------------------------------------------------------------------ 设置
    def _m_settings_get(self, params: dict) -> dict:
        return {"settings": self._load_settings(), "path": self.settings_path}

    def _m_settings_set(self, params: dict) -> dict:
        key = params.get("key")
        if not isinstance(key, str) or key not in ALLOWED_SETTINGS:
            raise RpcError(-32602, "未知设置项: %r" % (key,))
        value = params.get("value")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise RpcError(-32602, "设置项 %s 必须是字符串" % key)
        with self._settings_lock:
            data = _read_settings_file(self.settings_path)
            data[key] = value
            try:
                _write_settings_file(self.settings_path, data)
            except OSError as e:
                raise RpcError(-32000, "写入设置失败: %s" % e)
        self._apply_settings_env(data)
        return {"settings": data, "key": key, "value": value,
                "path": self.settings_path}

    # ------------------------------------------------------------------ 分发
    def _execute(self, req: dict) -> Optional[dict]:
        id_present = "id" in req
        req_id = req.get("id")
        method = req.get("method")
        if req.get("jsonrpc") != "2.0" or not isinstance(method, str):
            if not id_present:
                return None
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32600, "message": "Invalid Request"}}
        params = req.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if not id_present:
                return None
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32602, "message": "params 必须是对象"}}
        attr = self._METHODS.get(method)
        if attr is None:
            if not id_present:
                return None
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32601,
                              "message": "Method not found: %s" % method}}
        try:
            result = getattr(self, attr)(params)
            if not id_present:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except RpcError as e:
            if not id_present:
                _log_err("notification %s failed: %s" % (method, e.message))
                return None
            err = {"code": e.code, "message": e.message}
            if e.data is not None:
                err["data"] = e.data
            return {"jsonrpc": "2.0", "id": req_id, "error": err}
        except Exception as e:
            _log_err("method %s error:\n%s" % (method, traceback.format_exc()))
            if not id_present:
                return None
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32000,
                              "message": "%s: %s" % (type(e).__name__, e)}}

    def _on_future_done(self, fut: concurrent.futures.Future) -> None:
        with self._pending_lock:
            self._pending.discard(fut)
        try:
            resp = fut.result()
        except Exception:
            _log_err("worker error:\n%s" % traceback.format_exc())
            return
        if resp is not None:
            self._write_obj(resp)

    def _submit_request(self, req: dict) -> None:
        method = req.get("method")
        pool = self._slow_pool if method in _SLOW_METHODS else self._fast_pool
        fut = pool.submit(self._execute, req)
        with self._pending_lock:
            self._pending.add(fut)
        fut.add_done_callback(self._on_future_done)

    def _run_batch(self, items: list) -> None:
        responses = []
        for item in items:
            if not isinstance(item, dict):
                responses.append({
                    "jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                })
                continue
            resp = self._execute(item)
            if resp is not None:
                responses.append(resp)
        if responses:
            self._write_obj(responses)

    def _handle_line(self, line: str) -> None:
        try:
            data = json.loads(line)
        except Exception as e:
            self._write_error(None, -32700, "Parse error: %s" % e)
            return
        if isinstance(data, list):
            if not data:
                self._write_error(None, -32600, "Invalid Request")
                return
            fut = self._fast_pool.submit(self._run_batch, data)
            with self._pending_lock:
                self._pending.add(fut)
            fut.add_done_callback(self._on_future_done)
            return
        if not isinstance(data, dict):
            self._write_error(None, -32600, "Invalid Request")
            return
        self._submit_request(data)

    def _shutdown(self) -> None:
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
        try:
            self._fast_pool.shutdown(wait=True)
            self._slow_pool.shutdown(wait=True)
        except Exception:
            pass
        with self._pending_lock:
            pending = list(self._pending)
        for fut in pending:
            try:
                fut.result(timeout=5)
            except Exception:
                pass
        self._stop_listener(emit=False)
        with self._search_lock:
            idx = self._search_index
            self._search_index = None
        if idx is not None:
            try:
                idx.close()
            except Exception:
                pass

    def serve(self) -> int:
        """读取 stdin 直到 EOF，处理完在途请求后返回。"""
        inp = self._stdin if self._stdin is not None else sys.stdin
        try:
            if self._stdin is None and hasattr(inp, "reconfigure"):
                inp.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        try:
            while True:
                line = inp.readline()
                if line == "" or line is None:
                    break
                if not isinstance(line, str):
                    line = line.decode("utf-8", "replace")
                if not line.strip():
                    continue
                self._handle_line(line)
        except KeyboardInterrupt:
            pass
        except Exception:
            _log_err("serve loop error:\n%s" % traceback.format_exc())
        finally:
            self._shutdown()
        return 0


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def serve(account: Optional[str] = None, workers: int = 4,
          python: Optional[str] = None, stream=None, stdin=None) -> int:
    """启动 sidecar：协议写 stdout，其余输出全部导向 stderr。"""
    if stream is None:
        # 必须在改 sys.stdout 之前复制 fd 1：logger 模块替换过 sys.stdout，
        # 旧 wrapper 被回收时可能连带关闭共享缓冲，dup 出来的 fd 不受影响。
        try:
            fd = os.dup(1)
            stream = os.fdopen(fd, "w", encoding="utf-8", errors="replace")
        except Exception:
            stream = sys.stdout
        try:
            sys.stdout = sys.stderr
        except Exception:
            pass
    # 禁用文件日志，避免在 cwd 生成 wechatauto_logs。
    try:
        from wechatauto.param import WxParam
        WxParam.ENABLE_FILE_LOGGER = False
    except Exception:
        pass
    try:
        root = logging.getLogger()
        for h in list(root.handlers):
            if isinstance(h, logging.StreamHandler) and \
                    getattr(h, "stream", None) is sys.__stdout__:
                h.setStream(sys.stderr)
    except Exception:
        pass
    server = RpcServer(account=account, workers=workers, python=python,
                       stream=stream, stdin=stdin)
    return server.serve()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m wechatauto.rpc",
        description="wechatauto JSON-RPC 2.0 stdio sidecar")
    ap.add_argument("--account", default=None)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--python", default=None)
    args = ap.parse_args(argv)
    return serve(account=args.account, workers=args.workers,
                 python=args.python)


if __name__ == "__main__":
    raise SystemExit(main())
