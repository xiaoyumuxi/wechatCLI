# -*- coding: utf-8 -*-
"""ChatLab 同步纯逻辑/流式读取/API 重试/游标单测（不触真机微信库）。"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from wechatauto import chatlab  # noqa: E402


class TestClassify(unittest.TestCase):
    def test_text_group_prefix_and_basic_types(self):
        self.assertEqual(chatlab.classify_message(1, "wxid_a:\n你好", True, "wxid_a"),
                         (0, "你好", ""))
        self.assertEqual(chatlab.classify_message(3, "<msg/>")[:2], (1, None))
        self.assertEqual(chatlab.classify_message(34, "<msg/>")[:2], (2, None))
        self.assertEqual(chatlab.classify_message(43, "<msg/>")[:2], (3, None))
        self.assertEqual(chatlab.classify_message(47, "")[:2], (5, None))
        self.assertEqual(chatlab.classify_message(11000, "")[:2], (5, None))

    def test_appmsg_mapping(self):
        cases = [
            (25769803825,
             "<msg><appmsg><title>简历.pdf</title><type>6</type></appmsg></msg>",
             (4, "简历.pdf", "")),
            (21474836529,
             "<msg><appmsg><title>文章标题</title><type>5</type></appmsg></msg>",
             (7, "文章标题", "")),
            (8594229559345,
             "<msg><appmsg><title>微信红包</title><des>恭喜发财</des>"
             "<type>2001</type></appmsg></msg>",
             (20, "微信红包 恭喜发财", "")),
            (8589934592049,
             "<msg><appmsg><title>微信转账</title><des>收到转账1.00元</des>"
             "<type>2000</type></appmsg></msg>",
             (21, "微信转账 收到转账1.00元", "")),
            (266287972401,
             "<msg><appmsg><title>拍了拍</title><type>62</type></appmsg></msg>",
             (22, "拍了拍", "")),
            (326417514545,
             "<msg><appmsg><title>十年</title><des>陈奕迅</des>"
             "<type>76</type></appmsg></msg>",
             (24, "十年 - 陈奕迅", "")),
            (81604378673,
             "<msg><appmsg><title>聊天记录</title><des>a: 1</des>"
             "<type>19</type></appmsg></msg>",
             (26, "聊天记录\na: 1", "")),
            (244813135921,
             "<msg><appmsg><title>回复正文</title><type>57</type>"
             "<refermsg><type>1</type><svrid>9988</svrid></refermsg>"
             "</appmsg></msg>",
             (25, "回复正文", "9988")),
            (219043332145,
             "<msg><appmsg><title>当前版本不支持展示该内容，请升级至最新版本。</title>"
             "<type>51</type></appmsg></msg>",
             (99, "当前版本不支持展示该内容，请升级至最新版本。", "")),
        ]
        for lt, body, expected in cases:
            with self.subTest(lt=lt):
                self.assertEqual(chatlab.classify_message(lt, body), expected)

    def test_system_location_call_contact(self):
        self.assertEqual(
            chatlab.classify_message(
                10000,
                '<sysmsg type="revokemsg"><revokemsg>'
                '<content>"戈薇姐" 撤回了一条消息</content>'
                '</revokemsg></sysmsg>')[:2],
            (81, '"戈薇姐" 撤回了一条消息'))
        self.assertEqual(
            chatlab.classify_message(
                10000,
                '<img src="x.png"/>  戈薇姐领取了你的'
                '<_wc_custom_link_ href="x">红包</_wc_custom_link_>')[:2],
            (80, "戈薇姐领取了你的红包"))
        self.assertEqual(
            chatlab.classify_message(
                48, '<msg><location label="某路" poiname="某公园"/></msg>')[:2],
            (8, "某路"))
        self.assertEqual(
            chatlab.classify_message(
                50, '<voipmsg><msg><![CDATA[已拒绝]]></msg></voipmsg>')[:2],
            (23, "已拒绝"))
        self.assertEqual(
            chatlab.classify_message(42, '<msg nickname="张三"/>')[:2],
            (27, "张三"))

    def test_platform_message_id_fallback(self):
        msg = chatlab.to_chatlab_message(
            1, "hi", "wxid_a", "阿A", 1700000000, server_id=0, local_id=77)
        self.assertEqual(msg["platformMessageId"], "local:1700000000:77")
        msg2 = chatlab.to_chatlab_message(
            1, "hi", "wxid_a", "阿A", 1700000000, server_id=123, local_id=77)
        self.assertEqual(msg2["platformMessageId"], "123")


class _FakeDB:
    """两个内存消息分片，模拟跨分片相同 sort_seq 与群前缀。"""

    TABLE = "Msg_abcdef"

    def __init__(self, group=True):
        self.group = group
        self.wxid = "wxid_me"
        self.account = "wxid_me"
        self._tmp = tempfile.TemporaryDirectory()
        self._labels = {}
        self.shards = []
        for idx in (0, 1):
            path = os.path.join(self._tmp.name, "message_%d.db" % idx)
            self.shards.append(path)
            conn = self._open(path)
            conn.execute("CREATE TABLE Name2Id(user_name TEXT)")
            conn.execute(
                "CREATE TABLE %s(local_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "server_id INTEGER, local_type INTEGER, sort_seq INTEGER, "
                "real_sender_id INTEGER, create_time INTEGER, "
                "message_content TEXT)" % self.TABLE)
            conn.execute("INSERT INTO Name2Id(rowid, user_name) VALUES(1, 'wxid_a')")
            conn.execute("INSERT INTO Name2Id(rowid, user_name) VALUES(2, 'wxid_b')")
            conn.commit()
            self._labels[id(conn)] = "message__message_%d.db" % idx
            conn.close()
        self.chats = [{"username": "room@chatroom" if group else "wxid_a",
                       "name": "测试群" if group else "阿A",
                       "md5": "0" * 32, "message_count": 4}]

    def _open(self, path):
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    def __del__(self):
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    def add(self, shard_idx, server_id, local_type, sort_seq, sender_id,
            ts, content):
        conn = self._open(self.shards[shard_idx])
        try:
            conn.execute(
                "INSERT INTO %s(server_id, local_type, sort_seq, real_sender_id, "
                "create_time, message_content) VALUES(?,?,?,?,?,?)" % self.TABLE,
                (server_id, local_type, sort_seq, sender_id, ts, content))
            conn.commit()
        finally:
            conn.close()

    def _message_dbs(self):
        return ["message/message_0.db", "message/message_1.db"]

    def _msg_conns(self, user):
        out = []
        for idx, path in enumerate(self.shards):
            conn = self._open(path)
            self._labels[id(conn)] = "message__message_%d.db" % idx
            out.append((conn, self.TABLE))
        return out

    def _shard_label(self, conn):
        return self._labels[id(conn)]

    def _name2id_map(self, conn):
        return {int(r[0]): r[1] or ""
                for r in conn.execute("SELECT rowid, user_name FROM Name2Id")}

    def nickname_map(self, refresh=False):
        return {"wxid_a": "阿A", "wxid_b": "阿B", "wxid_me": "我"}

    def get_self_info(self):
        return {"username": "wxid_me", "nick_name": "我"}

    def get_group_members(self, user):
        return [{"username": "wxid_a", "nick_name": "A", "remark": "阿A",
                 "is_owner": True},
                {"username": "wxid_b", "nick_name": "B", "remark": "",
                 "is_owner": False}]

    def get_nickname(self, user):
        return self.nickname_map().get(user, user)

    def list_message_chats(self, include_count=True):
        return [dict(c) for c in self.chats]


class _FakeClient:
    def __init__(self, sessions=None):
        self.sessions = list(sessions or [])
        self.imports = []
        self.counts = {}
        for s in self.sessions:
            self.counts[s["id"]] = int(s.get("messageCount") or 0)

    def wait_ready(self, launch=True):
        return {"name": "ChatLab API", "version": "test",
                "sessionCount": len(self.sessions)}

    def list_sessions(self):
        return list(self.sessions)

    def import_batch(self, session_id, payload, idem_key=None):
        body = json.loads(json.dumps(payload, ensure_ascii=False))
        self.imports.append((session_id, body))
        msgs = body.get("messages") or []
        self.counts[session_id] = self.counts.get(session_id, 0) + len(msgs)
        if not any(s["id"] == session_id for s in self.sessions):
            meta = body.get("meta") or {}
            self.sessions.append({"id": session_id,
                                  "name": meta.get("name"),
                                  "platform": meta.get("platform"),
                                  "type": meta.get("type"),
                                  "messageCount": 0})
        return {"created": len(self.imports) == 1,
                "batch": {"receivedCount": len(msgs),
                          "writtenCount": len(msgs), "duplicateCount": 0},
                "session": {"totalCount": self.counts[session_id]}}


class TestStreamingAndSync(unittest.TestCase):
    def _seed(self, db):
        db.add(0, 111, 1, 100, 1, 100, "wxid_a:\n第一条")
        db.add(1, 112, 1, 100, 2, 100, "wxid_b:\n第二条")
        db.add(0, 113, 1, 200, 1, 200, "wxid_a:\n第三条")
        db.add(1, 114, 1, 200, 2, 200, "wxid_b:\n第四条")

    def test_cross_shard_stream_order(self):
        db = _FakeDB()
        self._seed(db)
        rows = list(chatlab.iter_raw_rows(
            db, "room@chatroom", since_seq=0))
        got = [(seq, rank, local_id, sender) for seq, rank, local_id, _, _,
               sender in rows]
        self.assertEqual(got, [
            (100, 0, 1, "wxid_a"),
            (100, 1, 1, "wxid_b"),
            (200, 0, 2, "wxid_a"),
            (200, 1, 2, "wxid_b"),
        ])

    def test_sync_batches_do_not_split_same_sort_seq(self):
        db = _FakeDB()
        self._seed(db)
        client = _FakeClient()
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            summary = chatlab.sync(
                db, client, state_path=state_path, batch_size=2,
                launch_chatlab=False)
            self.assertEqual(summary["written"], 4)
            self.assertEqual(len(client.imports), 2)
            first = client.imports[0][1]
            self.assertEqual(first["meta"]["name"], "测试群")
            self.assertEqual(first["meta"]["type"], "group")
            self.assertEqual([m["content"] for m in first["messages"]],
                             ["第一条", "第二条"])
            self.assertEqual(client.imports[1][1]["messages"][0]["content"],
                             "第三条")
            self.assertEqual(client.imports[0][1]["messages"][0]["sender"],
                             "wxid_a")
            self.assertEqual(client.imports[0][1]["messages"][0]["accountName"],
                             "阿A")
            state = chatlab.load_state(state_path)
            entry = state["chats"]["room@chatroom"]
            self.assertEqual(entry["last_seq"], 200)
            self.assertEqual(entry["message_count"], 4)

            # 增量：只推新消息
            db.add(0, 115, 1, 300, 1, 300, "wxid_a:\n新消息")
            summary2 = chatlab.sync(
                db, client, state_path=state_path, batch_size=2,
                launch_chatlab=False)
            self.assertEqual(summary2["scanned"], 1)
            self.assertEqual(summary2["written"], 1)
            self.assertEqual(len(client.imports), 3)
            self.assertEqual(
                client.imports[2][1]["messages"][0]["content"], "新消息")
            self.assertEqual(
                chatlab.load_state(state_path)["chats"]["room@chatroom"]["last_seq"],
                300)

            # 无新消息不调用导入接口
            summary3 = chatlab.sync(
                db, client, state_path=state_path, launch_chatlab=False)
            self.assertEqual(summary3["scanned"], 0)
            self.assertEqual(len(client.imports), 3)

    def test_second_account_keeps_sessions_and_state_isolated(self):
        db1 = _FakeDB()
        self._seed(db1)
        client = _FakeClient()
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            chatlab.sync(db1, client, state_path=state_path,
                         launch_chatlab=False)
            db2 = _FakeDB()
            db2.account = "wxid_second_account_abcd"
            self._seed(db2)
            chatlab.sync(db2, client, state_path=state_path,
                         launch_chatlab=False)
            state = chatlab.load_state(state_path)
            self.assertEqual(state["legacy_account"], db1.account)
            old = state["chats"]["room@chatroom"]
            new = state["chats"][
                "wxid_second_account_abcd::room@chatroom"]
            self.assertEqual(old["session_id"], "wechat_room@chatroom")
            self.assertEqual(
                new["session_id"],
                "wechat_wxid_second_account_abcd_room@chatroom")
            self.assertEqual(new["account"],
                             "wxid_second_account_abcd")
            self.assertEqual(len(client.imports), 2)
            self.assertEqual(len(client.imports[1][1]["messages"]), 4)

    def test_merged_state_maps_sender_and_skips_meta(self):
        db1 = _FakeDB()
        self._seed(db1)
        client = _FakeClient()
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            chatlab.sync(db1, client, state_path=state_path,
                         launch_chatlab=False)
            db2 = _FakeDB()
            db2.account = "wxid_second_account_abcd"
            self._seed(db2)
            chatlab.sync(db2, client, state_path=state_path,
                         launch_chatlab=False)
            state = chatlab.load_state(state_path)
            old = state["chats"]["room@chatroom"]
            new_key = "wxid_second_account_abcd::room@chatroom"
            new = state["chats"][new_key]
            new["session_id"] = old["session_id"]
            new["merge"] = {
                "senders": {"wxid_b": "wxid_a"},
                "account_names": {"wxid_b": "统一昵称"},
            }
            chatlab.save_state(state, state_path)

            db2.add(0, 115, 1, 300, 2, 300, "wxid_b:\n合并新消息")
            chatlab.sync(db2, client, state_path=state_path,
                         launch_chatlab=False)
            session_id, payload = client.imports[-1]
            self.assertEqual(session_id, old["session_id"])
            self.assertEqual(set(payload.keys()), {"messages"})
            msg = payload["messages"][0]
            self.assertEqual(msg["sender"], "wxid_a")
            self.assertEqual(msg["accountName"], "统一昵称")

    def test_adopt_existing_file_import_session(self):
        db = _FakeDB()
        self._seed(db)
        existing = [{"id": "chat_old", "name": "测试群",
                     "platform": "wechat", "type": "group",
                     "messageCount": 4}]
        client = _FakeClient(existing)
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "state.json")
            summary = chatlab.sync(
                db, client, state_path=state_path, launch_chatlab=False)
            self.assertEqual(summary["written"], 0)
            self.assertEqual(client.imports, [])
            entry = chatlab.load_state(state_path)["chats"]["room@chatroom"]
            self.assertEqual(entry["session_id"], "chat_old")
            self.assertEqual(entry["last_seq"], 200)


class TestClient(unittest.TestCase):
    def test_retry_same_idempotency_key_and_auth(self):
        calls = []

        def transport(method, url, headers, body, timeout):
            calls.append((method, url, dict(headers), body))
            if len(calls) == 1:
                return 409, json.dumps({
                    "success": False,
                    "error": {"code": "IMPORT_IN_PROGRESS",
                              "message": "busy"}}).encode()
            return 200, json.dumps({
                "success": True,
                "data": {"created": True,
                         "batch": {"receivedCount": 1, "writtenCount": 1,
                                   "duplicateCount": 0},
                         "session": {"totalCount": 1}}}).encode()

        client = chatlab.ChatLabClient(
            "clb_test", "http://127.0.0.1:3110", transport=transport,
            retry_delays=(0, 0, 0))
        res = client.import_batch("sid", {"messages": [{"sender": "a"}]})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][2]["Authorization"], "Bearer clb_test")
        self.assertEqual(calls[0][2]["Idempotency-Key"],
                         calls[1][2]["Idempotency-Key"])
        self.assertTrue(res["created"])
        self.assertEqual(res["batch"]["writtenCount"], 1)

    def test_split_by_size_keeps_order(self):
        msgs = [{"i": i} for i in range(6)]
        chunks = chatlab._split_by_size(msgs, max_bytes=40)
        self.assertEqual([m["i"] for chunk in chunks for m in chunk],
                         list(range(6)))
        self.assertTrue(all(len(chunk) < 6 for chunk in chunks))


class TestSchedule(unittest.TestCase):
    def test_plist_shape_direct_python_fallback(self):
        with mock.patch.object(chatlab, "GHOSTTY_APP",
                                        "/nonexistent/Ghostty.app"):
            payload = chatlab.schedule_plist(
                5, 30, python="/x/python", repo_root="/repo")
        self.assertEqual(payload["Label"], chatlab.LAUNCH_LABEL)
        self.assertEqual(payload["ProgramArguments"],
                         ["/x/python", "-m", "wechatauto", "chatlab", "sync"])
        self.assertEqual(payload["StartCalendarInterval"],
                         {"Hour": 5, "Minute": 30})
        self.assertFalse(payload["RunAtLoad"])

    def test_plist_uses_ghostty_when_installed(self):
        with mock.patch.object(chatlab, "GHOSTTY_APP",
                                        "/Applications/Ghostty.app"), \
                mock.patch.object(chatlab.os.path, "isdir",
                                           return_value=True):
            payload = chatlab.schedule_plist(
                5, 30, python="/x/python", repo_root="/repo")
        args = payload["ProgramArguments"]
        self.assertEqual(args[0], "/usr/bin/open")
        self.assertIn("-na", args)
        self.assertIn("--initial-window=true", args)
        self.assertTrue(args[-1].startswith("--command="))


if __name__ == "__main__":
    unittest.main()
