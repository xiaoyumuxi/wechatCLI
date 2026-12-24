# -*- coding: utf-8 -*-
"""微信 4.x 本地库读取与界面发送命令行入口：``python -m wechatcli <子命令>``。

读能力：会话、消息、导出、本机图片解密、监听、朋友圈缓存、体检。
可选发送：``send`` 通过平台界面驱动操作已登录微信窗口发送文本/附件/图片；
macOS 使用后台 Accessibility，Windows 复用旧版坐标/OCR/UIA 前台驱动。
"""
import argparse
import io
import json
import os
import sys


def _version():
    import wechatcli
    return wechatcli.__version__


_TYPE_ALIASES = {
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


def _utf8_stdout():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _die(msg, code=1):
    print("× %s" % msg)
    return code


def _db(account=None):
    from wechatcli import WeChatDB
    try:
        return WeChatDB(account=account)
    except Exception as e:
        hint = ("先确认微信已登录且当前用户能读取 xwechat_files；"
                if sys.platform == "win32" else
                "先确认已授予终端「完全磁盘访问权限」；")
        raise SystemExit(_die(
            "打不开微信本地库：%s: %s\n"
            "  %s再跑 `python -m wechatcli doctor` 看密钥。"
            % (type(e).__name__, e, hint)))


def resolve_chat(db, who):
    """把会话名/昵称/备注/wxid/群号解析成 username。"""
    who = (who or "").strip()
    if not who:
        return "", ""
    if who == "filehelper" or who.endswith("@chatroom") or who.startswith("wxid_"):
        try:
            display = db.get_nickname(who) or who
        except Exception:
            display = who
        return who, display
    try:
        hits = db.search_contact(who) or []
    except Exception:
        hits = []
    exact = [h for h in hits if who in (h.get("nick_name"), h.get("remark"))]
    if len(exact) == 1:
        return exact[0]["username"], who
    if len(exact) > 1:
        raise SystemExit(_die(
            "「%s」同时是 %d 个联系人的昵称/备注，请改用 wxid 或群号"
            % (who, len(exact))))
    try:
        for s in db.get_sessions(limit=300):
            if s.get("username") == who:
                return who, who
    except Exception:
        pass
    return who, who


def _body(m):
    b = (m.get("content") or "").replace("\n", " ")
    if b.startswith("<?xml") or b.startswith("<msg>"):
        import re
        txt = " ".join(re.sub(r"<[^>]+>", " ", b).split())[:80]
        if not txt:
            at = dict(re.findall(r'\b(\w+)="([^"]{1,40})"', b))
            txt = " ".join("%s=%s" % (k, at[k]) for k in
                           ("playlength", "length", "size", "title", "des")
                           if k in at)[:80]
        return ("[非文本正文] %s" % txt).strip()
    return b[:400]


def _fmt_line(m, sender=""):
    t = m.get("create_time")
    try:
        import datetime
        t = datetime.datetime.fromtimestamp(float(t)).strftime("%Y-%m-%d %H:%M")
    except Exception:
        t = str(t)
    who = sender or m.get("sender_username") or ""
    return "%s %s%s" % (t, ("%s: " % who) if who else "", _body(m))


# ------------------------------------------------------------------ 子命令
def cmd_doctor(args):
    from wechatcli import WeChatDB
    print("wechatcli %s | Python %s (%d 位) | %s"
          % (_version(), sys.version.split()[0],
             64 if sys.maxsize > 2 ** 32 else 32, sys.platform))
    try:
        db = WeChatDB()
    except Exception as e:
        return _die("没有可用账号/库（微信登录了吗？）：%s: %s"
                    % (type(e).__name__, e))
    ok = sum(1 for rel, _, _ in db._db_files if db._key_works(rel))
    print("账号：%s（wxid %s）" % (db.account, db.wxid or "未取到"))
    print("数据库密钥：%d/%d 个库可解密" % (ok, len(db._db_files)))
    if not ok:
        if sys.platform == "win32":
            print("  → 一个都解不开：确认微信正在运行且已登录；"
                  "Windows 会从 Weixin.exe 进程内存只读提取密钥。")
        else:
            print("  → 一个都解不开：先正常退出微信后运行 "
                  "`python -m wechatcli.macos_keys` 提取密钥，再重试。")
    from wechatcli.media import MediaDownloader
    md = MediaDownloader(db)
    try:
        key = md.detect_image_key()
    except Exception as e:
        key = None
        print("图片密钥：探测抛错 %s" % type(e).__name__)
    print("图片密钥：%s" % ("已拿到（已缓存，之后离线可用）" if key else "没有——图片下不了，"
                          "在微信里点开任意一张图后重试"))
    return 0 if ok else 1


def cmd_sessions(args):
    db = _db()
    rows = db.get_sessions(limit=args.limit)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for s in rows:
        try:
            name = db.get_nickname(s["username"]) or s["username"]
        except Exception:
            name = s["username"]
        print("%-28s 未读 %-3s %s" % (name[:26], s.get("unread"),
                                      (s.get("summary") or "")[:40]))
    print("共 %d 个会话" % len(rows))
    return 0


def _messages(db, who, limit, offset, type_filter):
    user, display = resolve_chat(db, who)
    rows = db.get_messages(user, limit=limit, offset=offset) or []
    if type_filter:
        want = _TYPE_ALIASES.get(type_filter.lower(), type_filter)
        rows = [r for r in rows if r.get("type") == want]
    return user, display, rows


def cmd_messages(args):
    db = _db()
    user, display, rows = _messages(db, args.chat, args.limit, args.offset,
                                    args.type)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    own = getattr(db, "wxid", "") or ""
    for m in reversed(rows):
        sender = "" if m.get("sender_username") == own else (m.get("sender_username") or "")
        print("[%s] %s" % (m.get("type"), _fmt_line(m, sender)))
    print("%s（%s）共 %d 条" % (display, user, len(rows)))
    return 0


def cmd_export(args):
    db = _db()
    user, display, rows = _messages(db, args.chat, args.limit, 0, args.type)
    rows = list(reversed(rows))
    out = args.out or ("%s_%s.txt" % (display or user,
                                      __import__("time").strftime("%Y%m%d")))
    with io.open(out, "w", encoding="utf-8") as f:
        for m in rows:
            f.write(_fmt_line(m) + "\n")
    print("已导出 %d 条 → %s" % (len(rows), os.path.abspath(out)))
    return 0


def cmd_images(args):
    db = _db()
    user, display = resolve_chat(db, args.chat)
    from wechatcli.media import ImageKeyUnavailable, MediaDownloader
    md = MediaDownloader(db, save_dir=args.out)
    rows = db.get_image_rows(user, limit=args.limit) or []
    got = miss = bad = 0
    for r in rows:
        lid, shard = r["local_id"], r.get("shard")
        try:
            out = md.download_image(user, lid, save_dir=args.out,
                                    tier=args.tier, shard=shard)
        except ImageKeyUnavailable:
            bad += 1
            print("  · local_id=%s 未取得图片密钥，未导出" % lid)
            continue
        if out:
            got += 1
            print("  ✓ %s" % out)
        else:
            miss += 1
            st = md.image_status(user, lid, shard=shard)
            print("  · local_id=%s 本机档位=%s reason=%s"
                  % (lid, st.get("tiers"), st.get("reason")))
    print("%s：%d 张已存 / %d 张本机没有 / %d 张没拿到"
          % (display or user, got, miss, bad))
    return 1 if bad else 0


def cmd_send(args):
    db = _db()
    from wechatcli.sender import WeChatSender
    try:
        result = WeChatSender(db).send_text(
            args.chat, args.text, dry_run=args.dry_run)
    except Exception as exc:
        return _die("发送失败：%s" % exc)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result.get("dry_run"):
        print("校验通过：%s（%s），未发送（dry-run）"
              % (result.get("display_name"), result.get("username")))
    else:
        print("已发送给 %s（%s）"
              % (result.get("display_name"), result.get("username")))
        if result.get("previous_chat") and not result.get("restored_previous"):
            print("（未能切回原会话：%s）" % result.get("previous_chat"))
    return 0


def _print_media_send_result(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if result.get("fallback") == "attachment":
        if result.get("dry_run"):
            print("校验通过（回退为文件附件）：%s -> %s（%s），未发送（dry-run）"
                  % (result.get("file_name"), result.get("display_name"),
                     result.get("username")))
        else:
            print("未找到可用回环虚拟声卡/音频路由，已回退为文件附件 %s -> %s（%s）（不是语音条）"
                  % (result.get("file_name"), result.get("display_name"),
                     result.get("username")))
        print("原因：%s" % result.get("fallback_reason", ""))
        if result.get("previous_chat") and not result.get("restored_previous"):
            print("（未能切回原会话：%s）" % result.get("previous_chat"))
        return
    kind = result.get("kind", "file")
    names = {"file": "附件", "image": "图片", "voice": "语音"}
    label = names.get(kind, "附件")
    if result.get("dry_run"):
        if kind == "voice":
            print("校验通过：语音 %.1f 秒 -> %s（%s），未发送（dry-run）"
                  % (result.get("duration", 0), result.get("display_name"),
                     result.get("username")))
        else:
            print("校验通过：%s %s -> %s（%s），未发送（dry-run）"
                  % (label, result.get("file_name"), result.get("display_name"),
                     result.get("username")))
        return
    if kind == "voice":
        if result.get("source") == "file":
            print("已发送语音 %.1f 秒（%s）-> %s（%s）"
                  % (result.get("duration", 0), result.get("file_name"),
                     result.get("display_name"), result.get("username")))
        else:
            print("已发送语音 %.1f 秒 -> %s（%s）"
                  % (result.get("duration", 0), result.get("display_name"),
                     result.get("username")))
    else:
        print("已发送%s %s -> %s（%s）"
              % (label, result.get("file_name"), result.get("display_name"),
                 result.get("username")))
    if result.get("previous_chat") and not result.get("restored_previous"):
        print("（未能切回原会话：%s）" % result.get("previous_chat"))


def cmd_send_file(args):
    db = _db()
    from wechatcli.sender import WeChatSender
    try:
        result = WeChatSender(db).send_file(
            args.chat, args.path, dry_run=args.dry_run)
    except Exception as exc:
        return _die("发送失败：%s" % exc)
    _print_media_send_result(result, args.json)
    return 0


def cmd_send_image(args):
    db = _db()
    from wechatcli.sender import WeChatSender
    try:
        result = WeChatSender(db).send_image(
            args.chat, args.path, dry_run=args.dry_run)
    except Exception as exc:
        return _die("发送失败：%s" % exc)
    _print_media_send_result(result, args.json)
    return 0


def cmd_send_voice(args):
    db = _db()
    from wechatcli.sender import WeChatSender
    sender = WeChatSender(db)
    try:
        path = getattr(args, "path", None)
        if path:
            result = sender.send_voice_file(
                args.chat, path, dry_run=args.dry_run,
                fallback=not args.no_fallback)
        else:
            result = sender.send_voice(
                args.chat, duration=args.duration, dry_run=args.dry_run)
    except Exception as exc:
        return _die("发送失败：%s" % exc)
    _print_media_send_result(result, args.json)
    return 0


def cmd_listen(args):
    db = _db()
    from wechatcli.db import Listener
    lst = Listener(db, interval=args.interval)
    nick = {}

    def cb(msg, _l):
        who = msg.get("chat") or msg.get("username") or ""
        if who not in nick:
            try:
                nick[who] = db.get_nickname(who) or who
            except Exception:
                nick[who] = who
        print("[%s] %s" % (nick[who], _fmt_line(msg,
                                                msg.get("sender_username") or "")),
              flush=True)

    if args.all:
        lst.add_all(cb)
        print("监听所有会话（Ctrl+C 退出）…", flush=True)
    else:
        user, display = resolve_chat(db, args.chat)
        lst.add_listener(user, cb)
        print("监听 %s（Ctrl+C 退出）…" % display, flush=True)
    try:
        import time
        lst.start()
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        lst.stop()
    return 0


def cmd_digest(args):
    """打开对话小报：默认直接连当前微信账号；--offline 用示例或本机索引。"""
    from wechatcli.digest_session import LiveError, open_desktop, open_standalone
    try:
        if args.offline or args.api:
            return int(open_standalone(live=not args.offline, api=args.api) or 0)
        db = _db(getattr(args, "account", None))
        return int(open_desktop(db) or 0)
    except LiveError as exc:
        return _die(str(exc))


def cmd_digest_serve(args):
    """启动本机 HTTP 上游 API，供独立运行的小报应用连接。"""
    from wechatcli import digest
    try:
        return int(digest.serve(port=args.port) or 0)
    except OSError as exc:
        return _die("无法监听 127.0.0.1:%d：%s" % (args.port, exc))


def cmd_serve(args):
    """启动 JSON-RPC 2.0 stdio sidecar：stdout 只输出 JSON 行。"""
    try:
        from wechatcli.param import WxParam
        WxParam.ENABLE_FILE_LOGGER = False
    except Exception:
        pass
    from wechatcli import rpc
    # rpc.serve 会复制原始 stdout 文件描述符并把 sys.stdout 导向 stderr，
    # 避免日志/print 污染协议输出。
    return rpc.serve(account=args.account, workers=args.workers,
                     python=args.python)


def cmd_moments(args):
    db = _db()
    from wechatcli import MomentDB
    mo = MomentDB(db)
    feeds = mo.get_my_moments(limit=args.limit) if args.me else \
        mo.get_moments(limit=args.limit)
    if args.json:
        print(json.dumps(feeds, ensure_ascii=False, indent=2))
        return 0
    for f in feeds:
        print("%s | %s | 图 %d 视频 %d 赞 %d 评 %d"
              % (f.get("nickname"), (f.get("text") or "")[:40],
                 len(f.get("images") or []), len(f.get("videos") or []),
                 len(f.get("likes") or []), len(f.get("comments") or [])))
    print("共 %d 条（本机缓存里有的）" % len(feeds))
    return 0


def cmd_post_moment(args):
    db = _db()
    from wechatcli.sender import WeChatSender
    try:
        result = WeChatSender(db).post_moment(
            args.text or "", images=args.image or [],
            dry_run=args.dry_run)
    except Exception as exc:
        return _die("发送失败：%s" % exc)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.dry_run:
        print("校验通过：朋友圈 %d 字，%d 张图片，未发布（dry-run）"
              % (len(result.get("text") or ""), result.get("image_count", 0)))
    else:
        print("已发表朋友圈：%d 字，%d 张图片"
              % (len(result.get("text") or ""), result.get("image_count", 0)))
        if result.get("moment_id"):
            print("朋友圈 ID：%s" % result.get("moment_id"))
    return 0


def _parse_hhmm(value):
    try:
        hh, mm = value.strip().split(":", 1)
        hour, minute = int(hh), int(mm)
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
        return hour, minute
    except Exception:
        raise SystemExit(_die("时间格式应为 HH:MM，例如 05:00"))


def _print_chatlab_result(res, verbose):
    if not verbose and not res.get("scan") and not res.get("written"):
        return
    label = res.get("name") or res.get("user") or ""
    print("[%s/%s] %s：新扫 %d，写入 %d，去重 %d"
          % (res.get("index"), res.get("total"), label,
             res.get("scan") or 0, res.get("written") or 0,
             res.get("duplicate") or 0))


def cmd_chatlab(args):
    """ChatLab Push 导入 / 日常增量 / 定时任务管理。"""
    from wechatcli import chatlab

    cfg = chatlab.load_api_config(args.config)

    if args.action == "status":
        if not cfg["token"]:
            return _die("没有 ChatLab API Token：请在 ChatLab「设置 → "
                        "ChatLab API」开启服务")
        client = chatlab.ChatLabClient(cfg["token"], cfg["base_url"])
        try:
            st = client.wait_ready(launch=not args.no_ensure)
            sessions = client.list_sessions()
        except chatlab.ChatLabError as exc:
            return _die("ChatLab API 不可用：%s" % exc)
        state = chatlab.load_state(args.state or chatlab.STATE_PATH)
        print("ChatLab API：%s %s @ %s"
              % (st.get("name"), st.get("version"), cfg["base_url"]))
        print("会话：%d 个 | 已记录游标：%d 个 | 状态文件：%s"
              % (len(sessions), len(state.get("chats") or {}),
                 args.state or chatlab.STATE_PATH))
        return 0

    if args.action == "schedule":
        try:
            if args.uninstall:
                chatlab.uninstall_schedule()
                print("已卸载每日同步任务 %s" % chatlab.LAUNCH_LABEL)
                return 0
            hour, minute = _parse_hhmm(args.time)
            if args.install:
                path = chatlab.install_schedule(
                    hour=hour, minute=minute, python=args.python)
                print("已安装每日 %02d:%02d 同步任务 → %s"
                      % (hour, minute, path))
                return 0
            import plistlib
            payload = chatlab.schedule_plist(
                hour=hour, minute=minute, python=args.python)
            print(plistlib.dumps(payload).decode("utf-8"))
            return 0
        except chatlab.ChatLabError as exc:
            return _die(str(exc))

    # sync（默认）：首次自动全量导入，已有游标的会话只推新增消息
    if not cfg["token"]:
        return _die("没有 ChatLab API Token：请在 ChatLab「设置 → "
                    "ChatLab API」开启服务（Token 在 %s）"
                    % chatlab.CHATLAB_CONFIG)
    db = _db(getattr(args, "account", None))
    users = None
    if args.chat:
        user, _display = resolve_chat(db, args.chat)
        if not user:
            return _die("找不到会话：%s" % args.chat)
        users = [user]
    client = chatlab.ChatLabClient(cfg["token"], cfg["base_url"])
    import time
    last_progress = [0.0]

    def progress(info):
        now = time.time()
        if info.get("batch") == 1 or now - last_progress[0] >= 5.0:
            last_progress[0] = now
            print("  … %s：扫描 %d，写入 %d，去重 %d（已提交 %d 批）"
                  % (info.get("name"), info.get("scanned"),
                     info.get("written"), info.get("duplicate"),
                     info.get("batch")), flush=True)

    try:
        summary = chatlab.sync(
            db, client, users=users,
            state_path=args.state or chatlab.STATE_PATH,
            full=args.full, batch_size=args.batch_size,
            progress=None if args.json else progress,
            launch_chatlab=not args.no_ensure)
    except chatlab.ChatLabError as exc:
        return _die("同步失败：%s" % exc)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    for res in summary.get("results") or []:
        _print_chatlab_result(res, args.verbose)
    print("完成：%d 个会话，扫描 %d 条，写入 %d 条，去重 %d 条"
          % (summary.get("chats") or 0, summary.get("scanned") or 0,
             summary.get("written") or 0, summary.get("duplicate") or 0))
    return 0


# ------------------------------------------------------------------ 装配
def build_parser():
    win = sys.platform == "win32"
    description = ("Windows 微信 4.x 本地库读取与界面发送工具"
                   if win else "macOS 微信 4.x 本地库读取工具（只读）")
    p = argparse.ArgumentParser(
        prog="python -m wechatcli",
        description=description)
    p.add_argument("--version", "-V", "-v", action="version",
                   version="wechatcli %s" % _version())
    sub = p.add_subparsers(dest="cmd", metavar="子命令")

    def add(name, fn, help_text, **kw):
        s = sub.add_parser(name, help=help_text, description=help_text, **kw)
        s.set_defaults(func=fn)
        return s

    add("doctor", cmd_doctor, "一眼看清：账号 / 数据库密钥 / 图片密钥")

    s = add("sessions", cmd_sessions, "列出会话")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--json", action="store_true")

    s = add("messages", cmd_messages, "看某个会话最近的消息")
    s.add_argument("chat", help="会话名 / 昵称 / 备注 / wxid / 群号都行")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--type", help="text/image/voice/video/file/link/system 或中文名")
    s.add_argument("--json", action="store_true")

    s = add("export", cmd_export, "把一个会话的消息导出成文本文件")
    s.add_argument("chat")
    s.add_argument("--limit", type=int, default=500)
    s.add_argument("--type")
    s.add_argument("--out", help="默认 <会话名>_<日期>.txt（UTF-8）")

    s = add("send", cmd_send,
            "通过微信界面发送文本（Windows 会使用前台键鼠/剪贴板；"
            "macOS 默认后台定向操作、不移动鼠标）" if win else
            "通过微信界面发送文本（需要辅助功能权限，默认后台定向操作、不移动鼠标）")
    s.add_argument("chat", help="会话名 / 昵称 / 备注 / wxid / 群号")
    s.add_argument("text", help="要发送的文本")
    s.add_argument("--dry-run", action="store_true",
                   help="只打开会话并校验输入框，不点击发送")
    s.add_argument("--json", action="store_true")

    s = add("send-file", cmd_send_file,
            "通过微信文件选择框发送本地附件（需要辅助功能权限）")
    s.add_argument("chat", help="会话名 / 昵称 / 备注 / wxid / 群号")
    s.add_argument("path", help="本地文件路径")
    s.add_argument("--dry-run", action="store_true",
                   help="只校验目标会话与文件，不打开选择框")
    s.add_argument("--json", action="store_true")

    s = add("send-image", cmd_send_image,
            "通过微信文件选择框发送本地图片（jpg/png/gif 等）")
    s.add_argument("chat", help="会话名 / 昵称 / 备注 / wxid / 群号")
    s.add_argument("path", help="本地图片路径")
    s.add_argument("--dry-run", action="store_true",
                   help="只校验目标会话与图片文件，不打开选择框")
    s.add_argument("--json", action="store_true")

    s = add("send-voice", cmd_send_voice,
            "发送语音：Windows 提供音频文件时默认回退为普通文件附件；"
            "其他平台经虚拟麦克风切成 1–60 秒语音条" if win else
            "发送语音：提供音频文件时经 BlackHole 虚拟麦克风切成 1–60 秒语音条；"
            "省略文件时用当前麦克风录制 --duration 秒")
    s.add_argument("chat", help="会话名 / 昵称 / 备注 / wxid / 群号")
    s.add_argument("path", nargs="?",
                   help="本地音频文件（1–60 秒，wav/mp3/m4a/aiff 等）；省略则麦克风录音")
    s.add_argument("--duration", type=float, default=3.0,
                   help="麦克风录音秒数（1–60，默认 3；提供音频文件时忽略）")
    s.add_argument("--dry-run", action="store_true",
                   help="只校验目标会话、音频与虚拟声卡，不录音/播放")
    s.add_argument("--no-fallback", action="store_true",
                   help="缺少虚拟声卡/ffmpeg 时直接失败，不回退为普通文件附件")
    s.add_argument("--json", action="store_true")

    s = add("post-moment", cmd_post_moment,
            "发表朋友圈（Windows 暂不支持；macOS 支持纯文字或文字+1–9张图片）"
            if win else
            "发表朋友圈（纯文字或文字+1–9张图片，需要辅助功能权限）")
    s.add_argument("text", nargs="?", default="",
                   help="朋友圈正文；只发图片时可省略")
    s.add_argument("--image", action="append", default=[],
                   help="图片路径，可重复指定（最多 9 张）")
    s.add_argument("--dry-run", action="store_true",
                   help="只校验文字/图片与朋友圈发表入口，不打开编辑窗口")
    s.add_argument("--json", action="store_true")

    s = add("images", cmd_images, "下载某个会话的本机图片（解密本地缓存）")
    s.add_argument("chat")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--out", help="保存目录（默认库里的 DEFAULT_SAVE_PATH）")
    s.add_argument("--tier", choices=["original", "full", "best", "mid", "thumb"],
                   help="只读取指定的本机档位（本机没有就返回空，不会驱动界面）")

    s = add("listen", cmd_listen, "监听新消息并打印（Ctrl+C 退出）")
    s.add_argument("chat", nargs="?", help="--all 时可省略")
    s.add_argument("--all", action="store_true", help="监听所有会话")
    s.add_argument("--interval", type=float, default=1.0)

    s = add("moments", cmd_moments, "看朋友圈（本机缓存里有的）")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--me", action="store_true", help="只看自己发的")
    s.add_argument("--json", action="store_true")

    s = add("chatlab", cmd_chatlab,
            "把聊天记录导入/同步到 ChatLab（支持每日定时任务）")
    s.add_argument("action", nargs="?", default="sync",
                   choices=["sync", "status", "schedule"],
                   help="sync=首次全量+增量（默认）；status=查看状态；"
                        "schedule=每日定时任务（macOS LaunchAgent）")
    s.add_argument("--account",
                   help="指定微信账号目录名（默认自动选最近活跃账号）")
    s.add_argument("--chat", help="只同步某个会话（名字/备注/wxid/群号）")
    s.add_argument("--full", action="store_true",
                   help="忽略已有游标重新全量推送（ChatLab 会去重）")
    s.add_argument("--state", help="游标状态文件路径")
    s.add_argument("--batch-size", type=int, default=5000,
                   help="每批推送消息数（默认 5000）")
    s.add_argument("--no-ensure", action="store_true",
                   help="API 连不上时不自动启动 ChatLab")
    s.add_argument("--config", help="ChatLab api-server.json 路径")
    s.add_argument("--json", action="store_true")
    s.add_argument("--verbose", action="store_true")
    s.add_argument("--install", action="store_true",
                   help="schedule：安装每日定时任务")
    s.add_argument("--uninstall", action="store_true",
                   help="schedule：卸载每日定时任务")
    s.add_argument("--time", default="05:00",
                   help="schedule：每日同步时间 HH:MM（默认 05:00）")
    s.add_argument("--python", default=None,
                   help="schedule：定时任务使用的 Python（默认当前解释器）")

    s = add("digest", cmd_digest,
            "打开对话小报桌面窗口（一条命令直达；默认实时读取当前微信账号）")
    s.add_argument("--offline", action="store_true",
                   help="离线模式：只用示例或本机索引，不读取微信")
    s.add_argument("--account",
                   help="指定微信账号目录名（默认自动选最近活跃账号）")
    s.add_argument("--api",
                   help="使用本机 HTTP 上游 API 地址（如 http://127.0.0.1:8756），不启动内置助手")

    s = add("digest-serve", cmd_digest_serve,
            "启动对话小报本机 HTTP 上游 API（仅绑定 127.0.0.1，默认端口 8756）")
    s.add_argument("--port", type=int, default=8756,
                   help="监听端口（默认 8756）")

    s = add("serve", cmd_serve,
            "以 JSON-RPC 2.0 stdio sidecar 方式运行（stdout 只输出 JSON）")
    s.add_argument("--account", help="指定微信账号目录名（默认自动选最近活跃账号）")
    s.add_argument("--workers", type=int, default=4,
                   help="并发工作线程数（默认 4）")
    s.add_argument("--python", default=None,
                   help="密钥提取子进程使用的 Python（默认当前解释器）")
    return p


# ------------------------------------------------------------------ 新手层
ALIASES = {
    "体检": "doctor", "诊断": "doctor",
    "会话": "sessions", "列表": "sessions", "ls": "sessions",
    "消息": "messages", "看消息": "messages", "msg": "messages", "读": "messages",
    "导出": "export", "存": "export",
    "图片": "images", "下载图片": "images", "图": "images", "dl": "images",
    "听": "listen", "监听": "listen",
    "朋友圈": "moments",
    "发送": "send", "发": "send",
    "发送文件": "send-file", "发文件": "send-file",
    "发送图片": "send-image", "发图片": "send-image",
    "发送语音": "send-voice", "发语音": "send-voice",
    "发朋友圈": "post-moment", "发表朋友圈": "post-moment",
    "朋友圈发送": "post-moment",
    "小报": "digest", "对话小报": "digest", "desktop": "digest",
}

_MENU = (
    ("1", "看某个会话最近的消息", "messages"),
    ("2", "把一个会话导出成文本文件", "export"),
    ("3", "下载某个会话的本机图片", "images"),
    ("4", "盯着某个会话的新消息（Ctrl+C 停）", "listen"),
    ("5", "看朋友圈", "moments"),
    ("6", "列出会话（不知道名字时先看这个）", "sessions"),
    ("7", "体检：账号 / 密钥", "doctor"),
    ("8", "打开对话小报（使用当前微信账号）", "digest"),
    ("0", "退出", None),
)


def expand_aliases(argv):
    argv = list(argv)
    for i, a in enumerate(argv):
        if a.startswith("-"):
            continue
        argv[i] = ALIASES.get(a, a)
        break
    return argv


def _ask(prompt):
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return "0"


def _pick_chat(db, keep=""):
    try:
        rows = db.get_sessions(limit=10)
    except Exception:
        rows = []
    if rows:
        print("最近这些会话：")
        for i, s in enumerate(rows, 1):
            try:
                name = db.get_nickname(s["username"]) or s["username"]
            except Exception:
                name = s["username"]
            print("  %2d. %s（未读 %s）" % (i, name[:24], s.get("unread")))
        raw = _ask("要哪个？输入序号或会话名（回车=1，0=返回）"
                   + ("，上次是 %s" % keep if keep else "") + "：")
        if raw in ("", "0"):
            return None, keep
        if raw.isdigit() and 1 <= int(raw) <= len(rows):
            return rows[int(raw) - 1]["username"], rows[int(raw) - 1]["username"]
        return raw, raw
    raw = _ask("会话名（昵称 / 备注 / wxid / 群号都行，0=返回）：")
    return (None if raw in ("", "0") else raw), raw or keep


def menu():
    _utf8_stdout()
    p = build_parser()
    db = _db()
    print("wechatcli %s —— 记不住命令就跟着提示走。输入 0 退出。" % _version())
    keep = ""
    while True:
        print()
        for key, label, _cmd in _MENU:
            print("  %s. %s" % (key, label))
        pick = _ask("要做什么？")
        if pick in ("", "0", "q", "quit"):
            return 0
        cmd = next((c for k, _l, c in _MENU if k == pick), None)
        if cmd is None:
            print("没有这个选项。")
            continue
        try:
            if cmd == "digest":
                # 只共享菜单已经打开的账号，窗口退出即关闭连接。
                from wechatcli.digest_session import LiveError, open_desktop
                try:
                    if open_desktop(db):
                        print("小报窗口未正常退出，请检查 NSH 运行环境。")
                except LiveError as exc:
                    print("× %s" % exc)
                continue
            if cmd in ("moments", "sessions", "doctor"):
                a = p.parse_args([cmd])
                rc = int(a.func(a) or 0)
            else:
                chat, keep = _pick_chat(db, keep)
                if not chat:
                    continue
                argv = [cmd, chat]
                args = p.parse_args(argv)
                rc = int(args.func(args) or 0)
            if rc:
                print("（这条没成功，上面有原因；输入 7 可以先体检）")
        except KeyboardInterrupt:
            print("\n已中断，回到菜单。")
        except SystemExit as e:
            if isinstance(e.code, str) and "wxid" in e.code:
                print(e.code)
            else:
                raise
    return 0


def main(argv=None):
    _utf8_stdout()
    p = build_parser()
    args = p.parse_args(expand_aliases(sys.argv[1:] if argv is None else argv))
    if not getattr(args, "cmd", None):
        if sys.stdin is not None and sys.stdin.isatty():
            return menu()
        p.print_help()
        return 2
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\n已中断")
        return 130
    except SystemExit:
        raise
    except Exception as e:
        print("× %s: %s" % (type(e).__name__, e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
