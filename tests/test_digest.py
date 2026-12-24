"""对话小报离线契约测试，只创建临时合成索引。"""

import base64
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from wechatcli import digest, digest_poster, digest_providers, search_index


NOW = 1750000000
CHAT = '123456@chatroom'
SUMMARY = {'overview': ['选了第一章。'], 'topics': [
    {'title': '先读哪一章', 'focus': '第一章更适合入门。',
     'views': [{'name': '小满', 'text': '觉得开篇的例子好懂。'}], 'conclusion': ''}]}
CONFIG = {'provider': 'openai', 'base_url': '', 'api_key': 'key-not-for-disk', 'model': ''}


class DigestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / '测试 #%索引' / 'index.db'
        self.state = self.root / 'state'
        self.mock(patch.dict(os.environ, WECHATCLI_INDEX_PATH=str(self.path),
                            WECHATCLI_DIGEST_DIR=str(self.state)))
        self.mock(patch.object(digest.time, 'time', return_value=NOW))
        self.provider = self.mock(patch.object(digest_providers, 'summarize', return_value=SUMMARY))
        buf = io.BytesIO()
        digest_poster.Image.new('RGB', (40, 60), 'blue').save(buf, format='PNG')
        self.png = buf.getvalue()
        self.real_render = digest_poster.render_png
        self.render = self.mock(patch.object(digest_poster, 'render_png', return_value=self.png))

    def mock(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def index(self, account='合成账号', path=None):
        path = path or self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            search_index._create_schema(db)
            db.executemany('INSERT INTO meta VALUES (?,?)', [
                ('schema_version', search_index.SCHEMA_VERSION), ('last_build', '测试时间')])
            if account:
                db.execute("INSERT INTO meta VALUES ('account',?)", (account,))
            db.execute('INSERT INTO chat_state(chat,chat_name,last_summary) VALUES (?,?,?)',
                       (CHAT, '阅读小组', '私密的会话预览'))
        return digest.handle({'op': 'accounts', 'paths': [str(path)]})['accounts'][-1]

    def add(self, text, seq=1, *, local=None, shard='a', sender='wxid_one', kind='文本',
            chat=CHAT, when=NOW, path=None):
        with closing(sqlite3.connect(path or self.path)) as db, db:
            db.execute(search_index._UPSERT_SQL, (chat, '索引会话', seq if local is None else local,
                       shard, kind, sender, when, text, seq))

    def call(self, source, op='generate', **changes):
        req = dict(op=op, account=source['id'], path=source['path'], chat=CHAT,
                   limit=500, hours=0, config=CONFIG)
        req.update(changes)
        return digest.handle(req)

    def test_confirmed_images_forwarded_only_with_text(self):
        account = self.index()
        encoded = base64.b64encode(self.png).decode('ascii')
        opts = dict(attachments=[encoded], images_confirmed=True)
        self.assertEqual(self.call(account, **opts)['status'], 'empty')
        self.add('参考这张图')
        for bad in ({'attachments': [encoded]}, {'images_confirmed': True},
                    dict(opts, attachments=['???']), dict(opts, attachments=[encoded]*4)):
            self.assertFalse(self.call(account, **bad)['ok'])
        self.provider.assert_not_called()
        response = self.call(account, **opts)
        self.assertEqual(response['images_sent'], 1)
        self.assertEqual(self.provider.call_args.kwargs, {'attachments': [self.png]})
        self.assertNotIn(encoded, json.dumps(self.provider.call_args.args))

    def test_discovery(self):
        self.assertEqual(digest.handle({'op': 'accounts'}), {'ok': True, 'accounts': [], 'missing': 0})
        self.assertFalse(self.path.exists())
        source = self.index()
        self.assertEqual(source['name'], '合成账号')
        self.assertTrue(source['id'])
        other = self.index(None, self.root / '第二个' / 'index.db')
        self.assertIn('第二个', other['name'])
        wrong = self.root / 'wrong.db'
        with closing(sqlite3.connect(wrong)) as db:
            db.execute('CREATE TABLE messages(content)')
        absent = self.root / 'absent.db'
        paths = [str(self.path), other['path'], str(wrong), str(absent), other['path']]
        self.assertEqual(digest.handle(dict(op='accounts', paths=paths)),
                         dict(ok=True, accounts=[source, other], missing=2))
        self.assertFalse(absent.exists())
        self.assertFalse(self.state.exists())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE meta SET value='0' WHERE key='schema_version'")
        self.assertFalse(self.call(source, 'chats')['ok'])

    def test_incremental_privacy_and_ties(self):
        src = self.index()
        self.add('过期', 0, when=NOW - 86401)
        self.add('  第一条 ', 1, when=NOW - 86400)
        self.add('第二条', 1, local=2, sender='另一个人', kind='text', when=NOW - 10)
        self.add('第三条', 1, shard='b', kind=1, when=NOW - 20)
        self.add('   \t\n', 2, local=3)
        self.add('媒体', 3, local=4, kind='图片')
        self.add('转发：<msg><img/></msg>', 4, local=5)
        self.add('&lt;xml&gt;内容&lt;/xml&gt;', 5, local=6)
        self.add('其他会话', chat='private')
        before = self.path.read_bytes()
        self.assertIsNone(self.call(src, 'report')['report'])
        chats = self.call(src, 'chats')
        self.assertEqual(chats['updated'], '测试时间')
        self.assertEqual(chats['chats'][0], dict(id=CHAT, name='阅读小组', group=True,
                                                 last=NOW, generated=0, through=0))
        self.assertNotIn('私密', str(chats))
        first = self.call(src, limit=2, hours=24)
        self.assertEqual(first, dict(ok=True, status='created', more=True, report=dict(
            png=base64.b64encode(self.png).decode(), width=40, height=60,
            generated=NOW, through=NOW - 10, count=2)))
        config, batch = self.provider.call_args.args
        self.assertEqual(config, dict(CONFIG, is_group=True))
        self.assertEqual([r['text'] for r in batch], ['第一条', '第二条'])
        self.assertEqual([r['sender'] for r in batch], ['', '另一个人'])
        self.assertEqual(set(batch[0]), {'time', 'sender', 'text'})
        for private in [CHAT, 'wxid_one', '成员', '阅读小组', '索引会话', '合成账号']:
            self.assertNotIn(private, str(batch))
        self.render.assert_called_once_with('阅读小组', NOW - 86400, NOW - 10, 2, SUMMARY, is_group=True)
        second = self.call(src, limit=1, hours=72)
        self.assertFalse(second['more'])
        self.assertEqual(second['report']['through'], NOW - 20)
        self.assertEqual(self.provider.call_args.args[1][0]['sender'], batch[0]['sender'])
        self.assertEqual(self.call(src), dict(ok=True, status='empty', more=False, report=second['report']))
        self.assertEqual(self.provider.call_count, 2)
        self.assertEqual(self.call(src, 'report')['report'], second['report'])
        self.assertEqual(self.call(src, 'chats')['chats'][0]['through'], NOW - 20)
        self.assertEqual(self.path.read_bytes(), before)
        self.add('阅读小组 wxid_private 123456@chatroom', 6, when=NOW - 200 * 3600)
        self.assertEqual(self.call(src, hours=168)['report']['through'], NOW - 200 * 3600)
        self.assertEqual(self.provider.call_args.args[1][0]['text'], '[已隐藏] [已隐藏] [已隐藏]')
        for file in self.state.iterdir():
            self.assertNotIn(CONFIG['api_key'].encode(), file.read_bytes())
            self.assertNotIn('第一条'.encode(), file.read_bytes())

    def test_cursor_each_tie_and_single_saved_image(self):
        src = self.index()
        for shard, local, text in [('b', 1, '丙'), ('a', 2, '乙'), ('a', 1, '甲')]:
            self.add(text, seq=0, shard=shard, local=local)
        for i, expected in enumerate('甲乙丙'):
            result = self.call(src, limit=1)
            self.assertEqual(result['status'], 'created')
            self.assertEqual(result['more'], i < 2)
            self.assertEqual(self.provider.call_args.args[1][0]['text'], expected)
        self.assertEqual(self.call(src, limit=1)['status'], 'empty')
        with closing(sqlite3.connect(self.state / 'reports.db')) as db:
            rows = db.execute('SELECT sort_seq, shard, local_id, png FROM reports').fetchall()
            self.assertEqual(rows, [(0, 'b', 1, self.png)])

    def test_isolation(self):
        src = self.index()
        other = self.index('乙', self.root / 'other.db')
        self.add('甲')
        self.add('私聊', chat='private')
        self.add('乙的消息', path=other['path'])
        self.assertEqual(self.call(src)['status'], 'created')
        self.assertIsNone(self.call(other, 'report')['report'])
        self.assertIsNone(self.call(src, 'report', chat='private')['report'])
        self.assertEqual(self.call(src, chat='private')['status'], 'created')
        self.assertFalse(self.render.call_args.kwargs['is_group'])
        self.assertEqual(self.call(other)['status'], 'created')
        self.assertFalse(self.call(src, path=other['path'])['ok'])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE meta SET value='新账号' WHERE key='account'")
        self.assertFalse(self.call(src, 'report')['ok'])
        new = digest.handle({'op': 'accounts'})['accounts'][0]
        self.assertNotEqual(src['id'], new['id'])
        self.assertIsNone(self.call(new, 'report')['report'])
        self.assertEqual(self.provider.call_count, 3)

    def test_failure_and_retry(self):
        src = self.index()
        self.add('秘密消息', when=NOW - 86401)
        self.assertEqual(self.call(src, hours=24), dict(ok=True, status='empty', more=False, report=None))
        self.provider.assert_not_called()
        self.provider.side_effect = digest_providers.ProviderError('秘密消息 ' + str(self.path) + CONFIG['api_key'])
        result = self.call(src)
        self.assertFalse(result['ok'])
        for private in ('秘密消息', str(self.path), CONFIG['api_key']):
            self.assertNotIn(private, result['error'])
        self.provider.side_effect = digest_providers.ProviderError('摘要服务请求超时。')
        self.assertIn('超时', self.call(src)['error'])
        self.provider.side_effect = None
        saved = self.call(src)['report']
        self.add('下一条', 2)
        for invalid in (b'', self.png[:30], self.png[:-1], b'not png'):
            self.render.return_value = invalid
            self.assertFalse(self.call(src)['ok'])
            self.assertEqual(self.call(src, 'report')['report'], saved)
        self.render.return_value = self.png
        self.assertEqual(self.call(src)['report']['through'], NOW)
        self.assertEqual(self.call(src)['status'], 'empty')

    def test_first_error_and_injected_directory(self):
        src = self.index()
        self.add('第一条')
        self.render.side_effect = digest_poster.PosterError('内部异常')
        self.assertFalse(self.call(src)['ok'])
        self.assertEqual(self.call(src, 'report'), dict(ok=True, report=None))
        self.assertEqual(self.call(src, 'chats')['chats'][0]['generated'], 0)
        self.render.side_effect = None
        req = dict(op='generate', account=src['id'], path=src['path'], chat=CHAT,
                   limit=1, hours=0, config=CONFIG)
        directory = self.root / 'injected'
        self.assertEqual(digest.handle(req, progress_dir=directory)['status'], 'created')
        self.assertEqual(digest.handle(req, progress_dir=directory)['status'], 'empty')
        self.assertIsNone(self.call(src, 'report')['report'])

    def test_wal_updates_and_read_only(self):
        src = self.index()
        with closing(sqlite3.connect(self.path)) as writer:
            search_index._configure(writer)
            self.add('新增')
            with digest._index(self.path) as (index, _, _):
                with self.assertRaises(sqlite3.OperationalError):
                    index.execute('DELETE FROM messages')
            self.assertEqual(self.call(src)['status'], 'created')
            self.add('第二次增量', 2)
            self.assertEqual(self.call(src)['status'], 'created')
            self.assertEqual(self.provider.call_args.args[1][0]['text'], '第二次增量')

    def test_bad_parameters(self):
        src = self.index()
        self.add('测试')
        for key, values in [('hours', [True, 0.25, 24.0, '24']), ('limit', [False, 0, 5001, 1.0]),
                            ('path', [':demo:', 'relative']), ('config', [None, []])]:
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertFalse(self.call(src, **{key: value})['ok'])
        self.provider.assert_not_called()

    def test_custom_interval_and_incremental_are_independent(self):
        src = self.index()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO chat_state(chat,chat_name,last_summary) VALUES (?,?,?)',
                       ('wxid_one', '木棉', ''))
        for n, offset in enumerate((-1900, -1800, -601, -600, 0, 1), start=1):
            self.add(str(offset), n, when=NOW + offset)
        custom = dict(mode='custom', start=NOW - 1800, end=NOW - 600, limit=1)
        first = self.call(src, **custom)
        self.assertTrue(first['more'])
        row = self.provider.call_args.args[1][0]
        self.assertEqual((row['sender'], row['text']), ('木棉', '-1800'))
        self.assertIsNone(self.call(src, 'report')['report'])
        self.assertEqual(self.call(src, **custom)['report']['through'], NOW - 601)
        self.assertEqual(self.call(src, **custom)['status'], 'empty')
        self.assertEqual(self.call(src, 'report', **custom)['report']['through'], NOW - 601)
        recent = dict(mode='recent', hours=0.5, end=NOW + 1)
        self.assertEqual(self.call(src, **recent)['report']['count'], 4)
        self.assertEqual([r['text'] for r in self.provider.call_args.args[1]],
                         ['-1800', '-601', '-600', '0'])
        self.assertEqual(self.call(src, **recent)['status'], 'empty')
        self.assertEqual(self.call(src)['report']['count'], 6)
        self.assertEqual(self.call(src, 'report', **custom)['report']['through'], NOW - 601)

    def test_invalid_windows_fail_before_summary(self):
        src = self.index()
        self.add('不发送')
        for opts in (dict(mode='custom', start=1), dict(mode='custom', start=1, end=1),
                     dict(mode='custom', start=True, end=2), dict(mode='custom', start=5, end=4),
                     dict(mode='custom', start=0, end='1'), dict(mode='recent', end=0),
                     dict(mode='other'), dict(start=1, end=2)):
            self.assertFalse(self.call(src, **opts)['ok'])
        self.provider.assert_not_called()

    def test_concurrent(self):
        src = self.index()
        self.add('只发一次')
        barrier = threading.Barrier(2)

        def generate():
            barrier.wait(timeout=5)
            return self.call(src)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(generate) for _ in range(2)]
            self.assertCountEqual([f.result()['status'] for f in results], ['created', 'empty'])
        self.provider.assert_called_once()

    def test_demo(self):
        demo = dict(op='generate', path=':demo:', account=':demo:', chat='market',
                    sample=dict(SUMMARY, name='演示', group=True, count=12))
        with patch.object(digest, '_index') as index, patch.object(digest, '_progress') as progress:
            for chat in ('market', 'lin', 'book'):
                self.assertEqual(digest.handle(dict(demo, chat=chat))['status'], 'created')
            for changes in [dict(chat='other'), dict(path='no'), dict(account='no'), dict(sample={})]:
                self.assertFalse(digest.handle(dict(demo, **changes))['ok'])
            index.assert_not_called()
            progress.assert_not_called()
        self.provider.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_real_demo_png(self):
        self.render.side_effect = self.real_render
        req = dict(op='generate', path=':demo:', account=':demo:', chat='book',
                   sample=dict(SUMMARY, name='演示阅读', group=True, count=8))
        result = digest.handle(req)
        self.assertTrue(result['ok'], result.get('error'))
        self.assertFalse(result['more'])
        report = result['report']
        self.assertEqual(report['count'], 8)
        raw = base64.b64decode(report['png'], validate=True)
        with digest_poster.Image.open(io.BytesIO(raw)) as image:
            self.assertEqual(image.format, 'PNG')
            self.assertEqual(image.size, (report['width'], report['height']))
            image.verify()
        self.assertFalse(self.state.exists())
        self.provider.assert_not_called()

    def test_stdio_without_eof(self):
        for line in (b'{"op":"accounts"}\n', b'bad json\n'):
            with subprocess.Popen([sys.executable, '-B', '-X', 'utf8', '-m', 'wechatcli.digest'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                proc.stdin.write(line)
                proc.stdin.flush()
                try:
                    self.assertEqual(proc.wait(timeout=5), 0)
                finally:
                    proc.kill()
                output = proc.stdout.read()
                self.assertEqual(len(output.splitlines()), 1)
                self.assertEqual(json.loads(output)['ok'], line.startswith(b'{'))
                self.assertEqual(proc.stderr.read(), b'')
