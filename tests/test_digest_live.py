"""用可变的合成会话验证桌面实时拉取；不打开微信，不调用任何真实服务。"""

import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from wechatcli import cli, digest, digest_live, digest_poster, digest_providers, digest_session


GROUP = '456@chatroom'
OTHER = 'wxid_other'
NOW = 1798099200
ROOT = Path(__file__).resolve().parents[1]


class SyntheticReader:
    """与项目公开方法一致：旧页按序号降序，增量升序，相同序号按分片顺序。"""

    def __init__(self, name='合成账号一'):
        self.account = name
        self.names = {GROUP: '市集筹备', OTHER: '同事备注', 'wxid_author': '备注一', 'wxid_me': '我'}
        self.rows = {GROUP: [], OTHER: []}
        self.calls = []

    def get_sessions(self, limit):
        self.calls.append(('sessions',))
        return [dict(username=k, last_time=rows[-1]['create_time'] if rows else 0,
                     summary='不应返回给前端的原文') for k, rows in self.rows.items()][:limit]

    def nickname_map(self, refresh=False):
        return self.names

    def get_group_members(self, chat):
        if chat != GROUP:
            raise AssertionError('只能读取当前群的成员')
        return [dict(username='wxid_author', nick_name='小禾', remark='备注一'),
                dict(username='wxid_friend', nick_name='阿川', remark='联系人备注')]

    def get_self_info(self):
        return dict(username='wxid_me', nick_name='南风', remark='我')

    def search_contact(self, query):
        return [dict(username='other_' + query, nick_name='错误的模糊匹配'),
                dict(username=OTHER, nick_name='小满', remark='同事备注')]

    def add(self, text, seq, *, chat=GROUP, stamp=NOW, shard='a', local=None, kind='文本',
            sender='wxid_author'):
        self.rows[chat].append(dict(type=kind, content=text, sender_username=sender,
                                    create_time=stamp, sort_seq=seq, shard=shard,
                                    local_id=seq if local is None else local))

    def _sorted(self, chat, order):
        return sorted(self.rows[chat], key=lambda m: (order * m['sort_seq'],
                      ('b', 'a').index(m['shard']), m['local_id']))

    def get_messages_before(self, chat, before=None, limit=50):
        self.calls.append(('history', chat, before, limit))
        rows = self._sorted(chat, -1)
        start = 0
        if before is not None:
            start = [(m['sort_seq'], m['shard'], m['local_id']) for m in rows].index(before) + 1
        return rows[start:start + limit]

    def get_new_messages(self, chat, since_seq=0, limit=200):
        self.calls.append(('new', chat, since_seq, limit))
        return [m for m in self._sorted(chat, 1) if m['sort_seq'] > since_seq][:limit]


class DigestLiveTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.first = SyntheticReader()
        self.other = SyntheticReader('合成账号二')
        self.readers = digest_live.Readers(self.first, self.other)
        self.read = Mock(wraps=self.readers)
        self.accounts = self.readers({'op': 'live_accounts'})['accounts']
        self.primary = self.accounts[0]['id']
        self.enable(patch.object(digest.time, 'time', return_value=NOW))
        self.provider = self.enable(patch.object(digest_providers, 'summarize', return_value={
             'overview': ['时间不变。'], 'topics': [dict(title='市集场地', focus='雨天如何开市？',
                                                     views=[dict(name='小禾', text='提议进厅。')], conclusion='')]}))
        buf = io.BytesIO()
        digest_poster.Image.new('RGB', (12, 16), 'white').save(buf, 'PNG')
        self.poster = self.enable(patch.object(digest_poster, 'render_png', return_value=buf.getvalue()))
        self.index = self.enable(patch.object(digest, '_index', side_effect=AssertionError('不允许读索引')))
        self.addCleanup(self.index.assert_not_called)

    def enable(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def call(self, op='generate', **opts):
        request = dict(op=op, account=self.primary, path=':wechat:', chat=GROUP,
                       hours=24, limit=200, config={'provider': 'openai', 'model': 'offline'})
        request.update(opts)
        return digest.handle(request, read=self.read, progress_dir=self.state)

    def texts(self):
        return [row['text'] for row in self.provider.call_args.args[1]]

    def test_click_rereads_live_reader_instead_of_snapshot(self):
        self.first.add('别的会话', 1, chat=OTHER)
        listing = self.call('chats')
        self.assertTrue(listing['ok'])
        self.assertNotIn('不应返回', str(listing))
        self.assertEqual(self.first.calls, [('sessions',)])
        self.first.add('窗口打开后才到', 1)
        first = self.call()
        self.assertEqual(first['status'], 'created')
        self.assertTrue(first['updated'])
        self.assertEqual(self.texts(), ['窗口打开后才到'])
        self.assertEqual(self.first.calls[-1][:2], ('history', GROUP))
        self.first.add('又一条', 2)
        self.assertEqual(self.call()['status'], 'created')
        self.assertEqual(self.first.calls[-1][:2], ('new', GROUP))
        self.assertEqual(self.texts(), ['又一条'])
        self.assertEqual(self.call()['status'], 'empty')
        self.assertEqual(self.provider.call_count, 2)
        self.assertEqual(self.poster.call_count, 2)
        self.assertFalse(any(OTHER in entry for entry in self.first.calls))
        self.assertFalse(self.other.calls)
        self.assertNotIn('config', str(self.read.call_args_list))
        self.assertNotIn('wxid_author', str(self.provider.call_args_list))
        self.assertNotIn('窗口打开后才到'.encode(), (self.state / 'reports.db').read_bytes())

    def test_real_nicknames_not_remarks_and_unknown_names_stay_blank(self):
        for n, uid in enumerate(('wxid_author', 'wxid_friend', 'wxid_me', 'wxid_author', 'wxid_lost'), 1):
            self.first.add('发言%d' % n, n, sender=uid)
        self.first.names['wxid_lost'] = '私人备注'
        self.assertTrue(self.call()['ok'])
        cfg, rows = self.provider.call_args.args
        self.assertTrue(cfg['is_group'])
        self.assertEqual([r['sender'] for r in rows], ['小禾', '阿川', '南风', '小禾', ''])
        self.first.add('私聊一', 1, chat=OTHER, sender=OTHER)
        self.first.add('私聊二', 2, chat=OTHER, sender='wxid_me')
        self.assertTrue(self.call(chat=OTHER)['ok'])
        cfg, rows = self.provider.call_args.args
        self.assertFalse(cfg['is_group'])
        self.assertEqual([r['sender'] for r in rows], ['小满', '南风'])
        for value in ('备注', 'wxid_', '成员', '错误的模糊匹配'):
            self.assertNotIn(value, str(self.provider.call_args_list))

    def test_live_ranges_and_5000_limit_do_not_change_incremental(self):
        for i, offset in enumerate((-1801, -1800, -60, -1, 0, 1), 1):
            self.first.add('消息%d' % offset, i, stamp=NOW + offset)
        recent = dict(mode='recent', hours=0.5, end=NOW + 1)
        self.assertEqual(self.call(**recent)['report']['count'], 4)
        self.assertEqual(self.texts(), ['消息-1800', '消息-60', '消息-1', '消息0'])
        custom = dict(mode='custom', start=NOW - 60, end=NOW, limit=1)
        self.assertTrue(self.call(**custom)['more'])
        self.assertEqual(self.texts(), ['消息-60'])
        self.assertFalse(self.call(**custom)['more'])
        self.assertEqual(self.texts(), ['消息-1'])
        self.assertEqual(self.call(**custom)['status'], 'empty')
        self.assertIsNone(self.call('report')['report'])
        self.assertEqual(self.call('report', **recent)['report']['count'], 4)
        for i in range(7, 5002):
            self.first.add('消息%d' % i, i)
        self.assertFalse(self.call(limit=5001)['ok'])
        first = self.call(limit=5000)
        self.assertTrue(first['more'])
        self.assertEqual(first['report']['count'], 5000)
        self.assertEqual(self.texts()[-1], '消息5000')
        self.assertEqual(self.call(limit=5000)['report']['count'], 1)
        self.assertEqual(self.texts(), ['消息5001'])

    def test_prefer_own_nicknames_for_group_private_and_self(self):
        for n, uid in enumerate(['wxid_me', 'wxid_author', 'wxid_friend', 'wxid_absent', ''], 1):
            self.first.add('小禾觉得不错。', n, sender=uid)
        self.assertEqual(self.call()['status'], 'created')
        cfg, sent = self.provider.call_args.args
        self.assertTrue(cfg['is_group'])
        self.assertEqual([r['sender'] for r in sent], ['南风', '小禾', '阿川', '', ''])
        self.assertEqual(sent[1]['text'], '小禾觉得不错。')
        self.first.add('你喜欢哪一版？', 1, chat=OTHER, sender='wxid_me')
        self.first.add('我喜欢第一版。', 2, chat=OTHER, sender=OTHER)
        self.assertEqual(self.call(chat=OTHER)['status'], 'created')
        cfg, sent = self.provider.call_args.args
        self.assertFalse(cfg['is_group'])
        self.assertEqual([r['sender'] for r in sent], ['南风', '小满'])
        for forbidden in ('wxid_', '成员', '备注', '错误的模糊匹配'):
            self.assertNotIn(forbidden, str(self.provider.call_args_list))

    def test_five_thousand_and_remaining_message(self):
        for i in range(5001):
            self.first.add(str(i), i)
        self.assertFalse(self.call(limit=5001)['ok'])
        self.provider.assert_not_called()
        first = self.call(limit=5000)
        self.assertTrue(first['more'])
        self.assertEqual(first['report']['count'], 5000)
        self.assertEqual(self.texts(), [str(n) for n in range(5000)])
        self.assertFalse(self.call(limit=5000)['more'])
        self.assertEqual(self.texts(), ['5000'])

    def test_custom_recent_and_incremental_are_distinct(self):
        for i, offset in enumerate([-7 * 86400 - 1, -86400, -1801, -1800, -600, -1, 0, 1]):
            self.first.add(str(offset), i, stamp=NOW + offset)
        self.assertEqual(self.call(limit=1)['status'], 'created')
        self.assertEqual(self.texts(), ['-86400'])
        custom = dict(mode='custom', start=NOW - 1800, end=NOW, limit=2)
        self.assertTrue(self.call(**custom)['more'])
        self.assertEqual(self.texts(), ['-1800', '-600'])
        self.assertFalse(self.call(**custom)['more'])
        self.assertEqual(self.texts(), ['-1'])
        self.assertEqual(self.call('report', **custom)['report']['through'], NOW - 1)
        self.assertEqual(self.call(**custom)['status'], 'empty')
        for hours in (0.5, 1, 3, 12, 24, 72, 168, 0):
            self.assertEqual(self.call(mode='recent', hours=hours, end=NOW + 1)['status'], 'created')
            expected = [str(r['create_time'] - NOW) for r in self.first.rows[GROUP]
                        if (hours == 0 or r['create_time'] >= NOW - hours * 3600) and r['create_time'] <= NOW]
            self.assertEqual(self.texts(), expected)
        self.assertEqual(self.call('report')['report']['through'], NOW - 86400)
        self.assertEqual(self.call()['status'], 'created')
        self.assertEqual(self.texts(), ['-1801', '-1800', '-600', '-1', '0', '1'])

    def test_first_window_backwards_then_unbounded_incremental(self):
        self.first.add('太早', 0, stamp=NOW - 86401)
        self.first.add('边界', 1, stamp=NOW - 86400)
        for n in range(2, 11):
            self.first.add('消息%d' % n, n)
        with patch.object(digest_live, '_PAGE', 3):
            self.assertTrue(self.call(limit=2)['more'])
            self.assertEqual(self.texts(), ['边界', '消息2'])
            self.assertGreater(sum(row[0] == 'history' for row in self.first.calls), 1)
            self.first.add('序号更新但时间较早', 11, stamp=NOW - 90000)
            self.assertFalse(self.call(limit=20)['more'])
            self.assertEqual(self.texts(), ['消息%d' % n for n in range(3, 11)] + ['序号更新但时间较早'])

    def test_same_sequence_split_across_pages_shards_and_runs(self):
        self.first.add('开头', 0)
        for shard in ('b', 'a'):
            for n in range(1, 6):
                self.first.add(shard + str(n), 1, shard=shard, local=n)
        self.first.add('结尾', 2)
        actual = []
        with patch.object(digest_live, '_PAGE', 3):
            for i in range(6):
                r = self.call(hours=0, limit=2)
                self.assertTrue(r['ok'], r.get('error'))
                self.assertEqual(r['more'], i < 5)
                actual.extend(self.texts())
            self.assertEqual(self.call()['status'], 'empty')
        self.assertEqual(actual, ['开头'] + [s + str(i) for s in 'ab' for i in range(1, 6)] + ['结尾'])

    def test_filtered_messages_do_not_count_or_trigger_model(self):
        self.first.add('图片', 1, kind='图片')
        self.first.add('   ', 2)
        self.first.add('<msg><img/></msg>', 3)
        self.assertEqual(self.call()['status'], 'empty')
        self.provider.assert_not_called()
        self.first.add('可以出图', 4)
        self.assertEqual(self.call(limit=1)['report']['count'], 1)
        self.assertEqual(self.texts(), ['可以出图'])

    def test_independent_account_and_chat_cursors(self):
        self.first.add('第一组', 7)
        self.first.add('私聊消息', 7, chat=OTHER)
        self.other.add('第二组', 7)
        for extra, expected in [({}, '第一组'), ({'chat': OTHER}, '私聊消息'),
                                ({'account': self.accounts[1]['id']}, '第二组')]:
            self.assertEqual(self.call(**extra)['status'], 'created')
            self.assertEqual(self.texts(), [expected])
        with closing(sqlite3.connect(self.state / 'reports.db')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM reports').fetchone()[0], 3)
        self.first.account = '已更换'
        self.assertFalse(self.call()['ok'])
        self.assertFalse(self.call('report')['ok'])
        self.assertEqual(self.provider.call_count, 3)

    def test_reader_provider_and_render_failures_retry_same_batch(self):
        self.first.add('已有图', 8)
        before = self.call()['report']
        self.first.add('会重试', 9)
        with patch.object(self.first, 'get_new_messages', side_effect=OSError('敏感内容')):
            failed = self.call()
            self.assertFalse(failed['ok'])
            self.assertIn('刷新失败', failed['error'])
            self.assertNotIn('敏感内容', str(failed))
        self.provider.assert_called_once()
        self.provider.side_effect = digest_providers.ProviderError('失败')
        self.assertFalse(self.call()['ok'])
        self.provider.side_effect = None
        self.poster.side_effect = digest_poster.PosterError('失败')
        self.assertFalse(self.call()['ok'])
        self.poster.side_effect = None
        self.assertEqual(self.call('report')['report'], before)
        self.assertEqual(self.call()['status'], 'created')
        self.assertEqual(self.texts(), ['会重试'])
        self.assertEqual(self.call()['status'], 'empty')

    def test_empty_chat_and_unreadable_history_are_distinct(self):
        self.assertEqual(self.call()['status'], 'empty')
        self.first.add('有消息但历史暂不可用', 10)
        with patch.object(self.first, 'get_messages_before', return_value=[]):
            error = self.call()
        self.assertFalse(error['ok'])
        self.assertNotIn('status', error)
        self.provider.assert_not_called()
        self.assertIsNone(self.call('report')['report'])
        self.assertEqual(self.call()['status'], 'created')
        self.assertEqual(self.call()['status'], 'empty')

    def test_unknown_or_disappearing_chat_is_not_empty(self):
        self.first.rows.pop(GROUP)
        self.assertFalse(self.call()['ok'])
        self.assertFalse(self.call(chat='市集筹备')['ok'])
        self.assertFalse(self.call(account='wechat:invalid')['ok'])
        with patch.object(self.first, 'get_sessions', side_effect=ValueError('内部数据')):
            self.assertFalse(self.call('chats')['ok'])
        self.provider.assert_not_called()

    def test_menu_reuses_current_reader(self):
        with patch.object(cli, '_db', return_value=self.first) as db, \
                patch.object(cli, '_ask', side_effect=['8', '0']), \
                patch.object(digest_session, 'open_desktop', return_value=0) as window, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(cli.menu(), 0)
        db.assert_called_once_with()
        window.assert_called_once_with(self.first)

    def test_local_channel_cross_process_and_disconnect(self):
        def child(request):
            p = subprocess.run([sys.executable, '-B', '-m', 'wechatcli.digest'],
                               input=json.dumps(request) + '\n', capture_output=True,
                               env=env, text=True, cwd=ROOT, timeout=10, check=True)
            self.assertEqual(len(p.stdout.splitlines()), 1)
            return json.loads(p.stdout)

        with digest_session.connected(self.readers, directory=self.state) as link:
            env = dict(os.environ, **link, WECHATCLI_DIGEST_DIR=str(self.state))
            self.assertEqual(child({'op': 'live_accounts'})['accounts'], self.accounts)
            query = dict(op='chats', account=self.primary, path=':wechat:')
            self.assertEqual(len(child(query)['chats']), 2)
            self.first.rows.pop(OTHER)
            self.assertEqual(len(child(query)['chats']), 1)
            self.assertFalse(child(dict(query, account='wechat:wrong'))['ok'])
            self.assertTrue(child(query)['ok'])
        result = child(query)
        self.assertFalse(result['ok'])
        self.assertIn('断开', result['error'])


@unittest.skipUnless(os.getenv('WECHATCLI_TEST_DESKTOP') == '1' and sys.platform == 'darwin',
                     '仅在显式开启的 macOS 原生窗口测试中运行')
class NativeWindowTest(unittest.TestCase):
    def test_refresh_from_window(self):
        self.check_window(http=False)

    def test_stream_from_loopback_api(self):
        self.check_window(http=True)

    def check_window(self, http):
        """真实 TSX 和子进程，消息源及摘要服务均用合成数据。"""
        import threading
        import time
        from http.server import BaseHTTPRequestHandler, HTTPServer

        reader = SyntheticReader()
        reader.add('没有勾选的私聊', 1, chat=OTHER)
        replies = []
        original = digest_live.Readers(reader)
        refreshed = 0

        def source(query):
            nonlocal refreshed
            # 首次打开空群。只在第二次取列表（第一次点击生成）时才交付第一条消息。
            if query['op'] == 'chats':
                refreshed += 1
                if refreshed in (2, 3, 5):
                    reader.add('新消息%d' % (refreshed - 1), refreshed - 1, stamp=int(time.time()))
                if refreshed == 6:
                    raise digest_live.LiveError('读取中断。')
            return original(query)

        class FakeProvider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                rows = json.loads(payload['messages'][-1]['content'])
                replies.append([(m['sender'], m['text']) for m in rows])
                summary = dict(overview=['改到室内。'], topics=[dict(start=1, title='市集地点',
                               focus='下雨了怎么办？', views=[dict(source=1, text='提议改到室内。')],
                               conclusion='')])
                if not payload.get('stream'):
                    return self.send_error(400)
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.end_headers()
                first = len(replies) == 1
                self.wfile.write(b': ping\n\n')
                if first:
                    time.sleep(1.4)
                text = json.dumps(summary, ensure_ascii=False)
                for part in [text[:3], text[3:]]:
                    data = json.dumps({'choices': [{'delta': {'content': part}}]})
                    self.wfile.write(('data: ' + data + '\n\n').encode())
                    if first:
                        time.sleep(0.8)
                if len(replies) != 3:
                    self.wfile.write(b'data: [DONE]\n\n')

        with tempfile.TemporaryDirectory(dir=ROOT) as folder, HTTPServer(('127.0.0.1', 0), FakeProvider) as httpd, \
                digest_session.connected(source, directory=folder) as link:
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            state = Path(folder) / 'state'
            real_home = Path.home()
            env = dict(os.environ, **link, HOME=folder, WECHATCLI_DIGEST_DIR=str(state),
                       WECHATCLI_INDEX_PATH=str(Path(folder) / 'missing.db'),
                       RUSTUP_HOME=os.environ.get('RUSTUP_HOME') or str(real_home / '.rustup'),
                       CARGO_HOME=os.environ.get('CARGO_HOME') or str(real_home / '.cargo'),
                       NSH_HOME=os.environ.get('NSH_HOME') or str(real_home / '.nsh'),
                       PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ['PATH'])
            steps = '''
await app.setViewport(980, 740);
await app.waitFor('text:微信实时', {timeout: 6000});
await app.waitFor('id:chat-456@chatroom', {timeout: 6000});
if (app.enabled('id:generate')) throw Error('不应预选真实会话');
await app.press('id:chat-456@chatroom');
await app.press('id:settings');
await app.clear('id:url');
await app.type('id:url','http://127.0.0.1:PORT/v1');
await app.press('id:apply');
await app.press('id:generate');
await app.waitFor('id:yes');
await app.keyboard.press('escape');
await app.waitUntil(() => !app.shows('id:yes') && app.enabled('id:generate'));
if (app.shows('id:poster')) throw Error('取消确认不应生成小报');
await app.press('id:generate');
await app.waitFor('id:yes');
await app.press('id:yes');
await app.waitUntil(() => app.texts().some(t => t.includes('等待首字 · 0 字 · 耗时 1 秒')), {timeout: 6000});
await app.waitUntil(() => app.texts().some(t => t.includes('生成中 · 3 字')), {timeout: 3000});
await app.waitUntil(() => app.texts().some(t => /生成中 · [0-9]{2,} 字/.test(t)), {timeout: 3000});
if (app.enabled('id:generate')) throw Error('流未结束，不应提前完成');
await app.waitFor('id:poster', {timeout: 10000});
await app.waitUntil(() => app.enabled('id:generate'), {timeout: 10000});
await app.press('id:generate');
await app.waitUntil(() => app.enabled('id:generate'), {timeout: 10000});
await app.waitFor('text:已生成 · 1 条');
await app.press('id:generate');
await app.waitFor('text:1 个无新增', {timeout: 10000});
await app.press('id:generate');
await app.waitUntil(() => app.texts().some(t => t.includes('摘要生成中断')), {timeout: 10000});
if (app.shows('id:poster')) throw Error('断流不能显示小报');
await app.press('id:generate');
await app.waitFor('text:刷新微信失败，已停止：读取中断。', {timeout: 10000});
if (app.shows('id:poster')) throw Error('刷新失败不能显示旧图');
'''.replace('PORT', str(httpd.server_port))
            env.pop('WECHATCLI_DIGEST_API', None)
            api = None
            try:
                if http:
                    api = subprocess.Popen([sys.executable, '-B', '-c',
                                            'from wechatcli.digest import serve; serve(0)'],
                                           cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
                    url = api.stdout.readline().strip().split('：')[-1]
                    self.assertTrue(url.startswith('http://127.0.0.1:'))
                    env['WECHATCLI_DIGEST_API'] = url
                proc = subprocess.run(['nsh', 'test', 'desktop/App.tsx', '--target', 'macos',
                                       '--headless', '--offline'], cwd=ROOT, env=env,
                                      # 冷启动需编译 nsh-design 和 macOS 宿主；界面步骤仍各自限时。
                                      input=steps, text=True, capture_output=True, timeout=600)
                self.assertEqual(proc.returncode, 0, (proc.stdout + proc.stderr)[-1200:])
            finally:
                if api:
                    import signal
                    api.send_signal(signal.SIGINT)
                    api.wait(timeout=5)
                    api.stdout.close()
                httpd.shutdown()
                thread.join(timeout=2)
            self.assertEqual(replies, [[('小禾', '新消息1')], [('小禾', '新消息2')], [('小禾', '新消息4')]])
            self.assertEqual(refreshed, 6)
            self.assertFalse(any(OTHER in item for item in reader.calls))
            self.assertFalse((Path(folder) / 'missing.db').exists())
            with closing(sqlite3.connect(state / 'reports.db')) as db:
                saved = db.execute('SELECT chat, sort_seq, count, width, substr(png, 1, 8) FROM reports').fetchall()
                self.assertEqual(saved, [(GROUP, 2, 1, 1080, b'\x89PNG\r\n\x1a\n')])
