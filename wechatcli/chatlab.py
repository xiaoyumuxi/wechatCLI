# -*- coding: utf-8 -*-
"""ChatLab 推送导入：把微信本地聊天记录全量/增量同步到 ChatLab。

ChatLab 桌面端开启「设置 → ChatLab API」后，会在本机监听 HTTP 端口并把
API Token 写到 ``~/.chatlab/settings/api-server.json``。本模块直接把微信
本地库里的消息按 ChatLab Format 0.0.2 通过 ``/api/v1/imports/:sessionId``
推送过去：首次自动创建会话，后续按 ``platformMessageId`` 去重追加。

游标保存在 ``~/Library/Application Support/wechatcli/chatlab_sync.json``，
记录每个会话已提交到哪个 ``sort_seq``。每次只推送 ``sort_seq`` 大于游标的
消息，并且只在同一 ``sort_seq`` 的消息组完整提交后才推进游标，所以中断后
重跑不会漏消息。
"""
from __future__ import annotations

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
import hashlib
import heapq
import html
import json
import os
import plistlib
import re
import shlex
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from wechatcli.platform_paths import app_support_dir

CHATLAB_FORMAT_VERSION = "0.0.2"
STATE_VERSION = 2
DEFAULT_PORT = 3110
DEFAULT_BATCH_SIZE = 5000
MAX_BODY_BYTES = 20 * 1024 * 1024
CHATLAB_CONFIG = os.path.expanduser("~/.chatlab/settings/api-server.json")
STATE_DIR = app_support_dir("wechatcli")
STATE_PATH = os.path.join(STATE_DIR, "chatlab_sync.json")
LAUNCH_LABEL = "com.wechatcli.chatlab-sync"
LAUNCH_PLIST = os.path.expanduser(
    "~/Library/LaunchAgents/%s.plist" % LAUNCH_LABEL)
# macOS 的 LaunchAgent 直接跑 Python 没有「完全磁盘访问权限」，读不了微信容器；
# 用已获授权的 Ghostty 跑一次性隐藏窗口命令，子进程继承 Ghostty 的权限。
GHOSTTY_APP = "/Applications/Ghostty.app"
RUNNER_PATH = os.path.expanduser("~/.local/bin/wechatcli-chatlab-sync")
SYNC_LOG_PATH = os.path.expanduser("~/Library/Logs/wechatcli-chatlab-sync.log")


class ChatLabError(RuntimeError):
    """ChatLab API 调用失败。``code`` 为服务端错误码（若有）。"""

    def __init__(self, message: str, code: str = "", status: int = 0,
                 retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable


class ChatLabUnavailable(ChatLabError):
    """连不上 ChatLab 本地 API（未启动或未开启 API 服务）。"""


# ---------------------------------------------------------------------------
# 纯逻辑：消息类型/内容映射
# ---------------------------------------------------------------------------
_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
_TAG = re.compile(r"<[^>]+>")
_PREFIX = re.compile(r"^([A-Za-z0-9_@.\-]{3,64}):\r?\n")

# 这些 appmsg 类型在 ChatLab 里统一归为 SHARE(24)，正文取 title/des。
_SHARE_TYPES = {
    1, 3, 4, 7, 15, 17, 24, 33, 36, 50, 51, 53, 63, 68, 76, 82, 87, 92,
    101, 124,
}


def _xml_val(text: str, tag: str) -> str:
    m = re.search(r"<%s(?:\s[^>]*)?>(.*?)</%s>" % (tag, tag), text or "", re.S)
    if not m:
        return ""
    value = _CDATA.sub(r"\1", m.group(1))
    value = _TAG.sub(" ", value)
    return html.unescape(value).strip()


def _attr(text: str, name: str) -> str:
    m = re.search(r"\b%s\s*=\s*\"([^\"]*)\"" % re.escape(name), text or "")
    return html.unescape(m.group(1)).strip() if m else ""


def _clean(text: str) -> str:
    return _CDATA.sub(r"\1", text or "").replace("\r\n", "\n").strip()


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", _clean(text)).strip()


def _join_title_des(title: str, des: str, sep: str = " ") -> str:
    title = _one_line(title)
    des = _one_line(des)
    if title and des and des != title:
        return title + sep + des
    return title or des


def _app_fields(text: str) -> Dict[str, str]:
    return {
        "type": _xml_val(text, "type"),
        "title": _xml_val(text, "title"),
        "des": _xml_val(text, "des"),
        "nickname": "",
        "svrid": "",
        "msg": "",
    }


def _refer_svrid(text: str) -> str:
    m = re.search(r"<refermsg>(.*?)</refermsg>", text or "", re.S)
    return _xml_val(m.group(1), "svrid") if m else ""


def _strip_group_prefix(text: str, sender_username: str) -> str:
    if not text:
        return text
    if sender_username:
        prefix = sender_username + ":\n"
        if text.startswith(prefix):
            return text[len(prefix):]
        prefix = sender_username + ":\r\n"
        if text.startswith(prefix):
            return text[len(prefix):]
    # 群成员已退群/发送者编号解析不到时，内容里仍可能带 ``wxid_xxx:\n`` 前缀。
    m = _PREFIX.match(text)
    if m and (m.group(1).startswith("wxid_") or "@" in m.group(1)):
        return text[m.end():]
    return text


def _strip_plain_xml(text: str) -> str:
    value = _CDATA.sub(r"\1", text or "")
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
    value = _TAG.sub("", value)
    return html.unescape(value)


def _system_content(text: str) -> str:
    if "revokemsg" in (text or ""):
        return _one_line(_xml_val(text, "content") or _strip_plain_xml(text))
    return _one_line(_strip_plain_xml(text))


def classify_message(local_type: int, content: str,
                     is_group: bool = False,
                     sender_username: str = "") -> Tuple[int, Optional[str], str]:
    """微信消息 → ``(ChatLab type, content, replyToMessageId)``。"""
    local_type = int(local_type or 0)
    text = content or ""
    if is_group:
        text = _strip_group_prefix(text, sender_username)
    base = local_type & 0xFFFFFFFF
    encoded_sub = local_type >> 32

    if local_type == 1:
        value = text.strip("\x00")
        return 0, (value if value.strip() else None), ""
    if local_type == 3:
        return 1, None, ""
    if local_type == 34:
        return 2, None, ""
    if local_type == 43:
        return 3, None, ""
    if local_type in (47, 11000) or base == 11000:
        return 5, None, ""
    if local_type == 42 or local_type == 66:
        name = _attr(text, "nickname")
        return 27, (name or None), ""
    if local_type == 48:
        label = _attr(text, "label") or _attr(text, "poiname")
        return 8, (label or None), ""
    if local_type == 50:
        msg = _xml_val(text, "msg") or _one_line(_strip_plain_xml(text))
        return 23, (msg or None), ""
    if local_type == 10000:
        if "revokemsg" in text:
            return 81, (_system_content(text) or None), ""
        return 80, (_system_content(text) or None), ""

    if base == 49:
        fields = _app_fields(text)
        try:
            app_type = int(fields["type"])
        except (TypeError, ValueError):
            app_type = int(encoded_sub or 0)
        title = fields["title"]
        des = fields["des"]
        if app_type in (6, 74):
            return 4, (_one_line(title) or "文件"), ""
        if app_type == 8:
            return 5, None, ""
        if app_type == 5:
            return 7, (_one_line(title) or _one_line(des) or None), ""
        if app_type == 2001:
            return 20, (_join_title_des(title or "微信红包", des) or "微信红包"), ""
        if app_type == 2000:
            return 21, (_join_title_des(title or "微信转账", des) or "微信转账"), ""
        if app_type == 62:
            return 22, (_one_line(title) or _one_line(des) or None), ""
        if app_type == 57:
            body = _clean(title) or _clean(des)
            return 25, (body or None), _refer_svrid(text)
        if app_type == 19:
            body = _clean(title)
            d = _clean(des)
            if d:
                body = (body + "\n" + d) if body else d
            return 26, (body or None), ""
        unsupported = "不支持展示" in title or "不支持查看" in title
        if app_type in _SHARE_TYPES and not unsupported:
            body = _join_title_des(title, des, " - ")
            return 24, (body or None), ""
        body = _one_line(title) or _one_line(des)
        return 99, (body or None), ""

    # 未知/暂未支持的本地类型：尽量从 XML 里抽可读摘要，保留为 OTHER。
    body = _one_line(text)
    if text.lstrip().startswith("<"):
        fields = _app_fields(text)
        body = _one_line(fields["title"]) or _one_line(fields["des"]) \
            or _one_line(_strip_plain_xml(text))
    return 99, (body or None), ""


def to_chatlab_message(local_type: int, content: str, sender: str,
                       account_name: str, timestamp: int,
                       server_id=None, local_id=0,
                       is_group: bool = False) -> dict:
    """把一条微信消息转成 ChatLab Format 消息对象。"""
    chat_type, body, reply_id = classify_message(
        local_type, content, is_group=is_group,
        sender_username=sender if is_group else "")
    if server_id not in (None, "", 0, "0"):
        platform_id = str(server_id)
    else:
        platform_id = "local:%d:%s" % (int(timestamp), local_id)
    msg = {
        "sender": sender,
        "accountName": account_name or sender,
        "timestamp": int(timestamp),
        "type": int(chat_type),
        "content": body,
        "platformMessageId": platform_id,
    }
    if reply_id:
        msg["replyToMessageId"] = str(reply_id)
    return msg


# ---------------------------------------------------------------------------
# ChatLab API 客户端
# ---------------------------------------------------------------------------
def load_api_config(config_path: Optional[str] = None) -> dict:
    """读取 ChatLab API 配置（token/port），环境变量优先。"""
    path = config_path or os.environ.get("CHATLAB_CONFIG") or CHATLAB_CONFIG
    cfg = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    token = os.environ.get("CHATLAB_API_TOKEN") or cfg.get("token") or ""
    port = int(cfg.get("port") or DEFAULT_PORT)
    base = os.environ.get("CHATLAB_API_URL") or ("http://127.0.0.1:%d" % port)
    return {
        "token": token,
        "port": port,
        "base_url": base.rstrip("/"),
        "enabled": cfg.get("enabled", bool(token)),
        "config_path": path,
    }


class ChatLabClient:
    """ChatLab 本地 REST API（Push 导入协议 v1）最小客户端。"""

    def __init__(self, token: str, base_url: str = "http://127.0.0.1:3110",
                 timeout: float = 120.0, transport: Optional[Callable] = None,
                 retry_delays: Tuple[float, ...] = (5.0, 15.0, 45.0)):
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._transport = transport or self._urllib_transport
        self.retry_delays = retry_delays

    def _urllib_transport(self, method, url, headers, body, timeout):
        req = urllib.request.Request(url, data=body, method=method,
                                     headers=headers)
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        try:
            if host in ("127.0.0.1", "localhost", "::1"):
                # 本机 ChatLab API 不走系统代理：macOS 的 HTTP 代理会把
                # 127.0.0.1 请求转给代理，返回 HTTP 405。
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}))
                resp_cm = opener.open(req, timeout=timeout)
            else:
                resp_cm = urllib.request.urlopen(req, timeout=timeout)
            with resp_cm as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except urllib.error.URLError as exc:
            raise ChatLabUnavailable(str(exc.reason)) from exc

    def _request_once(self, method, path, payload=None, idem_key=None):
        url = self.base_url + path
        headers = {"Authorization": "Bearer " + self.token,
                   "Accept": "application/json"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")
        if idem_key:
            headers["Idempotency-Key"] = idem_key
        try:
            status, raw = self._transport(method, url, headers, body,
                                         self.timeout)
        except ChatLabUnavailable:
            raise
        except Exception as exc:  # 网络中断等
            raise ChatLabUnavailable(str(exc)) from exc
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {}
        if 200 <= status < 300 and data.get("success"):
            return data.get("data")
        err = data.get("error") if isinstance(data, dict) else None
        code = (err or {}).get("code") if isinstance(err, dict) else ""
        message = (err or {}).get("message") if isinstance(err, dict) else ""
        message = message or text[:200] or ("HTTP %d" % status)
        retryable = (status in (429, 500, 502, 503, 504)
                     or code in ("IMPORT_IN_PROGRESS", "IDEMPOTENCY_PENDING"))
        raise ChatLabError(message, code=code, status=status,
                           retryable=retryable)

    def _request(self, method, path, payload=None, idem_key=None,
                 retries: int = 0):
        delays = self.retry_delays[:retries]
        last = None
        for attempt in range(retries + 1):
            try:
                return self._request_once(method, path, payload, idem_key)
            except ChatLabError as exc:
                last = exc
                if attempt >= retries or not (exc.retryable or
                                              isinstance(exc, ChatLabUnavailable)):
                    raise
                time.sleep(delays[attempt] if attempt < len(delays)
                           else delays[-1])
        raise last  # pragma: no cover

    def status(self) -> dict:
        return self._request("GET", "/api/v1/status")

    def list_sessions(self) -> List[dict]:
        return self._request("GET", "/api/v1/sessions") or []

    def import_batch(self, session_id: str, payload: dict,
                     idem_key: Optional[str] = None) -> dict:
        """发送一批消息；超过 20MB 时自动拆成多个请求。"""
        session = payload.get("sessionId") or session_id
        messages = payload.get("messages") or []
        envelope = {k: v for k, v in payload.items() if k != "messages"}
        key = idem_key or ("%s-%s" % (session, uuid.uuid4().hex[:16]))
        base_path = "/api/v1/imports/" + urllib.parse.quote(session, safe="")
        chunks = _split_by_size(messages)
        totals = {"receivedCount": 0, "writtenCount": 0,
                  "duplicateCount": 0}
        created = False
        session_info = {}
        for idx, chunk in enumerate(chunks):
            body = {"messages": chunk}
            if idx == 0:
                body = dict(envelope)
                body["messages"] = chunk
            chunk_key = "%s-%d" % (key, idx)
            data = self._request("POST", base_path, body,
                                 idem_key=chunk_key, retries=3)
            batch = data.get("batch") or {}
            for k in totals:
                totals[k] += int(batch.get(k) or 0)
            created = created or bool(data.get("created"))
            session_info = data.get("session") or session_info
        return {"created": created, "batch": totals, "session": session_info,
                "updates": {}}

    def wait_ready(self, launch: bool = True, timeout: float = 45.0) -> dict:
        """等 API 就绪；连不上时可选择自动 ``open -a ChatLab`` 再等。"""
        launched = False
        deadline = time.time() + timeout
        while True:
            try:
                return self.status()
            except ChatLabUnavailable:
                if time.time() >= deadline:
                    if not self.token:
                        raise ChatLabUnavailable(
                            "未找到 ChatLab API Token；请在 ChatLab「设置 → "
                            "ChatLab API」开启服务（会生成 Token）")
                    raise ChatLabUnavailable(
                        "连不上 ChatLab API（%s）：请启动 ChatLab 并在"
                        "「设置 → ChatLab API」开启服务" % self.base_url)
                if launch and not launched:
                    launched = True
                    try:
                        subprocess.run(["open", "-a", "ChatLab"], check=False,
                                       stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
                    except OSError:
                        pass
            time.sleep(0.5)


def _split_by_size(messages: List[dict],
                   max_bytes: int = MAX_BODY_BYTES) -> List[List[dict]]:
    if not messages:
        return [[]]
    raw = json.dumps({"messages": messages}, ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")
    if len(raw) <= max_bytes:
        return [messages]
    mid = len(messages) // 2
    return _split_by_size(messages[:mid], max_bytes) + \
        _split_by_size(messages[mid:], max_bytes)


# ---------------------------------------------------------------------------
# 微信库 → ChatLab 消息流
# ---------------------------------------------------------------------------
def _decode_raw(db, raw, local_type) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return db._friendly_content(raw, db._msg_type_name(local_type) or "") or ""
    return str(raw)


def _iter_shard(db, conn, table, shard, rank, since_seq: int,
                chunk: int = 1000):
    cur_seq = None
    cur_lid = None
    while True:
        if cur_seq is None:
            sql = ("SELECT local_id, server_id, local_type, "
                   "real_sender_id, create_time, message_content, sort_seq "
                   "FROM %s WHERE sort_seq > ? "
                   "ORDER BY sort_seq ASC, local_id ASC LIMIT ?" % table)
            params = (int(since_seq), int(chunk))
        else:
            sql = ("SELECT local_id, server_id, local_type, "
                   "real_sender_id, create_time, message_content, sort_seq "
                   "FROM %s WHERE (sort_seq, local_id) > (?, ?) "
                   "ORDER BY sort_seq ASC, local_id ASC LIMIT ?" % table)
            params = (cur_seq, cur_lid, int(chunk))
        rows = conn.execute(sql, params).fetchall()
        if not rows:
            break
        for r in rows:
            cur_seq = r["sort_seq"]
            cur_lid = r["local_id"]
            yield (cur_seq, rank, cur_lid, shard, r)
        if len(rows) < chunk:
            break


def iter_raw_rows(db, user: str, since_seq: int = 0
                  ) -> Iterator[Tuple[int, int, int, str, object, str]]:
    """按 ``(sort_seq, 分片序, local_id)`` 升序流式读取会话消息。

    每一行带本行所在分片的 ``Name2Id`` 解析出的 ``sender_username``；
    分片映射只建一次，绝不逐条消息重开库。
    """
    conns = db._msg_conns(user)
    if not conns:
        return
    rank_map = {
        rel.replace(os.sep, "__"): i
        for i, rel in enumerate(db._message_dbs())
    }
    streams = []
    shard_maps: Dict[str, Dict[int, str]] = {}
    try:
        # 必须在连接还开着时取 Name2Id 映射（分片各自命名空间，不能跨片猜）。
        for conn, _ in conns:
            shard = db._shard_label(conn)
            if shard not in shard_maps:
                shard_maps[shard] = db._name2id_map(conn)
        for idx, (conn, table) in enumerate(conns):
            shard = db._shard_label(conn)
            rank = rank_map.get(shard, len(rank_map) + idx)
            streams.append(_iter_shard(db, conn, table, shard, rank,
                                       since_seq))
        for sort_seq, rank, local_id, shard, row in heapq.merge(
                *streams, key=lambda x: (x[0], x[1], x[2])):
            try:
                sender = shard_maps.get(shard, {}).get(
                    int(row["real_sender_id"]), "") or ""
            except (TypeError, ValueError):
                sender = ""
            yield sort_seq, rank, local_id, shard, row, sender
    finally:
        for conn, _ in conns:
            try:
                conn.close()
            except Exception:
                pass


def _recover_orphan_user(db, md5_hex: str) -> str:
    """从孤立的 ``Msg_<md5>`` 表里反推真实会话 username。

    ``list_message_chats`` 在 contact/session 都查不到 md5 反查时会把
    username 回落成 md5；这类旧表仍能靠群前缀或 XML 的 from/to 找回地址。
    """
    target = "Msg_" + md5_hex
    self_user = ((db.get_self_info() or {}).get("username") or "")
    for rel in db._message_dbs():
        conn = None
        try:
            conn = db._open(rel)
            if not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (target,)).fetchone():
                continue
            rows = conn.execute(
                "SELECT local_type, message_content FROM %s "
                "ORDER BY sort_seq ASC, local_id ASC LIMIT 80" % target
            ).fetchall()
            for r in rows:
                raw = r["message_content"]
                if isinstance(raw, bytes):
                    raw = db._friendly_content(
                        raw, db._msg_type_name(r["local_type"]) or "") or ""
                text = str(raw or "")
                m = re.match(r"^([A-Za-z0-9_.@\-]{3,64}@chatroom):",
                             text)
                if m:
                    return m.group(1)
                for attr in ("fromusername", "tousername"):
                    m = re.search(
                        r'\b%s\s*=\s*"([A-Za-z0-9_.@\-]{3,64})"' % attr,
                        text)
                    if m and m.group(1) != self_user:
                        return m.group(1)
            m = re.search(
                r"([A-Za-z0-9_.@\-]{3,64}@chatroom)", " ".join(
                    str(r["message_content"] or "") for r in rows[:5]))
            if m:
                return m.group(1)
        except sqlite3.DatabaseError:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return ""


def chat_max_sort_seq(db, user: str) -> int:
    """会话当前最大 ``sort_seq``（用于接管已由文件导入的 ChatLab 会话）。"""
    conns = db._msg_conns(user)
    if not conns:
        return 0
    best = 0
    try:
        for conn, table in conns:
            try:
                row = conn.execute(
                    "SELECT max(sort_seq) FROM %s" % table).fetchone()
                if row and row[0]:
                    best = max(best, int(row[0]))
            except sqlite3.DatabaseError:
                continue
    finally:
        for conn, _ in conns:
            try:
                conn.close()
            except Exception:
                pass
    return best


def _contact_info(db, username: str) -> dict:
    out = {"nick_name": "", "remark": "", "alias": ""}
    try:
        conn = db._contact_conn()
    except Exception:
        return out
    if not conn:
        return out
    try:
        row = conn.execute(
            "SELECT nick_name, remark, alias FROM contact WHERE username=? "
            "LIMIT 1", (username,)).fetchone()
        if row:
            out = {"nick_name": row[0] or "", "remark": row[1] or "",
                   "alias": row[2] or ""}
    except sqlite3.DatabaseError:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return out


def build_members(db, user: str, is_group: bool, nick_map: Dict[str, str],
                  self_info: dict) -> List[dict]:
    members: Dict[str, dict] = {}

    def add_member(username, account_name, aliases=None, roles=None):
        if not username or username in members:
            return
        m = {"platformId": username,
             "accountName": account_name or username}
        if aliases:
            m["aliases"] = list(aliases)
        if roles:
            m["roles"] = list(roles)
        members[username] = m

    self_u = self_info.get("username") or ""
    self_name = self_info.get("nick_name") or nick_map.get(self_u) or self_u
    add_member(self_u, self_name)

    if is_group:
        try:
            rows = db.get_group_members(user) or []
        except Exception:
            rows = []
        for r in rows:
            u = r.get("username") or ""
            nick = r.get("nick_name") or ""
            remark = r.get("remark") or ""
            acct = remark or nick or nick_map.get(u) or u
            aliases = [nick] if nick and nick != acct else None
            roles = [{"id": "owner"}] if r.get("is_owner") else None
            add_member(u, acct, aliases, roles)
    elif user and user != self_u:
        info = _contact_info(db, user)
        nick = info.get("nick_name") or ""
        remark = info.get("remark") or ""
        acct = remark or nick or nick_map.get(user) or user
        aliases = [nick] if nick and nick != acct else None
        add_member(user, acct, aliases)
    return list(members.values())


def member_from_username(username: str, nick_map: Dict[str, str]) -> dict:
    if username == "system":
        return {"platformId": "system", "accountName": "系统"}
    return {"platformId": username,
            "accountName": nick_map.get(username) or username}


def iter_chatlab_messages(db, user: str, since_seq: int,
                         nick_map: Dict[str, str],
                         initial_members: List[dict]):
    """流式产出 ``(sort_seq, message, new_member_or_None)``。"""
    is_group = user.endswith("@chatroom")
    known = {m["platformId"] for m in initial_members}
    self_u = (db.get_self_info() or {}).get("username") or ""
    for sort_seq, rank, local_id, shard, r, sender in iter_raw_rows(
            db, user, since_seq=since_seq):
        local_type = r["local_type"]
        resolved_empty = not sender
        if resolved_empty:
            sender = "system" if int(local_type or 0) == 10000 else "unknown"
        account_name = (nick_map.get(sender) or
                        ("系统" if sender == "system" else
                         ("未知" if sender == "unknown" else sender)))
        if sender == self_u and self_u:
            account_name = nick_map.get(self_u) or account_name
        raw = _decode_raw(db, r["message_content"], local_type)
        msg = to_chatlab_message(
            local_type, raw, sender, account_name, r["create_time"],
            server_id=r["server_id"], local_id=local_id,
            is_group=is_group)
        new_member = None
        if sender not in known:
            known.add(sender)
            new_member = member_from_username(sender, nick_map)
        yield int(sort_seq), msg, new_member


# ---------------------------------------------------------------------------
# 游标状态 + 同步器
# ---------------------------------------------------------------------------
def load_state(path: str = STATE_PATH) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("chats"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": STATE_VERSION, "chats": {}}


def save_state(state: dict, path: str = STATE_PATH) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = "%s.tmp-%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class SyncLock:
    """单实例锁，避免手动同步和定时任务同时改状态文件。"""

    def __init__(self, path: str = STATE_PATH + ".lock"):
        self.path = path
        self.fd = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                import msvcrt
                if os.fstat(self.fd).st_size == 0:
                    os.write(self.fd, b"\0")
                os.lseek(self.fd, 0, os.SEEK_SET)
                msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            os.close(self.fd)
            self.fd = None
            raise ChatLabError("另一个 ChatLab 同步任务正在运行")
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
                else:
                    import msvcrt
                    os.lseek(self.fd, 0, os.SEEK_SET)
                    msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.close(self.fd)
                self.fd = None
        return False


def chat_type_of(user: str) -> str:
    return "group" if user.endswith("@chatroom") else "private"


def session_id_for(user: str, account: Optional[str] = None,
                   legacy_account: Optional[str] = None) -> str:
    if account and legacy_account and account != legacy_account:
        return "wechat_%s_%s" % (account, user)
    return "wechat_" + user


def state_key_for(user: str, account: Optional[str],
                  legacy_account: Optional[str]) -> str:
    """v2 状态按账号隔离；历史首账号继续用裸 username 保持兼容。"""
    if account and legacy_account and account != legacy_account:
        return "%s::%s" % (account, user)
    return user


def ensure_legacy_account(state: dict, account: str) -> str:
    """确定 v1 平铺状态属于哪个账号；新状态记录当前账号为首个账号。"""
    legacy = state.get("legacy_account")
    if legacy:
        return str(legacy)
    if not state.get("chats"):
        legacy = account
    else:
        # 兼容升级前已存在平铺游标的旧状态：默认归到当时同步的账号。
        # 调用方可通过 legacy_account 字段或环境变量显式指定。
        legacy = os.environ.get("WECHATCLI_CHATLAB_LEGACY_ACCOUNT") or account
    state["legacy_account"] = legacy
    state["version"] = STATE_VERSION
    return str(legacy)


def _session_meta(user: str, name: str, self_wxid: str) -> dict:
    typ = chat_type_of(user)
    meta = {"name": name or user, "platform": "wechat", "type": typ}
    if typ == "group":
        meta["groupId"] = user
    if self_wxid:
        meta["ownerId"] = self_wxid
    return meta


class Syncer:
    """把微信会话增量推送到 ChatLab。"""

    def __init__(self, db, client: ChatLabClient, state: dict,
                 state_path: str = STATE_PATH,
                 batch_size: int = DEFAULT_BATCH_SIZE,
                 progress: Optional[Callable[[dict], None]] = None):
        self.db = db
        self.client = client
        self.state = state
        self.state_path = state_path
        self.batch_size = max(1, int(batch_size))
        self.progress = progress or (lambda _info: None)
        self.nick_map = db.nickname_map()
        self.self_info = db.get_self_info() or {}
        self.self_wxid = self.self_info.get("username") or ""
        self.account = getattr(db, "account", "") or ""
        self.legacy_account = ensure_legacy_account(self.state, self.account)

    def _save(self):
        self.state["updated_at"] = int(time.time())
        self.state["version"] = STATE_VERSION
        self.state.setdefault("legacy_account", self.legacy_account)
        save_state(self.state, self.state_path)

    def resolve_session(self, user: str, name: str, message_count: int,
                        existing_sessions: List[dict], claimed: set,
                        full: bool = False) -> Tuple[str, int, dict]:
        """返回 ``(session_id, since_seq, 初始 state 项)``。"""
        typ = chat_type_of(user)
        chats = self.state.setdefault("chats", {})
        key = state_key_for(user, self.account, self.legacy_account)
        entry = chats.get(key)
        existing_ids = {s.get("id") for s in existing_sessions}
        if entry and entry.get("session_id"):
            sid = entry["session_id"]
            if sid in existing_ids and not full:
                return sid, int(entry.get("last_seq") or 0), entry
            # 会话被用户在 ChatLab 删除：保留同一 sessionId 重新创建并全量补回
            since = 0
            new_entry = dict(entry)
            new_entry.update({"session_id": sid, "last_seq": 0,
                              "full_restart": True})
            return sid, since, new_entry

        # 首次接管：如果 ChatLab 里已有同名同类型微信会话（例如之前文件导入的
        # 「戈薇姐」），仅历史首账号可沿用，避免把另一账号的同名会话混进来。
        candidates = []
        if self.account == self.legacy_account:
            candidates = [
                s for s in existing_sessions
                if s.get("platform") == "wechat" and s.get("name") == name
                and s.get("type") == typ and s.get("id") not in claimed
            ]
        candidate = candidates[0] if len(candidates) == 1 else None
        sid = candidate["id"] if candidate else session_id_for(
            user, self.account, self.legacy_account)
        since = 0
        if candidate and not full and int(candidate.get("messageCount") or 0) == int(message_count):
            since = chat_max_sort_seq(self.db, user)
        entry = {
            "session_id": sid,
            "name": name,
            "type": typ,
            "message_count": int(candidate.get("messageCount") or 0)
            if candidate else 0,
            "last_seq": since,
            "updated_at": int(time.time()),
        }
        if candidate:
            entry["adopted"] = True
        return sid, 0 if full else since, entry

    def sync_chat(self, user: str, name: str, message_count: int,
                  session_id: str, since_seq: int, entry: dict,
                  full: bool = False) -> dict:
        typ = chat_type_of(user)
        is_group = typ == "group"
        key = state_key_for(user, self.account, self.legacy_account)
        entry.update({
            "session_id": session_id,
            "name": name,
            "type": typ,
            "account": self.account,
            "md5": hashlib.md5(user.encode("utf-8")).hexdigest(),
        })
        self.state.setdefault("chats", {})[key] = entry
        if since_seq and not full and int(entry.get("last_seq") or 0) != since_seq:
            entry["last_seq"] = since_seq
        self._save()

        initial_members = build_members(
            self.db, user, is_group, self.nick_map, self.self_info)
        meta = _session_meta(user, name, self.self_wxid)
        merge_cfg = entry.get("merge") or {}
        sender_map = merge_cfg.get("senders") or {}
        name_map = merge_cfg.get("account_names") or {}
        merged = bool(merge_cfg)
        first_batch = True
        batch: List[dict] = []
        batch_new_members: List[dict] = []
        last_seq = None
        total_scanned = total_written = total_dup = 0
        batches = 0
        first_ts = last_ts = None

        def flush():
            nonlocal batch, batch_new_members, first_batch, last_seq
            nonlocal total_written, total_dup, batches, first_ts, last_ts
            if not batch:
                return
            payload = {"messages": batch}
            if not merged:
                if first_batch:
                    payload["chatlab"] = {
                        "version": CHATLAB_FORMAT_VERSION,
                        "exportedAt": int(time.time()),
                        "generator": "wechatcli %s" % _version(),
                    }
                    payload["meta"] = meta
                    payload["members"] = initial_members + batch_new_members
                elif batch_new_members:
                    payload["members"] = batch_new_members
            resp = self.client.import_batch(session_id, payload)
            batch_info = resp.get("batch") or {}
            total_written += int(batch_info.get("writtenCount") or 0)
            total_dup += int(batch_info.get("duplicateCount") or 0)
            batches += 1
            first_batch = False
            session_info = resp.get("session") or {}
            if session_info.get("totalCount") is not None:
                entry["message_count"] = int(session_info["totalCount"])
            else:
                entry["message_count"] = int(entry.get("message_count") or 0) \
                    + int(batch_info.get("writtenCount") or 0)
            entry["last_seq"] = last_seq
            entry["last_timestamp"] = int(batch[-1]["timestamp"])
            entry["updated_at"] = int(time.time())
            self._save()
            self.progress({
                "user": user, "name": name, "session_id": session_id,
                "batch": batches, "batch_written": int(batch_info.get("writtenCount") or 0),
                "batch_duplicate": int(batch_info.get("duplicateCount") or 0),
                "scanned": total_scanned, "written": total_written,
                "duplicate": total_dup,
                "last_seq": last_seq,
            })
            batch = []
            batch_new_members = []

        for sort_seq, msg, new_member in iter_chatlab_messages(
                self.db, user, 0 if full else since_seq,
                self.nick_map, initial_members):
            if batch and len(batch) >= self.batch_size and sort_seq != last_seq:
                flush()
            if merged:
                orig_sender = msg.get("sender") or ""
                if orig_sender in sender_map:
                    msg["sender"] = sender_map[orig_sender]
                if orig_sender in name_map:
                    msg["accountName"] = name_map[orig_sender]
                elif msg.get("sender") in name_map:
                    msg["accountName"] = name_map[msg["sender"]]
            elif new_member:
                batch_new_members.append(new_member)
            batch.append(msg)
            last_seq = sort_seq
            total_scanned += 1
            ts = msg["timestamp"]
            first_ts = ts if first_ts is None else min(first_ts, ts)
            last_ts = ts if last_ts is None else max(last_ts, ts)
        flush()
        entry["imported_messages"] = int(entry.get("imported_messages") or 0) + total_written
        if total_scanned:
            entry["last_timestamp"] = last_ts
        self._save()
        return {
            "user": user, "name": name, "session_id": session_id,
            "account": self.account,
            "type": typ, "scan": total_scanned, "written": total_written,
            "duplicate": total_dup, "batches": batches,
            "since_seq": since_seq, "last_seq": entry.get("last_seq"),
        }


def sync(db, client: ChatLabClient, users: Optional[List[str]] = None,
         state_path: str = STATE_PATH, full: bool = False,
         batch_size: int = DEFAULT_BATCH_SIZE,
         progress: Optional[Callable[[dict], None]] = None,
         launch_chatlab: bool = True) -> dict:
    """同步全部（或指定）会话；首次导入和日常增量共用此入口。"""
    status = client.wait_ready(launch=launch_chatlab)
    with SyncLock(state_path + ".lock"):
        state = load_state(state_path)
        account = getattr(db, "account", "") or ""
        legacy_account = ensure_legacy_account(state, account)
        existing_sessions = client.list_sessions()
        claimed = {c.get("session_id") for c in state.get("chats", {}).values()
                   if c.get("session_id")}
        chats = db.list_message_chats(include_count=True)
        # 联系人和 session 表都没有反查记录的旧群聊：md5 已不足以算出
        # Msg_<md5> 表，先从表内容里恢复真实 @chatroom/wxid 再同步。
        for c in chats:
            user0 = c.get("username") or ""
            if re.fullmatch(r"[0-9a-f]{32}", user0):
                real = _recover_orphan_user(db, user0)
                if real and real != user0:
                    old = user0
                    c["username"] = real
                    if not c.get("name") or c["name"] == old:
                        try:
                            c["name"] = db.get_nickname(real) or real
                        except Exception:
                            c["name"] = real
        # 清理以前同步留下的 md5 占位游标与 0 条消息的空表（仅当前账号命名空间）。
        current_users = {c["username"] for c in chats}
        prefix = "" if account == legacy_account else account + "::"
        chats_state = state.get("chats", {})
        for k in list(chats_state):
            if prefix:
                if not k.startswith(prefix):
                    continue
                user_part = k[len(prefix):]
            else:
                if "::" in k:
                    continue
                user_part = k
            if user_part not in current_users and \
                    re.fullmatch(r"[0-9a-f]{32}", user_part):
                chats_state.pop(k, None)
        empty_users = {c["username"] for c in chats
                       if not (c.get("message_count") or 0)}
        for u in empty_users:
            chats_state.pop(state_key_for(u, account, legacy_account), None)
        chats = [c for c in chats if (c.get("message_count") or 0) > 0]
        if users:
            wanted = set(users)
            chats = [c for c in chats if c["username"] in wanted
                     or c["md5"] in wanted]
        chats.sort(key=lambda c: (c.get("message_count") or 0, c["username"]))
        syncer = Syncer(db, client, state, state_path=state_path,
                        batch_size=batch_size, progress=progress)
        results = []
        total = len(chats)
        for i, chat in enumerate(chats, 1):
            user = chat["username"]
            name = (chat.get("name") or db.get_nickname(user) or user)
            count = int(chat.get("message_count") or 0)
            typ = chat_type_of(user)
            # 按用户显式指定时，允许按名字/备注解析成 username 后再匹配
            sid, since, entry = syncer.resolve_session(
                user, name, count, existing_sessions, claimed, full=full)
            claimed.add(sid)
            try:
                res = syncer.sync_chat(user, name, count, sid, since, entry,
                                       full=full)
            except Exception as exc:
                entry["last_error"] = "%s: %s" % (type(exc).__name__, exc)
                entry["error_at"] = int(time.time())
                syncer.state.setdefault("chats", {})[
                    state_key_for(user, account, legacy_account)] = entry
                syncer._save()
                raise
            res["index"] = i
            res["total"] = total
            results.append(res)
        return {
            "api": {"name": status.get("name"), "version": status.get("version"),
                    "sessionCount": status.get("sessionCount")},
            "chats": len(results),
            "scanned": sum(r["scan"] for r in results),
            "written": sum(r["written"] for r in results),
            "duplicate": sum(r["duplicate"] for r in results),
            "results": results,
        }


def _version() -> str:
    try:
        import wechatcli
        return wechatcli.__version__
    except Exception:
        return "unknown"


# ---------------------------------------------------------------------------
# macOS LaunchAgent 定时任务
# ---------------------------------------------------------------------------
def _write_runner(python: str, repo_root: str) -> str:
    """写一次性同步脚本（路径刻意不含空格，供 Ghostty ``--command=`` 使用）。"""
    os.makedirs(os.path.dirname(RUNNER_PATH), exist_ok=True)
    os.makedirs(os.path.dirname(SYNC_LOG_PATH), exist_ok=True)
    script = (
        "#!/bin/sh\n"
        "# wechatcli chatlab daily sync（由 chatlab schedule 生成）\n"
        "export PYTHONPATH=%s\n"
        "export LANG=zh_CN.UTF-8 PYTHONUTF8=1 PYTHONIOENCODING=utf-8\n"
        "cd %s || exit 1\n"
        "P=$PPID\n"
        "%s -m wechatcli chatlab sync \"$@\" >> %s 2>&1\n"
        "RC=$?\n"
        "# Ghostty 通过 login(1) 启动命令：沿父进程链找到带本次命令参数的\n"
        "# Ghostty 实例再结束它（手动在终端执行不会命中这个参数）。\n"
        "i=0\n"
        "while [ $i -lt 6 ] && [ -n \"$P\" ] && [ \"$P\" != 1 ]; do\n"
        "  if ps -p \"$P\" -o comm= 2>/dev/null | grep -qi ghostty && \\\n"
        "     ps -ww -p \"$P\" -o command= 2>/dev/null | grep -q 'wechatcli-chatlab-sync'; then\n"
        "    kill \"$P\" 2>/dev/null || true\n"
        "    break\n"
        "  fi\n"
        "  P=$(ps -p \"$P\" -o ppid= 2>/dev/null | tr -d ' ')\n"
        "  i=$((i + 1))\n"
        "done\n"
        "exit $RC\n"
        % (shlex.quote(repo_root), shlex.quote(repo_root),
           shlex.quote(python), shlex.quote(SYNC_LOG_PATH))
    )
    with open(RUNNER_PATH, "w", encoding="utf-8") as f:
        f.write(script)
    os.chmod(RUNNER_PATH, 0o700)
    return RUNNER_PATH


def schedule_plist(hour: int = 5, minute: int = 0,
                   python: Optional[str] = None,
                   repo_root: Optional[str] = None) -> dict:
    if sys.platform != "darwin":
        raise ChatLabError("ChatLab 每日定时任务目前仅支持 macOS LaunchAgent；Windows 可手动运行 chatlab sync")
    python = python or sys.executable
    repo_root = repo_root or os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))
    if os.path.isdir(GHOSTTY_APP):
        # Ghostty 是已获完全磁盘访问权限的图形应用；一次性 1x1 透明窗口跑完
        # 脚本即退出，避免 LaunchAgent 直接跑 Python 被 TCC 拒绝。
        program = [
            "/usr/bin/open", "-na", GHOSTTY_APP, "--args",
            "--initial-window=true",
            "--confirm-close-surface=false",
            "--window-decoration=none",
            "--macos-titlebar-style=hidden",
            "--window-width=1", "--window-height=2",
            "--background-opacity=0",
            "--command=" + RUNNER_PATH,
        ]
    else:
        program = [python, "-m", "wechatcli", "chatlab", "sync"]
    return {
        "Label": LAUNCH_LABEL,
        "ProgramArguments": program,
        "WorkingDirectory": repo_root,
        "EnvironmentVariables": {
            "PYTHONPATH": repo_root,
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "zh_CN.UTF-8",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        },
        "StartCalendarInterval": {"Hour": int(hour), "Minute": int(minute)},
        "RunAtLoad": False,
        "ProcessType": "Background",
        "StandardOutPath": SYNC_LOG_PATH,
        "StandardErrorPath": SYNC_LOG_PATH,
    }


def install_schedule(hour: int = 5, minute: int = 0,
                     python: Optional[str] = None) -> str:
    if sys.platform != "darwin":
        raise ChatLabError("ChatLab 每日定时任务目前仅支持 macOS LaunchAgent；Windows 可手动运行 chatlab sync")
    if not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
        raise ValueError("时间必须是 HH:MM（00:00–23:59）")
    python = python or sys.executable
    repo_root = os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))
    _write_runner(python, repo_root)
    plist_path = LAUNCH_PLIST
    os.makedirs(os.path.dirname(plist_path), exist_ok=True)
    payload = schedule_plist(hour, minute, python, repo_root)
    with open(plist_path, "wb") as f:
        plistlib.dump(payload, f)
    os.chmod(plist_path, 0o644)
    try:
        os.remove(SYNC_LOG_PATH)
    except FileNotFoundError:
        pass
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout",
                    "gui/%d/%s" % (uid, LAUNCH_LABEL)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    boot = subprocess.run(
        ["launchctl", "bootstrap", "gui/%d" % uid, plist_path],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if boot.returncode != 0:
        subprocess.run(["launchctl", "load", "-w", plist_path],
                       check=False, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    return plist_path


def uninstall_schedule() -> None:
    if sys.platform != "darwin":
        raise ChatLabError("ChatLab 每日定时任务目前仅支持 macOS LaunchAgent")
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout",
                    "gui/%d/%s" % (uid, LAUNCH_LABEL)],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        os.remove(LAUNCH_PLIST)
    except FileNotFoundError:
        pass
    try:
        os.remove(RUNNER_PATH)
    except FileNotFoundError:
        pass
