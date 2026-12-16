# -*- coding: utf-8 -*-
"""SearchIndex 离线单测（合成 DB，不接触真实微信数据）。

运行：.venv/bin/python -m unittest tests.test_search_index -v
"""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from wechatauto.search_index import SearchIndex  # noqa: E402


class FakeDB:
    """最小 WeChatDB 替身：实现 rebuild/update 依赖的公开方法。"""

    def __init__(self):
        self.chats = {}
        self.get_messages_calls = 0

    def add_chat(self, user, name):
        self.chats.setdefault(user, {
            "name": name, "messages": [], "summary": "", "last_time": 0,
        })

    def add_message(self, user, local_id, content, sort_seq=None,
                    mtype="文本", sender="alice", shard="msg_0.db",
                    create_time=None):
        chat = self.chats[user]
        if sort_seq is None:
            sort_seq = local_id
        if create_time is None:
            create_time = 1700000000 + local_id
        msg = {
            "local_id": local_id,
            "type": mtype,
            "sender_username": sender,
            "create_time": create_time,
            "content": content,
            "sort_seq": sort_seq,
            "shard": shard,
        }
        chat["messages"].append(msg)
        chat["summary"] = content[:40]
        chat["last_time"] = create_time
        return msg

    def get_sessions(self, limit=100):
        out = []
        for user, c in self.chats.items():
            out.append({
                "username": user,
                "unread": 0,
                "summary": c["summary"],
                "last_time": c["last_time"],
                "last_sender": c["name"],
            })
        out.sort(key=lambda s: s["last_time"], reverse=True)
        return out[:limit]

    def list_message_chats(self):
        out = []
        for user, c in self.chats.items():
            if c["messages"]:
                out.append({
                    "md5": "0" * 32,
                    "username": user,
                    "name": c["name"],
                    "message_count": len(c["messages"]),
                })
        return out

    def get_messages(self, user, limit=20, offset=0):
        self.get_messages_calls += 1
        c = self.chats.get(user)
        if not c or limit <= 0 or offset < 0:
            return []
        msgs = sorted(
            c["messages"],
            key=lambda m: (m["sort_seq"], m["local_id"]),
            reverse=True,
        )
        return [dict(m) for m in msgs[offset:offset + limit]]


class SearchIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wxidx-test-")
        self.path = os.path.join(self.tmp, "sub", "index.db")
        self.db = FakeDB()
        self.db.add_chat("wxid_alice", "Alice")
        self.db.add_message("wxid_alice", 1, "Hello world from WeChat")
        self.db.add_message("wxid_alice", 2, "今天天气真好，我们去公园散步吧")
        self.db.add_message("wxid_alice", 3, "special 100% C++ a_b \"quoted\"")
        self.db.add_chat("123@chatroom", "项目讨论群")
        self.db.add_message("123@chatroom", 1, "项目进度已经完成百分之八十",
                            sender="bob")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _idx(self):
        return SearchIndex(db=self.db, path=self.path)

    def test_missing_index_status_and_search(self):
        idx = self._idx()
        st = idx.status()
        self.assertFalse(st["ready"])
        self.assertEqual(st["count"], 0)
        self.assertIsNone(st["last_build"])
        self.assertEqual(st["path"], os.path.abspath(self.path))
        self.assertEqual(idx.search("hello"), [])
        self.assertFalse(os.path.exists(self.path))

    def test_rebuild_and_search(self):
        idx = self._idx()
        events = []
        res = idx.rebuild(progress=events.append)
        self.assertEqual(res["chats"], 2)
        self.assertEqual(res["messages"], 4)
        self.assertTrue(events)
        st = idx.status()
        self.assertTrue(st["ready"])
        self.assertEqual(st["count"], 4)
        self.assertIsNotNone(st["last_build"])

        # 中文 >=3 字（FTS trigram）
        hits = idx.search("公园散步")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["chat"], "wxid_alice")
        self.assertEqual(hits[0]["local_id"], 2)
        self.assertEqual(hits[0]["chat_name"], "Alice")
        self.assertEqual(hits[0]["sender"], "alice")
        self.assertIn("公园散步", hits[0]["snippet"])

        # 英文 >=3 字
        hits = idx.search("WeChat")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["local_id"], 1)

        # 群聊与发送者
        hits = idx.search("进度已经")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["chat"], "123@chatroom")
        self.assertEqual(hits[0]["chat_name"], "项目讨论群")
        self.assertEqual(hits[0]["sender"], "bob")

        # 1-2 字中文走 LIKE 回退
        hits = idx.search("天气")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["local_id"], 2)
        self.assertIn("天气", hits[0]["snippet"])
        hits = idx.search("群")
        self.assertEqual(len(hits), 0)  # 只在 chat_name 中，不在正文

        # 特殊字符不报错
        for q in ['100%', 'C++', 'a_b', '"quoted"', "'; DROP TABLE messages;--",
                  "()*^:", "  "]:
            out = idx.search(q)
            self.assertIsInstance(out, list)

        # 空查询与 limit 边界
        self.assertEqual(idx.search(""), [])
        self.assertEqual(idx.search("   "), [])
        self.assertLessEqual(len(idx.search("wxid", limit=1)), 1)
        self.assertIsInstance(idx.search("wxid", limit=9999), list)
        self.assertIsInstance(idx.search("wxid", limit=-5), list)

        # 文件权限
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        idx.close()
        self.assertEqual(idx.search("hello"), [])

    def test_incremental_update(self):
        idx = self._idx()
        idx.rebuild()
        self.assertEqual(idx.status()["count"], 4)

        # 无变化：不读取任何会话消息
        self.db.get_messages_calls = 0
        res = idx.update()
        self.assertEqual(res["messages"], 0)
        self.assertEqual(res["skipped_chats"], 2)
        self.assertEqual(self.db.get_messages_calls, 0)

        # 仅 wxid_alice 新增消息（同时更新摘要）
        self.db.add_message("wxid_alice", 4, "新增消息：明天见")
        self.db.get_messages_calls = 0
        res = idx.update()
        self.assertEqual(res["messages"], 1)
        self.assertEqual(res["chats"], 1)
        self.assertEqual(res["skipped_chats"], 1)
        self.assertEqual(self.db.get_messages_calls, 1)
        self.assertEqual(idx.status()["count"], 5)
        hits = idx.search("明天见")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["local_id"], 4)
        # 旧消息仍可搜索
        self.assertEqual(len(idx.search("公园散步")), 1)

        # 新增会话
        self.db.add_chat("wxid_new", "新朋友")
        self.db.add_message("wxid_new", 1, "全新的会话内容")
        res = idx.update()
        self.assertEqual(res["messages"], 1)
        self.assertEqual(idx.status()["count"], 6)
        self.assertEqual(len(idx.search("全新的会话")), 1)

        # 名称变化
        self.db.chats["wxid_alice"]["name"] = "Alice 改名"
        self.db.chats["wxid_alice"]["summary"] = "改名后摘要"
        res = idx.update()
        hits = idx.search("明天见")
        self.assertEqual(hits[0]["chat_name"], "Alice 改名")

    def test_update_rebuilds_when_missing_or_bad_schema(self):
        idx = self._idx()
        res = idx.update()
        self.assertEqual(res["messages"], 4)
        self.assertTrue(idx.status()["ready"])

        # 破坏 schema 版本 → update 触发全量重建
        import sqlite3
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE meta SET value='0' WHERE key='schema_version'")
        conn.commit()
        conn.close()
        self.assertFalse(idx.status()["ready"])
        res = idx.update()
        self.assertEqual(res["messages"], 4)
        self.assertTrue(idx.status()["ready"])

    def test_env_path_override(self):
        override = os.path.join(self.tmp, "env", "custom.db")
        old = os.environ.get("WECHATAUTO_INDEX_PATH")
        os.environ["WECHATAUTO_INDEX_PATH"] = override
        try:
            idx = SearchIndex(db=self.db)
            self.assertEqual(idx.path, os.path.abspath(override))
            idx.rebuild()
            self.assertTrue(os.path.exists(override))
        finally:
            if old is None:
                os.environ.pop("WECHATAUTO_INDEX_PATH", None)
            else:
                os.environ["WECHATAUTO_INDEX_PATH"] = old

    def test_empty_db(self):
        idx = SearchIndex(db=FakeDB(), path=self.path)
        res = idx.rebuild()
        self.assertEqual(res["messages"], 0)
        self.assertTrue(idx.status()["ready"])
        self.assertEqual(idx.status()["count"], 0)
        self.assertEqual(idx.search("anything"), [])

    def test_concurrent_search_during_rebuild(self):
        # 先建立旧索引
        idx = self._idx()
        idx.rebuild()
        # 构造较大的新数据集，拖慢重建以便并发搜索
        db2 = FakeDB()
        db2.add_chat("wxid_big", "大群")
        for i in range(1, 3001):
            db2.add_message("wxid_big", i, "第%d条消息 common keyword 内容" % i)
        idx.db = db2

        errors = []
        stop = threading.Event()

        def reader():
            local = SearchIndex(path=self.path)
            while not stop.is_set():
                try:
                    res = local.search("common", limit=10)
                    if not isinstance(res, list):
                        errors.append("non-list")
                    for item in res:
                        if "chat" not in item or "snippet" not in item:
                            errors.append("bad-item")
                    st = local.status()
                    if not isinstance(st["ready"], bool):
                        errors.append("bad-status")
                except Exception as exc:  # pragma: no cover
                    errors.append(repr(exc))

        threads = [threading.Thread(target=reader) for _ in range(3)]
        for t in threads:
            t.start()
        try:
            res = idx.rebuild(limit_per_chat=0)
        finally:
            stop.set()
            for t in threads:
                t.join(timeout=10)
        self.assertEqual(res["messages"], 3000)
        self.assertEqual(errors, [])
        hits = idx.search("common", limit=5)
        self.assertEqual(len(hits), 5)
        self.assertTrue(idx.status()["ready"])

    def test_benchmark_10k(self):
        db = FakeDB()
        n_chats = 20
        per_chat = 500
        for c in range(n_chats):
            user = "wxid_%02d" % c
            db.add_chat(user, "会话%d" % c)
            for i in range(1, per_chat + 1):
                content = "消息编号 %d 普通聊天内容 关键词%d" % (
                    (c * per_chat + i), i % 50
                )
                db.add_message(user, i, content, create_time=1700000000 + i)
        idx = SearchIndex(db=db, path=self.path)
        t0 = time.perf_counter()
        res = idx.rebuild()
        t_rebuild = time.perf_counter() - t0
        self.assertEqual(res["messages"], n_chats * per_chat)

        t0 = time.perf_counter()
        hits = idx.search("关键词7")
        t_search_zh = time.perf_counter() - t0
        self.assertEqual(len(hits), 50)

        t0 = time.perf_counter()
        hits_short = idx.search("消息")
        t_short = time.perf_counter() - t0
        self.assertEqual(len(hits_short), 50)

        t0 = time.perf_counter()
        idx.update()
        t_update = time.perf_counter() - t0
        self.assertEqual(idx.status()["count"], 10000)

        # 宽松上限，避免 CI 抖动；实际耗时打印出来供报告
        sys.stderr.write(
            "\n[SearchIndex benchmark] 10k rows: rebuild=%.3fs "
            "fts_search=%.4fs like_search=%.4fs noop_update=%.4fs\n"
            % (t_rebuild, t_search_zh, t_short, t_update)
        )
        self.assertLess(t_rebuild, 20.0)
        self.assertLess(t_search_zh, 1.0)


if __name__ == "__main__":
    unittest.main()
