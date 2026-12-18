# -*- coding: utf-8 -*-
"""JSON-RPC sidecar 离线单测：不触真机微信库，全部用假 DB / 假媒体下载器。"""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from wechatauto import rpc  # noqa: E402


def _msg_rows():
    rows = []
    for seq in range(5, 0, -1):
        rows.append({
            "local_id": 100 + seq,
            "type": "图片" if seq % 2 == 0 else "文本",
            "sender_id": 1,
            "sender_username": "wxid_b",
            "create_time": 1700000000 + seq,
            "content": "m%d" % seq,
            "sort_seq": seq,
            "shard": "message_0.db",
        })
    return rows


class FakeDB:
    account = "wxid_test_1234"
    wxid = "wxid_test"
    db_dir = "/tmp/fake-wechat"
    _db_files = [("a.db", "/tmp/fake/a.db", 10),
                 ("b.db", "/tmp/fake/b.db", 20)]
    _keys = {"a.db": b"k"}

    def __init__(self):
        self.workdir = tempfile.gettempdir()
        self._rows = _msg_rows()
        self._sessions = [
            {"username": "wxid_a", "unread": 2, "summary": "hello",
             "last_time": 1700000005, "last_sender": "wxid_b"},
            {"username": "wxid_b", "unread": 0, "summary": "world",
             "last_time": 1700000004, "last_sender": "wxid_b"},
            {"username": "room@chatroom", "unread": 1, "summary": "group",
             "last_time": 1700000003, "last_sender": "wxid_b"},
        ]
        self._contacts = [
            {"username": "wxid_a", "nick_name": "Alice", "remark": "A"},
            {"username": "wxid_b", "nick_name": "Bob", "remark": ""},
        ]
        self._members = [
            {"username": "wxid_a", "nick_name": "Alice", "remark": "",
             "is_owner": True},
            {"username": "wxid_b", "nick_name": "Bob", "remark": "",
             "is_owner": False},
        ]

    def _key_works(self, rel):
        return rel in self._keys

    def get_sessions(self, limit=100):
        return [dict(s) for s in self._sessions[:limit]]

    def get_messages(self, user, limit=20, offset=0):
        if limit <= 0 or offset < 0:
            return []
        return [dict(r) for r in self._rows[offset:offset + limit]]

    def search_contact(self, keyword):
        return [dict(c) for c in self._contacts
                if keyword.lower() in
                (c["username"] + c["nick_name"] + c["remark"]).lower()]

    def get_nickname(self, user):
        for c in self._contacts:
            if c["username"] == user:
                return c["remark"] or c["nick_name"] or user
        return user

    def nickname_map(self, refresh=False):
        return {c["username"]: c["remark"] or c["nick_name"] or c["username"]
                for c in self._contacts}

    def get_self_info(self):
        return {"username": self.wxid, "nick_name": "Tester", "remark": ""}

    def get_groups(self):
        return [{
            "username": "room@chatroom", "name": "Test Group",
            "owner": "wxid_a", "member_count": len(self._members),
            "members": [dict(m) for m in self._members],
        }]

    def get_group_members(self, chatroom):
        return [dict(m) for m in self._members]

    def group_name_to_id(self, name):
        return "room@chatroom" if name == "Test Group" else None

    def list_labels(self):
        return [{"label_id": 1, "name": "Friends", "sort_order": 1}]


class FakeMedia:
    def __init__(self, db, save_dir=None):
        self.db = db
        self.save_dir = save_dir

    def detect_image_key(self):
        return ("0123456789abcdef", 0x88)

    def image_status(self, user, local_id, verify=False, shard=None):
        return {"local_id": local_id, "md5": "m" * 32,
                "tiers": {"mid": 10}, "best": "mid",
                "available": False, "reason": "mid_only",
                "has_mid": True, "shard": shard}

    def list_image_status(self, user, limit=300):
        return [self.image_status(user, 1)]

    def voice_status(self, user, local_id):
        return {"local_id": local_id, "available": False,
                "reason": "no_voice_row"}

    def download_image(self, user, local_id, save_dir=None, tier=None,
                       shard=None):
        return os.path.join(save_dir or self.save_dir,
                            "%s_%s.jpg" % (user, local_id))


class FakeListener:
    def __init__(self, db, interval=1.0):
        self.db = db
        self.interval = interval
        self.callbacks = {}
        self.all_cb = None
        self.started = False
        self.stopped = False
        FakeListener.last = self

    def add_listener(self, user, cb):
        self.callbacks.setdefault(user, []).append(cb)

    def add_all(self, cb):
        self.all_cb = cb

    def start(self):
        self.started = True
        sample = {
            "local_id": 7, "type": "文本", "sender_id": 1,
            "sender_username": "wxid_b", "create_time": 1700000000,
            "content": "hi", "sort_seq": 9, "shard": "message_0.db",
        }
        for _user, cbs in self.callbacks.items():
            for cb in cbs:
                cb(dict(sample), self)
        if self.all_cb:
            self.all_cb(dict(sample, username="wxid_a"), self)

    def stop(self):
        self.stopped = True


class RpcTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._old_media = rpc._new_media_downloader
        self._old_search = rpc._new_search_index
        self._old_moment = rpc._new_moment_db
        rpc._new_media_downloader = lambda db, save_dir=None: FakeMedia(
            db, save_dir=save_dir)

        def _no_search(db):
            raise ImportError("search_index unavailable in tests")
        rpc._new_search_index = _no_search

    def tearDown(self):
        rpc._new_media_downloader = self._old_media
        rpc._new_search_index = self._old_search
        rpc._new_moment_db = self._old_moment

    def run_rpc(self, requests, db_factory=None, listener_factory=None,
                workers=1):
        if db_factory is None:
            db_factory = lambda account: FakeDB()
        lines = []
        for r in requests:
            lines.append(r if isinstance(r, str) else json.dumps(r))
        inp = io.StringIO("\n".join(lines) + "\n")
        out = io.StringIO()
        server = rpc.RpcServer(
            account=None, workers=workers, stream=out, stdin=inp,
            db_factory=db_factory, listener_factory=listener_factory,
            settings_path=os.path.join(self.tmp.name, "settings.json"),
            media_dir=os.path.join(self.tmp.name, "media"),
        )
        rc = server.serve()
        self.assertEqual(rc, 0)
        raw = out.getvalue()
        parsed = []
        for line in raw.splitlines():
            self.assertTrue(line.strip(), "stdout 不应有空行")
            parsed.append(json.loads(line))
        return parsed


class TestFramingAndErrors(RpcTestBase):
    def test_framing_responses_and_concurrency(self):
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "app.status"},
            {"jsonrpc": "2.0", "id": 3, "method": "chats.list",
             "params": {"limit": 2, "offset": 0}},
            {"jsonrpc": "2.0", "id": 4, "method": "messages.page",
             "params": {"chat": "wxid_a", "limit": 2, "offset": 1}},
            {"jsonrpc": "2.0", "id": 5, "method": "nope.method"},
            {"jsonrpc": "2.0", "id": 6, "method": "messages.page",
             "params": {}},
            "{not json",
            {"jsonrpc": "2.0", "id": 7, "method": "ping",
             "params": "bad"},
            {"jsonrpc": "2.0", "method": "ping"},  # notification: no response
        ]
        out = self.run_rpc(reqs, workers=4)
        by_id = {}
        for obj in out:
            self.assertEqual(obj.get("jsonrpc"), "2.0")
            if "id" in obj:
                by_id[obj["id"]] = obj
        # 7 个带 id 的请求 + 1 个解析错误（id=null）；无 id 通知不回响应
        self.assertEqual(len(out), 8)
        self.assertTrue(by_id[1]["result"]["pong"])
        status = by_id[2]["result"]
        self.assertEqual(status["account"], FakeDB.account)
        self.assertEqual(status["keys"]["total"], 2)
        self.assertEqual(status["keys"]["valid"], 1)
        self.assertFalse(status["ready"])
        chats = by_id[3]["result"]
        self.assertEqual(len(chats["items"]), 2)
        self.assertTrue(chats["has_more"])
        self.assertEqual(chats["next_offset"], 2)
        page = by_id[4]["result"]
        self.assertEqual([m["sort_seq"] for m in page["items"]], [4, 3])
        self.assertTrue(page["has_more"])
        self.assertEqual(page["next_offset"], 3)
        self.assertEqual(by_id[5]["error"]["code"], -32601)
        self.assertEqual(by_id[6]["error"]["code"], -32602)
        self.assertEqual(by_id[7]["error"]["code"], -32602)
        parse_err = [o for o in out if o.get("id") is None]
        self.assertEqual(len(parse_err), 1)
        self.assertEqual(parse_err[0]["error"]["code"], -32700)

    def test_messages_types_before_seq_and_search_contacts(self):
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "messages.page",
             "params": {"chat": "wxid_a", "limit": 10, "types": ["image"]}},
            {"jsonrpc": "2.0", "id": 2, "method": "messages.page",
             "params": {"chat": "wxid_a", "limit": 10, "before_seq": 4}},
            {"jsonrpc": "2.0", "id": 3, "method": "contacts.search",
             "params": {"query": "ali", "limit": 5}},
            {"jsonrpc": "2.0", "id": 4, "method": "groups.members",
             "params": {"chatroom": "room@chatroom", "limit": 1}},
            {"jsonrpc": "2.0", "id": 5, "method": "labels.list"},
            {"jsonrpc": "2.0", "id": 6, "method": "groups.list"},
        ]
        out = {o["id"]: o["result"] for o in self.run_rpc(reqs, workers=2)}
        imgs = out[1]["items"]
        self.assertTrue(imgs)
        self.assertTrue(all(m["type"] == "图片" for m in imgs))
        self.assertEqual([m["sort_seq"] for m in imgs], [4, 2])
        before = out[2]
        self.assertEqual([m["sort_seq"] for m in before["items"]], [3, 2, 1])
        self.assertFalse(before["has_more"])
        contacts = out[3]
        self.assertEqual(len(contacts["items"]), 1)
        self.assertEqual(contacts["items"][0]["username"], "wxid_a")
        members = out[4]
        self.assertEqual(members["total"], 2)
        self.assertEqual(len(members["items"]), 1)
        self.assertTrue(members["has_more"])
        self.assertEqual(out[5]["items"][0]["name"], "Friends")
        groups = out[6]["items"]
        self.assertEqual(groups[0]["username"], "room@chatroom")
        self.assertNotIn("members", groups[0])

    def test_db_unavailable_is_reported(self):
        def bad_factory(account):
            raise RuntimeError("no wechat db")

        out = self.run_rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "app.status"},
            {"jsonrpc": "2.0", "id": 2, "method": "messages.page",
             "params": {"chat": "wxid_a"}},
        ], db_factory=bad_factory)
        by_id = {o["id"]: o for o in out}
        self.assertFalse(by_id[1]["result"]["ready"])
        self.assertIn("error", by_id[1]["result"])
        self.assertEqual(by_id[2]["error"]["code"], -32000)


class TestListenerAndSettings(RpcTestBase):
    def test_listener_start_emits_message_new_and_status(self):
        out = self.run_rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "listener.start",
             "params": {"chat": "wxid_a", "interval": 0.2}},
            {"jsonrpc": "2.0", "id": 2, "method": "listener.stop"},
        ], listener_factory=lambda db, interval: FakeListener(db, interval))
        events = [o for o in out if o.get("method") == "event"]
        msg_events = [e for e in events
                      if e["params"]["type"] == "message.new"]
        self.assertEqual(len(msg_events), 1)
        data = msg_events[0]["params"]["data"]
        self.assertEqual(data["chat"], "wxid_a")
        self.assertEqual(data["username"], "wxid_a")
        self.assertEqual(data["content"], "hi")
        self.assertEqual(data["local_id"], 7)
        status_events = [e["params"]["data"] for e in events
                         if e["params"]["type"] == "listener.status"]
        self.assertTrue(any(s["running"] for s in status_events))
        self.assertTrue(any(not s["running"] for s in status_events))
        by_id = {o["id"]: o["result"] for o in out if "id" in o}
        self.assertTrue(by_id[1]["running"])
        self.assertEqual(by_id[1]["chats"], ["wxid_a"])
        self.assertFalse(by_id[2]["running"])
        self.assertTrue(FakeListener.last.stopped)

    def test_settings_0600_and_export_text(self):
        settings_path = os.path.join(self.tmp.name, "settings.json")
        out_path = os.path.join(self.tmp.name, "sub", "export.txt")
        out = self.run_rpc([
            {"jsonrpc": "2.0", "id": 1, "method": "settings.set",
             "params": {"key": "theme", "value": "dark"}},
            {"jsonrpc": "2.0", "id": 2, "method": "settings.get"},
            {"jsonrpc": "2.0", "id": 3, "method": "settings.set",
             "params": {"key": "bogus", "value": "x"}},
            {"jsonrpc": "2.0", "id": 4, "method": "export.run",
             "params": {"chat": "wxid_a", "out": out_path, "limit": 3}},
        ], workers=1)
        by_id = {o["id"]: o for o in out if "id" in o}
        self.assertEqual(by_id[1]["result"]["settings"]["theme"], "dark")
        self.assertEqual(by_id[2]["result"]["settings"]["theme"], "dark")
        self.assertEqual(by_id[3]["error"]["code"], -32602)
        self.assertEqual(os.stat(settings_path).st_mode & 0o777, 0o600)
        exp = by_id[4]["result"]
        self.assertEqual(exp["count"], 3)
        self.assertEqual(exp["format"], "text")
        self.assertTrue(os.path.exists(out_path))
        with io.open(out_path, "r", encoding="utf-8") as f:
            lines = [x for x in f.read().splitlines() if x]
        self.assertEqual(len(lines), 3)
        self.assertIn("m3", lines[0])
        self.assertIn("m5", lines[-1])
        progress = [o for o in out if o.get("method") == "event"
                    and o["params"]["type"] == "export.progress"]
        self.assertTrue(progress)
        self.assertEqual(progress[-1]["params"]["data"]["done"], 3)

    def test_media_status_fetch_keys_status_and_search_fallback(self):
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "keys.status"},
            {"jsonrpc": "2.0", "id": 2, "method": "keys.extract",
             "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "media.status",
             "params": {"chat": "wxid_a", "local_id": 10}},
            {"jsonrpc": "2.0", "id": 4, "method": "media.fetch",
             "params": {"chat": "wxid_a", "local_id": 10, "kind": "image"}},
            {"jsonrpc": "2.0", "id": 5, "method": "search.status"},
            {"jsonrpc": "2.0", "id": 6, "method": "search.query",
             "params": {"query": "hi"}},
            {"jsonrpc": "2.0", "id": 7, "method": "search.rebuild"},
        ]
        out = self.run_rpc(reqs, workers=2)
        by_id = {o["id"]: o for o in out if "id" in o}
        ks = by_id[1]["result"]
        self.assertEqual(ks["total"], 2)
        self.assertEqual(ks["valid"], 1)
        self.assertFalse(ks["ready"])
        self.assertEqual(ks["missing"], ["b.db"])
        self.assertTrue(ks["image_key"])
        self.assertEqual(by_id[2]["error"]["code"], -32602)
        ms = by_id[3]["result"]
        self.assertEqual(ms["kind"], "image")
        self.assertEqual(ms["local_id"], 10)
        self.assertEqual(ms["reason"], "mid_only")
        mf = by_id[4]["result"]
        self.assertTrue(mf["found"])
        self.assertTrue(mf["path"].endswith("wxid_a_10.jpg"))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp.name, "media")))
        st = by_id[5]["result"]
        self.assertFalse(st["available"])
        q = by_id[6]["result"]
        self.assertFalse(q["available"])
        self.assertEqual(q["items"], [])
        self.assertFalse(q["index"]["available"])
        rb = by_id[7]["result"]
        self.assertFalse(rb["ok"])
        self.assertFalse(rb["available"])


class TestMessageSend(RpcTestBase):
    def test_validation_and_dispatch(self):
        calls = []

        class FakeSender:
            def __init__(self, db, timeout=5.0):
                self.timeout = timeout

            def send_text(self, chat, text, dry_run=False):
                calls.append((chat, text, dry_run))
                return {"sent": not dry_run, "dry_run": dry_run,
                        "username": "wxid_a", "display_name": "A",
                        "text": text}

        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "message.send",
             "params": {"text": "hi"}},
            {"jsonrpc": "2.0", "id": 2, "method": "message.send",
             "params": {"chat": "A", "text": "  "}},
            {"jsonrpc": "2.0", "id": 3, "method": "message.send",
             "params": {"chat": "A", "text": "hello", "dry_run": True,
                        "timeout": 3}},
        ]
        with mock.patch("wechatauto.sender.WeChatSender", FakeSender):
            out = self.run_rpc(reqs, workers=1)
        by_id = {o["id"]: o for o in out if "id" in o}
        self.assertEqual(by_id[1]["error"]["code"], -32602)
        self.assertEqual(by_id[2]["error"]["code"], -32602)
        self.assertTrue(by_id[3]["result"]["dry_run"])
        self.assertEqual(calls, [("A", "hello", True)])

    def test_file_image_voice_dispatch(self):
        calls = []

        class FakeSender:
            def __init__(self, db, timeout=5.0):
                self.timeout = timeout

            def send_file(self, chat, path, dry_run=False):
                calls.append(("file", chat, path, dry_run))
                return {"sent": not dry_run, "dry_run": dry_run, "kind": "file"}

            def send_image(self, chat, path, dry_run=False):
                calls.append(("image", chat, path, dry_run))
                return {"sent": not dry_run, "dry_run": dry_run, "kind": "image"}

            def send_voice(self, chat, duration=3.0, dry_run=False):
                calls.append(("voice", chat, duration, dry_run))
                return {"sent": not dry_run, "dry_run": dry_run, "kind": "voice"}

            def send_voice_file(self, chat, path, dry_run=False, fallback=True):
                calls.append(("voice_file", chat, path, dry_run, fallback))
                return {"sent": not dry_run, "dry_run": dry_run, "kind": "voice"}

        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "message.send_file",
             "params": {"chat": "A"}},
            {"jsonrpc": "2.0", "id": 2, "method": "message.send_file",
             "params": {"chat": "A", "path": "/tmp/a.txt"}},
            {"jsonrpc": "2.0", "id": 3, "method": "message.send_image",
             "params": {"chat": "A", "path": "/tmp/a.png", "dry_run": True}},
            {"jsonrpc": "2.0", "id": 4, "method": "message.send_voice",
             "params": {"chat": "A", "duration": 2.5, "dry_run": True}},
            {"jsonrpc": "2.0", "id": 5, "method": "message.send_voice",
             "params": {"chat": "A", "duration": "abc"}},
            {"jsonrpc": "2.0", "id": 6, "method": "message.send_voice",
             "params": {"chat": "A", "duration": 61}},
            {"jsonrpc": "2.0", "id": 7, "method": "message.send_voice",
             "params": {"chat": "A", "path": "/tmp/voice.wav", "dry_run": True}},
            {"jsonrpc": "2.0", "id": 8, "method": "message.send_voice",
             "params": {"chat": "A", "path": "  "}},
            {"jsonrpc": "2.0", "id": 9, "method": "message.send_voice",
             "params": {"chat": "A", "path": "/tmp/voice2.wav",
                        "fallback": False}},
        ]
        with mock.patch("wechatauto.sender.WeChatSender", FakeSender):
            out = self.run_rpc(reqs, workers=1)
        by_id = {o["id"]: o for o in out if "id" in o}
        self.assertEqual(by_id[1]["error"]["code"], -32602)
        self.assertTrue(by_id[2]["result"]["sent"])
        self.assertTrue(by_id[3]["result"]["dry_run"])
        self.assertTrue(by_id[4]["result"]["dry_run"])
        self.assertEqual(by_id[5]["error"]["code"], -32602)
        self.assertTrue(by_id[6]["result"]["sent"])
        self.assertTrue(by_id[7]["result"]["dry_run"])
        self.assertEqual(by_id[8]["error"]["code"], -32602)
        self.assertTrue(by_id[9]["result"]["sent"])
        self.assertEqual(calls, [
            ("file", "A", "/tmp/a.txt", False),
            ("image", "A", "/tmp/a.png", True),
            ("voice", "A", 2.5, True),
            ("voice", "A", 60.0, False),
            ("voice_file", "A", "/tmp/voice.wav", True, True),
            ("voice_file", "A", "/tmp/voice2.wav", False, False),
        ])

    def test_moments_post_dispatch(self):
        calls = []

        class FakeSender:
            def __init__(self, db, timeout=5.0):
                self.timeout = timeout

            def post_moment(self, text="", images=None, dry_run=False):
                calls.append((text, images, dry_run))
                return {"kind": "moment", "sent": not dry_run, "dry_run": dry_run,
                        "text": text, "images": images or [],
                        "image_count": len(images or [])}

        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "moments.post",
             "params": {"text": "hello moment"}},
            {"jsonrpc": "2.0", "id": 2, "method": "moments.post",
             "params": {"images": ["/tmp/a.png"], "dry_run": True}},
            {"jsonrpc": "2.0", "id": 3, "method": "moments.post",
             "params": {"text": 123}},
            {"jsonrpc": "2.0", "id": 4, "method": "moments.post",
             "params": {"text": "x", "images": "/tmp/a.png"}},
            {"jsonrpc": "2.0", "id": 5, "method": "moments.post",
             "params": {"text": "x", "images": [123]}},
        ]
        with mock.patch("wechatauto.sender.WeChatSender", FakeSender):
            out = self.run_rpc(reqs, workers=1)
        by_id = {o["id"]: o for o in out if "id" in o}
        self.assertTrue(by_id[1]["result"]["sent"])
        self.assertTrue(by_id[2]["result"]["dry_run"])
        for bad_id in (3, 4, 5):
            self.assertEqual(by_id[bad_id]["error"]["code"], -32602)
        self.assertEqual(calls, [
            ("hello moment", [], False),
            ("", ["/tmp/a.png"], True),
        ])


if __name__ == "__main__":
    unittest.main(verbosity=2)
