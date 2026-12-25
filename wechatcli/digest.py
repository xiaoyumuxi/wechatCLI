"""对话小报：使用项目在线读取器或离线索引，按账号和会话保存最近一次成功结果。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from contextlib import ExitStack, closing, contextmanager, redirect_stdout
from pathlib import Path

from . import digest_poster, digest_providers, search_index
from .digest_live import LIVE_PATH, MAX_MESSAGES, LiveError, is_plain as _plain, nickname
from .platform_paths import app_support_dir


class _RequestError(Exception):
    """只使用固定提示，不转发底层异常。"""


def _require(valid):
    if not valid:
        raise _RequestError('请求参数不正确。')


def _path(value):
    _require(isinstance(value, str) and os.path.isabs(value))
    return Path(value).resolve()


def _digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode('ascii')).hexdigest()


@contextmanager
def _index(path):
    if not path.is_file():
        raise _RequestError('找不到索引，请重新选择。')
    # 静态索引不创建 WAL 辅助文件；有活动日志时读取已提交的增量。
    uri = path.as_uri() + '?mode=ro'
    if not Path(str(path) + '-wal').exists():
        uri += '&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA temp_store=MEMORY')
        db.execute('BEGIN')
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {'messages', 'messages_fts', 'meta', 'chat_state'}
        if not required <= tables or not search_index._schema_ok(db):
            raise _RequestError('请选择有效的搜索索引。')
        db.execute('SELECT id, chat, chat_name, local_id, shard, type, sender, create_time, '
                   'content, sort_seq FROM messages LIMIT 0')
        db.execute('SELECT chat, chat_name, last_summary, last_time, max_sort_seq, '
                   'max_local_id, msg_count FROM chat_state LIMIT 0')
        meta = dict(db.execute("SELECT key, value FROM meta WHERE key IN ('account', 'last_build')"))
        if any(v is not None and not isinstance(v, str) for v in meta.values()):
            raise _RequestError('索引信息无效。')
        label = (meta.get('account') or '').strip()
        account = {'id': _digest(os.path.normcase(str(path)), label),
                   'name': label or str(Path(path.parent.name) / path.name), 'path': str(path)}
        yield db, account, meta.get('last_build') or ''


def _accounts(paths):
    _require(isinstance(paths, list))
    default = search_index.default_index_path()
    accounts, seen, missing = [], set(), 0
    for value in ([default] if os.path.isfile(default) else []) + paths:
        try:
            path = _path(value)
            if path in seen:
                continue
            seen.add(path)
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
            if stat.st_ino and identity in seen:
                continue
            seen.add(identity)
            with _index(path) as (_, account, _):
                accounts.append(account)
        except (OSError, RuntimeError, ValueError, sqlite3.Error, _RequestError):
            missing += 1
    # 文件名和直接父目录仍重名时才补上更完整的来源。
    names = Counter(a['name'] for a in accounts)
    for account in accounts:
        if names[account['name']] > 1:
            account['name'] += ' · ' + account['path']
    return {'accounts': accounts, 'missing': missing}


_SCHEMA = '''CREATE TABLE IF NOT EXISTS reports(
    account TEXT, chat TEXT, sort_seq INTEGER, shard TEXT, local_id INTEGER,
    generated INTEGER, through INTEGER, count INTEGER, width INTEGER, height INTEGER,
    png BLOB NOT NULL, PRIMARY KEY(account, chat))'''


@contextmanager
def _progress(directory, write, index_path):
    root = directory or os.environ.get('WECHATCLI_DIGEST_DIR') or Path(app_support_dir()) / 'digest'
    path = (Path(root).expanduser() / 'reports.db').absolute()
    if path.exists():
        if index_path is not None and path.samefile(index_path):
            raise _RequestError('进度文件不能与索引相同。')
    elif not write:
        yield None
        return
    if write:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    uri = path.as_uri() + ('?mode=rwc' if write else '?mode=ro')
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA trusted_schema=OFF')
        # 空库初始化与生成事务分开，首次出图失败后仍可查询空进度。
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
            if not write:
                yield None
                return
            db.execute(_SCHEMA)
        if write:
            # 先取得写锁再读游标，跨进程也不会同时提交同一批消息给服务。
            db.execute('BEGIN IMMEDIATE')
        yield db


def _chat_progress(state, account):
    progress = {}
    if state is not None:
        for chat, generated, through in state.execute(
                'SELECT chat, generated, through FROM reports WHERE account=?', (account,)):
            progress[chat] = generated, through
    return progress


def _chats(index, state, account):
    progress = _chat_progress(state, account)
    # 会话表可能没有时间，或最后一条是未被索引的媒体。
    rows = index.execute('''
        WITH latest AS (
            SELECT chat, chat_name, max(create_time) AS stamp FROM messages GROUP BY chat
        )
        SELECT chat, coalesce(nullif(s.chat_name, ''), nullif(m.chat_name, ''), chat),
               max(coalesce(s.last_time, 0), coalesce(m.stamp, 0)) AS last
        FROM chat_state s LEFT JOIN latest m USING(chat)
        UNION ALL
        SELECT chat, coalesce(nullif(chat_name, ''), chat), stamp FROM latest
        WHERE NOT EXISTS (SELECT 1 FROM chat_state s WHERE s.chat=latest.chat)
        ORDER BY 3 DESC, 1
    ''')
    chats = []
    for chat, name, last in rows:
        generated, through = progress.get(chat, (0, 0))
        chats.append(dict(id=chat, name=name, group=chat.endswith('@chatroom'),
                          last=last, generated=generated, through=through))
    return chats


def _scope(req):
    """沿用旧增量进度；回看按账号、指定范围另存，绝不冲掉日常进度。"""
    account = req.get('account')
    mode = req.get('mode', 'incremental')
    hours = req.get('hours', 24)
    _require(isinstance(account, str) and account)
    _require((type(hours) is int and hours in (0, 1, 3, 12, 24, 72, 168))
             or (type(hours) is float and hours == 0.5))
    if mode == 'custom':
        start, end = req.get('start'), req.get('end')
        _require(type(start) is int and type(end) is int and 0 <= start < end <= 253402300799)
        return f'{account}/custom/{start}/{end}', start, end
    _require('start' not in req)
    if mode == 'recent':
        end = req.get('end', int(time.time()) + 1)
        _require(type(end) is int and 0 < end <= 253402300799)
        start = end - 1 - int(hours * 3600) if hours else None
        return f'{account}/recent/{hours}', start, end
    _require(mode == 'incremental' and 'end' not in req)
    start = int(time.time()) - int(hours * 3600) if hours else None
    return account, start, None


def _batch(index, chat, previous, limit, start, end):
    index.create_function('is_plain', 1, _plain)
    sql = '''SELECT sort_seq, shard, local_id, create_time, sender, content, chat_name,
                    (SELECT chat_name FROM chat_state WHERE chat = m.sender) AS display_name
             FROM messages m WHERE chat=? AND type IN ('文本','text','1') AND is_plain(content)'''
    args = [chat]
    if previous is not None:
        sql += ' AND (sort_seq, shard, local_id) > (?, ?, ?)'
        args.extend(previous[key] for key in ('sort_seq', 'shard', 'local_id'))
    if start is not None:
        sql += ' AND create_time >= ?'
        args.append(start)
    if end is not None:
        sql += ' AND create_time < ?'
        args.append(end)
    sql += ' ORDER BY sort_seq, shard, local_id LIMIT ?'
    rows = [dict(r) for r in index.execute(sql, args + [limit + 1])]
    for row in rows:
        sender = row['sender']
        # 旧索引可能只有内部 ID。可精确关联显示名时才补全，绝不靠对话次序猜人。
        label = row.pop('display_name') or (row['chat_name'] if sender == chat else '')
        row['sender'] = nickname(label, sender) or nickname(sender)
    return rows


def _messages(rows, chat, name):
    # 只发送时间、微信昵称和文字，内部账号、原始行号、群标识和本地路径不进入请求。
    group_names = {name, chat} if chat.endswith('@chatroom') else set()
    if group_names:
        group_names.update(r.get('chat_name') for r in rows if r.get('chat_name'))
    markers = [r'wxid_[a-z0-9_.-]+', r'(?<![a-z0-9_.-])[a-z0-9_.-]+@chatroom']
    private = re.compile('|'.join(markers + [re.escape(s) for s in sorted(group_names, key=len, reverse=True) if s]), re.I)
    return [dict(time=time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r['create_time'])),
                 sender=nickname(r['sender']), text=private.sub('[已隐藏]', r['content'].strip()))
            for r in rows]


def _render(name, group, start, end, count, summary, through):
    png = digest_poster.render_png(name, start, end, count, summary, is_group=group)
    # 复用海报模块已有的解码器，校验完整性和实际尺寸后才允许保存。
    if not isinstance(png, bytes) or not png.endswith(b'\0\0\0\0IEND\xaeB`\x82'):
        raise digest_poster.PosterError('小报图片不完整。')
    with digest_poster.Image.open(io.BytesIO(png), formats=['PNG']) as image:
        width, height = image.size
        image.verify()
    with digest_poster.Image.open(io.BytesIO(png), formats=['PNG']) as image:
        image.load()
    return dict(png=png, width=width, height=height, count=count,
                generated=int(time.time()), through=through)


def _report(row):
    if row is None:
        return None
    result = {k: row[k] for k in ('width', 'height', 'count', 'generated', 'through')}
    result['png'] = base64.b64encode(row['png']).decode('ascii')
    return result


def _demo(req):
    sample = req.get('sample')
    _require(req.get('chat') in ('market', 'lin', 'book') and isinstance(sample, dict))
    _require(isinstance(sample.get('name'), str) and isinstance(sample.get('group'), bool)
             and type(sample.get('count')) is int and isinstance(sample.get('overview'), list)
             and isinstance(sample.get('topics'), list))
    # 没有起止参数的示例仍可独立生成。选择回看时，示例也要展示相应的时段。
    now = int(time.time())
    _, start, end = _scope(req)
    end = min(end - 1, now) if end is not None and req.get('mode') != 'custom' else (end - 1 if end else now)
    start = start if start is not None else end - 86400
    summary = {k: sample[k] for k in ('overview', 'topics')}
    row = _render(sample['name'], sample['group'], start, end, sample['count'], summary, end)
    return dict(status='created', more=False, report=_report(row))


def _previous(state, account_id, chat):
    if state is None:
        return None
    return state.execute('SELECT * FROM reports WHERE account=? AND chat=?',
                         (account_id, chat)).fetchone()


def _generate(req, state, scope, name, previous, rows, progress):
    if not rows:
        return dict(status='empty', more=False, report=_report(previous))
    chat, limit = req['chat'], req['limit']
    more = len(rows) > limit
    rows = rows[:limit]
    config = dict(req['config'], is_group=chat.endswith('@chatroom'))
    options = {'attachments': req['attachments']} if 'attachments' in req else {}
    if progress:
        options['progress'] = progress
    summary = digest_providers.summarize(config, _messages(rows, chat, name), **options)
    times = [r['create_time'] for r in rows]
    last = rows[-1]
    row = _render(name, chat.endswith('@chatroom'), min(times), max(times),
                  len(rows), summary, times[-1])
    state.execute('''INSERT OR REPLACE INTO reports
        (account, chat, sort_seq, shard, local_id, generated, through, count, width, height, png)
        VALUES (:account, :chat, :sort_seq, :shard, :local_id, :generated, :through,
                :count, :width, :height, :png)''',
        dict(row, account=scope, chat=chat, sort_seq=last['sort_seq'],
             shard=last['shard'], local_id=last['local_id']))
    result = dict(status='created', more=more, report=_report(row))
    if 'attachments' in req:
        result['images_sent'] = len(req['attachments'])
    return result


def _live(req, directory, read, progress):
    if read is None:
        from .digest_session import read
    op = req['op']
    if op == 'live_accounts':
        return read(dict(op=op))
    key = req.get('account')
    _require(isinstance(key, str) and key.startswith('wechat:'))
    scope, start, end = _scope(req)
    with _progress(directory, op == 'generate', None) as state:
        if op == 'chats':
            data = read(dict(op=op, account=key))
            progress = _chat_progress(state, scope)
            for chat in data['chats']:
                chat['generated'], chat['through'] = progress.get(chat['id'], (0, 0))
            return data
        previous = _previous(state, scope, req['chat'])
        if op == 'report':
            if not any(a['id'] == key for a in read(dict(op='live_accounts'))['accounts']):
                raise LiveError('微信账号已断开，请重新选择。')
            return dict(report=_report(previous))
        after = None if previous is None else [previous[k] for k in ('sort_seq', 'shard', 'local_id')]
        # 实时模式必须成功读取所选会话，出错绝不回退到本地索引或旧图。
        data = read(dict(op='batch', account=key, chat=req['chat'], after=after,
                         start=None if previous is not None and key == scope else start,
                         end=end, limit=req['limit']))
        if data['account']['id'] != key:
            raise LiveError('读取期间微信账号已变化，已停止生成。')
        result = _generate(req, state, scope, data['name'], previous, data['rows'], progress)
        return dict(result, updated=data['updated'])


def _run(req, directory, read, progress):
    _require(isinstance(req, dict))
    op = req.get('op')
    if 'attachments' in req or 'images_confirmed' in req:
        images = req.get('attachments')
        _require(op == 'generate' and req.get('images_confirmed') is True
                 and ':demo:' not in (req.get('account'), req.get('path'))
                 and isinstance(images, list) and 1 <= len(images) <= 3)
        decoded = []
        for item in images:
            _require(isinstance(item, str) and 0 < len(item) <= 2796204)
            try:
                raw = base64.b64decode(item, validate=True)
            except ValueError:
                raise _RequestError('截图编码无效，请重新选择。') from None
            _require(0 < len(raw) <= 2 * 1024 * 1024)
            decoded.append(raw)
        req = dict(req, attachments=decoded)
    if op == 'live_accounts':
        return _live(req, directory, read, progress)
    if op == 'accounts':
        return _accounts(req.get('paths', []))
    _require(op in ('chats', 'generate', 'report'))
    if ':demo:' in (req.get('account'), req.get('path')):
        _require(op == 'generate' and req['account'] == req['path'] == ':demo:')
        return _demo(req)
    account_id, chat = req.get('account'), req.get('chat')
    if op != 'chats':
        _require(isinstance(chat, str) and chat)
    if op == 'generate':
        limit = req.get('limit')
        _require(type(limit) is int and 1 <= limit <= MAX_MESSAGES and isinstance(req.get('config'), dict))

    if req.get('path') == LIVE_PATH:
        return _live(req, directory, read, progress)

    # 生成时先验证来源，再锁定进度；调用服务前释放索引快照。
    scope, start, end = _scope(req)
    path = _path(req.get('path'))
    with ExitStack() as stack:
        with _index(path) as (index, account, updated):
            if account_id != account['id']:
                raise _RequestError('索引账号已变化，请重新选择。')
            state = stack.enter_context(_progress(directory, op == 'generate', path))
            if op == 'chats':
                return dict(chats=_chats(index, state, scope), updated=updated)
            previous = _previous(state, scope, chat)
            if op == 'report':
                return dict(report=_report(previous))
            if previous is not None and scope == account_id:
                start = None
            rows = _batch(index, chat, previous, limit, start, end)
            info = index.execute('SELECT chat_name FROM chat_state WHERE chat=?', (chat,)).fetchone()
            name = (info and info[0]) or (rows and rows[0]['chat_name']) or chat
        return _generate(req, state, scope, name, previous, rows, progress)


def handle(request, *, progress_dir=None, read=None, progress=None):
    """处理一条请求，允许注入本地进度目录和已有的消息读取器。"""
    try:
        return dict(ok=True, **_run(request, progress_dir, read, progress))
    except (_RequestError, LiveError) as exc:
        return dict(ok=False, error=str(exc))
    except digest_providers.ProviderError as exc:
        if str(exc) == '摘要服务请求超时。':
            return dict(ok=False, error='等待首字超时，摘要服务在 180 秒内未返回正文。')
        if str(exc) == '摘要服务流式响应意外中断。':
            return dict(ok=False, error='摘要生成中断，请重试。')
        return dict(ok=False, error='摘要服务调用失败，请检查服务配置后重试。')
    except digest_poster.PosterError:
        return dict(ok=False, error='无法生成小报，请检查内容和中文字体。')
    except sqlite3.Error:
        return dict(ok=False, error='索引或进度不可用，请检查文件或稍后重试。')
    except Exception:
        return dict(ok=False, error='处理失败，请检查输入后重试。')


def _streaming(request):
    return isinstance(request, dict) and request.get('op') == 'generate' and request.get('stream') is True


def _stream(request, write):
    # 进度仅发送数字，不转发模型原文。最后一行仍是完整的原有应答。
    def send(item):
        write((json.dumps(item, separators=(',', ':'), allow_nan=False) + '\n').encode('ascii'))

    def progress(batch, chars, seconds):
        send(dict(progress=dict(batch=batch, chars=chars, seconds=seconds)))

    send(handle(request, progress=progress))


def main():
    output = sys.stdout.buffer

    def write(data):
        output.write(data)
        output.flush()

    with redirect_stdout(io.StringIO()):
        try:
            request = json.loads(sys.stdin.buffer.readline())
            if _streaming(request):
                return _stream(request, write)
            response = handle(request)
            line = json.dumps(response, separators=(',', ':'), allow_nan=False)
        except Exception:
            line = json.dumps(dict(ok=False, error='无法处理请求数据。'))
    print(line, flush=True)


def serve(port=8756):
    """本机 HTTP 上游 API：POST 与 stdin 相同的 JSON，返回同样的应答结构。"""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = 'wechatcli-digest'

        def log_message(self, *args):
            pass

        def _reply(self, code, payload):
            raw = json.dumps(payload, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == '/health':
                return self._reply(200, {'ok': True})
            self._reply(404, {'ok': False, 'error': '不支持此接口。'})

        def do_POST(self):
            if self.path not in ('/', '/api'):
                return self._reply(404, {'ok': False, 'error': '不支持此接口。'})
            try:
                length = int(self.headers.get('Content-Length', ''))
            except ValueError:
                return self._reply(400, {'ok': False, 'error': '无法处理请求数据。'})
            if not 0 < length <= 9 * 1024 * 1024:
                return self._reply(413, {'ok': False, 'error': '请求数据无效或过大。'})
            try:
                request = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeDecodeError):
                return self._reply(400, {'ok': False, 'error': '无法处理请求数据。'})
            if _streaming(request):
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson')
                self.send_header('Connection', 'close')
                self.end_headers()
                with lock:
                    return _stream(request, self.wfile.write)
            with lock:
                response = handle(request)
            self._reply(200, response)

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print('小报上游 API：http://127.0.0.1:%d' % server.server_port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    main()
