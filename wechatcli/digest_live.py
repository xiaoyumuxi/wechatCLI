"""小报的在线消息源：只使用宿主已经打开、用户选择共享的公开读取接口。"""

from __future__ import annotations

import hashlib
import heapq
import html
import re
import time
from itertools import islice


LIVE_PATH = ':wechat:'
_PAGE = 256
MAX_MESSAGES = 5000
_TECHNICAL = re.compile(r'wxid_|@chatroom|^\d{5,}$|^(?:群?成员|用户|发言者)\s*#?\s*[a-z0-9]+$', re.I)


def nickname(value, username=''):
    """只返回可直接署名的显示名，不把未解析的 ID 当昵称。"""
    if not isinstance(value, str):
        return ''
    value = value.strip()
    return '' if value == username or _TECHNICAL.search(value) else value


def _profile(reader):
    try:
        return reader.get_self_info() or {}
    except Exception:
        return {}


def _speakers(reader, chat, rows, names, own):
    """按账号内的精确 username 对照昵称。群名片和通讯录备注不替代本人昵称。"""
    if not rows:
        return
    wanted = {r['sender'] for r in rows if r['sender']}
    # nickname_map 的值可能是只应自己看见的备注。能查本人昵称时只认精确匹配，
    # 只有旧读取器没有成员/联系人接口时才使用它提供的显示名。
    group = chat.endswith('@chatroom')
    lookup = getattr(reader, 'get_group_members' if group else 'search_contact', None)
    resolved = {} if lookup else {uid: nickname(names.get(uid), uid) for uid in wanted}
    contacts = lookup(chat) if lookup and wanted and (group or chat in wanted) else []
    for person in [*(contacts or []), own]:
        uid = person.get('username')
        if uid in wanted and (group or uid == chat or person is own):
            resolved[uid] = nickname(person.get('nick_name'), uid)
    for row in rows:
        uid = row['sender']
        fallback = row.pop('sender_name', '')
        row['sender'] = resolved.get(uid) or nickname(fallback, uid)


class LiveError(Exception):
    """只携带可展示的固定错误，不透传底层异常。"""


def is_plain(text):
    if not isinstance(text, str) or not text.strip():
        return False
    return not re.search(r'<(?:[!?/]|[^\W\d][\w:.-]*(?:\s|/?>|$))', html.unescape(text))


def _identity(reader):
    label = reader.account
    if not isinstance(label, str) or not label.strip():
        raise LiveError('微信读取器未提供账号标识，请重新选择账号。')
    return 'wechat:' + hashlib.sha256(label.encode('utf-8')).hexdigest()


def _cursor(row):
    return int(row['sort_seq']), str(row['shard'] or ''), int(row['local_id'])


def _history(reader, chat, cutoff):
    """首次限时：从最新页往前翻，到时间边界为止，不加载整段历史。"""
    before = None
    while True:
        page = reader.get_messages_before(chat, before=before, limit=_PAGE)
        if not isinstance(page, list):
            raise LiveError('微信消息分页失败，请重试。')
        if not page:
            return
        tail = _cursor(page[-1])
        if before == tail:
            raise LiveError('微信历史分页没有前进，已停止本次刷新。')
        yield from page
        if len(page) < _PAGE or all(int(m['create_time']) < cutoff for m in page):
            return
        before = tail


def _new_messages(reader, chat, after):
    """回读边界序号。满页的末组可能跨页、跨分片，不完整时绝不提前提交。"""
    since = after[0] - 1 if after is not None else -1
    size = _PAGE
    while True:
        page = reader.get_new_messages(chat, since_seq=since, limit=size)
        if not isinstance(page, list):
            raise LiveError('无法取得微信增量，请重试。')
        if not page:
            return
        page.sort(key=_cursor)
        if _cursor(page[0])[0] <= since:
            raise LiveError('微信增量游标没有前进，已停止本次刷新。')
        if len(page) < size:
            yield from page
            return
        boundary = _cursor(page[-1])[0]
        if _cursor(page[0])[0] == boundary:
            if size >= 16384:
                raise LiveError('同序号的消息过多，无法安全分页，进度未改变。')
            size *= 2
            continue
        for row in page:
            if _cursor(row)[0] == boundary:
                break
            yield row
        since = boundary - 1
        size = _PAGE


def _batch(reader, chat, last_time, after, start, end, limit):
    # 首次指定时间窗口时向前翻页，续取则从上次同序号的边界正向读。
    backwards = start is not None and after is None
    source = _history(reader, chat, start) if backwards else _new_messages(reader, chat, after)
    observed = False

    def texts():
        nonlocal observed
        for raw in source:
            observed = True
            key = _cursor(raw)
            stamp = int(raw['create_time'])
            if ((after is not None and key <= after) or (start is not None and stamp < start)
                    or (end is not None and stamp >= end)):
                continue
            if str(raw['type']) not in ('文本', 'text', '1') or not is_plain(raw['content']):
                continue
            yield dict(sort_seq=key[0], shard=key[1], local_id=key[2], create_time=stamp,
                       sender=str(raw.get('sender_username') or ''), content=raw['content'],
                       sender_name=raw.get('sender_name', ''))

    # 首批是倒序；只保留最早的上限 + 1 条。后续正序，读够即停。
    if backwards:
        rows = heapq.nsmallest(limit + 1, texts(), key=_cursor)
    else:
        rows = list(islice(texts(), limit + 1))
    # 增量会回读上次的边界行。列表提示有消息，却连一行都不可读时不能报「无新增」。
    if not observed and last_time and (start is None or last_time >= start):
        raise LiveError('微信会话中有消息，但还未能读取，请稍后重新刷新。')
    return rows


def _account_name(reader):
    info = _profile(reader)
    return nickname(info.get('nick_name'), info.get('username')) or str(reader.account)


class Readers:
    """绑定已授权的账号对象。不创建数据库连接，也不根据请求切换底层账号。"""

    def __init__(self, *readers):
        self._by_id = {_identity(r): r for r in readers}
        if not readers or len(self._by_id) != len(readers):
            raise LiveError('请选择有效且不重复的微信账号。')

    def __call__(self, query):
        try:
            return self._read(query)
        except LiveError:
            raise
        except Exception:
            raise LiveError('微信数据刷新失败。请确认微信已登录；若刚更新过程序，请关闭窗口并从项目交互菜单选 8 重新打开。') from None

    def _read(self, query):
        op = query['op']
        if op == 'live_accounts':
            accounts = [dict(id=k, name=_account_name(r), path=LIVE_PATH)
                        for k, r in self._by_id.items() if _identity(r) == k]
            if not accounts:
                raise LiveError('微信账号已变更，请从项目重新打开小报。')
            return dict(accounts=accounts, missing=0)
        key = query.get('account')
        reader = self._by_id.get(key)
        if reader is None or _identity(reader) != key:
            raise LiveError('微信账号未连接或已切换，请重新选择。')
        if op not in ('chats', 'batch'):
            raise LiveError('不支持此读取操作。')
        # 列表刷新、点击生成都重新取会话。只用 username 匹配，绝不按昵称猜测。
        sessions = reader.get_sessions(limit=100000)
        if not isinstance(sessions, list) or not sessions:
            raise LiveError('没有读到微信会话，请检查该账号是否可用。')
        # 批量解析名称。逐行调用 get_nickname 会随会话数量重复打开联系人库。
        names = reader.nickname_map(refresh=True) if op == 'chats' else reader.nickname_map()
        if op == 'chats':
            chats = []
            for item in sessions:
                user = item.get('username')
                if user:
                    chats.append(dict(id=user, name=names.get(user) or user,
                                      group=user.endswith('@chatroom'), last=int(item.get('last_time') or 0)))
            if not chats:
                raise LiveError('未能读取微信会话列表，请稍后再试。')
            result = dict(chats=chats)
        else:
            chat = query['chat']
            target = next((s for s in sessions if s.get('username') == chat), None)
            if target is None:
                raise LiveError('所选会话已不在该账号中，请刷新列表后重新选择。')
            limit, after = query['limit'], query['after']
            start, end = query.get('start'), query.get('end')
            if (type(limit) is not int or not 1 <= limit <= MAX_MESSAGES
                    or any(t is not None and type(t) is not int for t in (start, end))
                    or (start is not None and end is not None and start >= end)):
                raise LiveError('消息上限或时间范围无效。')
            if after is not None:
                seq, shard, local = after
                after = (int(seq), str(shard), int(local))
            name = names.get(chat) or chat
            rows = _batch(reader, chat, int(target.get('last_time') or 0), after, start, end, limit)
            _speakers(reader, chat, rows, names, _profile(reader))
            result = dict(rows=rows, name=name, account=dict(id=key))
        if _identity(reader) != key:
            raise LiveError('微信账号在刷新期间发生变化，已取消本次读取。')
        return dict(result, updated=time.strftime('%Y-%m-%d %H:%M:%S'))
