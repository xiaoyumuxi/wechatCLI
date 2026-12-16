#!/usr/bin/env python3
"""macOS 微信 4.x 数据库密钥提取（临时副本 + LLDB + CommonCrypto 断点）。

原理：微信 4.x 每个库的 AES 密钥由账号主口令经 PBKDF2-SHA512（256000 轮，
库文件前 16 字节 salt）派生。官方签名带 Hardened Runtime，普通进程/管理员都
读不到进程内存；本工具在私有临时目录复制一份 WeChat.app（**不改动原版**），
保留原 entitlements 并追加 ``get-task-allow`` 后重签副本，用 LLDB 启动副本并在
``CCKeyDerivationPBKDF`` 下断点，捕获派生参数，对每个库做页 1 HMAC-SHA512 校验，
只保存验证通过的密钥。

使用前请正常退出微信（Cmd+Q）；结束后会清理临时副本并重新打开原版微信。
只依赖标准库；捕获阶段由系统 Python 加载 LLDB 的 Python 绑定执行。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import plistlib
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PAGE_SZ = 4096
SALT_SZ = 16
RESERVE_SZ = 80
SQLITE_HDR = b"SQLite format 3\x00"
WECHAT_APP = Path("/Applications/WeChat.app")
DEFAULT_ROOT = (
    Path.home() / "Library" / "Containers" / "com.tencent.xinWeChat" / "Data"
    / "Documents" / "xwechat_files"
)
STABLE_DIR = Path.home() / "Library" / "Application Support" / "wechatauto_keys"


def _emit(event: str, **kw) -> None:
    print(json.dumps(dict(event=event, **kw), ensure_ascii=False), flush=True)


def _run(cmd, *, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess:
    res = subprocess.run(
        cmd, capture_output=capture, text=True, errors="replace")
    if check and res.returncode != 0:
        raise RuntimeError(
            "命令失败(%s): %s\n%s" % (
                res.returncode, " ".join(map(str, cmd)),
                ((res.stderr or "") + (res.stdout or "")).strip()[:800]))
    return res


# ---------------------------------------------------------------------------
# 数据库与密钥校验（纯标准库，不依赖包内模块）
# ---------------------------------------------------------------------------

def verify_key(enc_key: bytes, page1: bytes) -> bool:
    """用 SQLCipher 4 页 1 HMAC-SHA512 校验 32 字节 AES 密钥。"""
    if len(enc_key) != 32 or len(page1) != PAGE_SZ:
        return False
    mac_salt = bytes(b ^ 0x3A for b in page1[:SALT_SZ])
    mac_key = hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, 32)
    hmac_data = page1[SALT_SZ: PAGE_SZ - RESERVE_SZ + SALT_SZ]
    stored = page1[PAGE_SZ - 64: PAGE_SZ]
    hm = hmac.new(mac_key, hmac_data, hashlib.sha512)
    hm.update(struct.pack("<I", 1))
    return hmac.compare_digest(hm.digest(), stored)


def collect_dbs(db_storage: Path):
    """返回 [(相对路径, page1 字节)]，只含加密的 .db 文件。"""
    rows = []
    for p in sorted(db_storage.rglob("*.db")):
        if p.name.endswith(("-wal", "-shm")):
            continue
        rel = p.relative_to(db_storage)
        # 与 db.py 一致：migrate/unspportmsg.db 等未支持库没有密钥且从不访问
        if rel.parts and rel.parts[0] == "migrate":
            continue
        try:
            with p.open("rb") as f:
                page = f.read(PAGE_SZ)
        except OSError:
            continue
        if len(page) != PAGE_SZ or page.startswith(SQLITE_HDR):
            continue
        rows.append((str(rel), page))
    return rows


def find_db_storage(root: Path | None = None, account: str | None = None):
    """定位账号的 db_storage 目录，返回 (db_storage, account_name)。"""
    root = Path(root).expanduser() if root else DEFAULT_ROOT
    if not root.exists():
        raise RuntimeError("未找到微信数据目录: %s" % root)
    if (root / "message").is_dir() and (root / "contact").is_dir():
        return root, root.parent.name
    if (root / "db_storage").is_dir():
        return root / "db_storage", root.name
    if account:
        cand = root / account / "db_storage"
        if cand.is_dir():
            return cand, account
        raise RuntimeError("账号目录下没有 db_storage: %s" % cand)
    cands = sorted(p for p in root.glob("*/db_storage") if p.is_dir())
    if not cands:
        raise RuntimeError("未在 %s 下找到 */db_storage" % root)
    if len(cands) > 1:
        # 多账号：选最近活跃的（与 WeChatDB._pick_account 的启发式一致）
        def _mt(p: Path) -> float:
            msg = p / "message"
            try:
                return (msg if msg.is_dir() else p).stat().st_mtime
            except OSError:
                return 0.0
        cands.sort(key=_mt, reverse=True)
        print("检测到多个账号，选择最近活跃的: %s（可用 --account 指定）"
              % cands[0].parent.name, file=sys.stderr)
    return cands[0], cands[0].parent.name


def stable_key_path(account: str) -> Path:
    return STABLE_DIR / ("%s.json" % account)


def _load_existing(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        if isinstance(data, dict):
            return {k: v for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, str)
                    and len(v) == 64}
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        pass
    return {}


def _write_private_json(path: Path, data: dict) -> None:
    parent = path.parent
    existed = parent.exists()
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not existed:
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    tmp = path.with_name(path.name + ".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink()


# ---------------------------------------------------------------------------
# 临时副本：保留原 entitlements + get-task-allow，不改原版
# ---------------------------------------------------------------------------

def _app_signature(app: Path) -> str:
    return _run(["codesign", "-dvv", str(app)]).stderr


def _prepare_shadow(app: Path, state_dir: Path) -> Path:
    app = app.resolve()
    if not (app / "Contents" / "MacOS" / "WeChat").is_file():
        raise RuntimeError("不是有效的 WeChat.app: %s" % app)
    _run(["codesign", "--verify", "--deep", "--strict", str(app)])
    shadow = state_dir / "WeChat-trial.app"
    if shadow.exists():
        raise RuntimeError("临时副本已存在: %s" % shadow)
    print("正在复制微信到私有临时目录（原版不动）...", flush=True)
    _run(["ditto", str(app), str(shadow)])
    ent_res = _run(["codesign", "-d", "--entitlements", ":-", str(app)])
    try:
        ent = plistlib.loads(ent_res.stdout.encode("utf-8"))
    except Exception as exc:
        raise RuntimeError("读取原版 entitlements 失败: %s" % exc)
    if not isinstance(ent, dict) or not ent:
        raise RuntimeError("原版没有 entitlements，无法安全重签副本")
    ent["com.apple.security.get-task-allow"] = True
    ent_path = state_dir / "entitlements.plist"
    with open(ent_path, "wb") as f:
        plistlib.dump(ent, f)
    os.chmod(ent_path, 0o600)
    print("正在重签临时副本（保留沙盒/应用组权限并允许调试）...", flush=True)
    _run(["codesign", "--force", "--deep", "--sign", "-", str(shadow)])
    _run(["codesign", "--force", "--sign", "-", "--entitlements", str(ent_path),
          str(shadow)])
    _run(["codesign", "--verify", "--deep", "--strict", str(shadow)])
    return shadow


def _cleanup_shadow(state_dir: Path, keep: bool) -> None:
    if keep:
        print("临时副本保留在: %s" % state_dir)
        return
    shutil.rmtree(state_dir, ignore_errors=True)


def _auto_enter_wechat(pid: int | None = None) -> str:
    """若微信停在登录确认页，按 Return 触发「进入微信」；主窗口已打开则不动。

    传入 ``pid`` 时只针对该进程（临时副本），避免与其它同名进程混淆。
    """
    target = ("first process whose unix id is %d" % pid) if pid else 'process "WeChat"'
    script = '''
tell application "System Events"
  try
    set p to %s
  on error
    return "no-process"
  end try
  tell p
    set n to count of windows
    if n = 0 then return "no-window"
    repeat with i from 1 to n
      try
        if exists (button "Network proxy settings" of window i) then
          set frontmost to true
          delay 0.2
          key code 36
          return "pressed"
        end if
      end try
    end repeat
    return "window"
  end tell
end tell
''' % target
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True,
                             text=True, timeout=8)
        return (res.stdout or res.stderr or "").strip()
    except Exception:
        return "error"


def _auto_enter_loop(stop: threading.Event, pid: int | None = None,
                     seconds: int = 35) -> None:
    """后台等待登录确认窗口出现并尝试自动进入；只按登录页的 Return，不碰主窗口。"""
    deadline = time.monotonic() + seconds
    while not stop.is_set() and time.monotonic() < deadline:
        state = _auto_enter_wechat(pid)
        if state == "pressed":
            print("已自动点击「进入微信」，等待微信读取数据库…", flush=True)
            return
        time.sleep(1.0)


def _relaunch_wechat(app: Path) -> None:
    # 等临时进程完全退出，避免 LaunchServices 单实例竞态导致原版启动后无窗口
    for _ in range(20):
        try:
            if subprocess.run(["pgrep", "-x", "WeChat"],
                              capture_output=True).returncode != 0:
                break
        except OSError:
            break
        time.sleep(0.25)
    try:
        if subprocess.run(["pgrep", "-x", "WeChat"], capture_output=True).returncode == 0:
            return
    except OSError:
        pass
    try:
        subprocess.Popen(["open", "-a", str(app)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        entered = False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if _auto_enter_wechat() == "pressed":
                entered = True
                break
            time.sleep(1.0)
        if entered:
            print("已重新打开原版微信并自动进入。", flush=True)
        else:
            print("已重新打开原版微信。如未出现窗口，请点击 Dock 中的微信图标。",
                  flush=True)
    except OSError as exc:
        print("请手动打开原版微信（%s）: %s" % (app, exc), flush=True)


# ---------------------------------------------------------------------------
# LLDB 捕获（由系统 Python 运行本文件 --_capture 执行）
# ---------------------------------------------------------------------------

def _capture_main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--_capture", action="store_true")
    ap.add_argument("--exe", required=True)
    ap.add_argument("--db-root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=int, default=120)
    args = ap.parse_args(argv)
    try:
        import lldb  # noqa: F401  (通过 PYTHONPATH=$(lldb -P) 提供)
    except ImportError as exc:
        _emit("capture_error", error="无法加载 lldb Python 绑定: %s" % exc)
        return 2
    exe = Path(args.exe).resolve(strict=True)
    root = Path(args.db_root).resolve(strict=True)
    out = Path(args.out)
    rows = collect_dbs(root)
    if not rows:
        _emit("capture_error", error="没有可验证的加密数据库: %s" % root)
        return 2
    salts = {page[:SALT_SZ] for _rel, page in rows}
    macsalts = {bytes(b ^ 0x3A for b in s): s for s in salts}
    found: dict = {}
    counts = {"pbkdf_calls": 0, "matched_salt_calls": 0}
    os.umask(0o077)
    debugger = lldb.SBDebugger.Create()
    debugger.SetAsync(True)
    debugger.SkipLLDBInitFiles(True)
    listener = debugger.GetListener()
    target = debugger.CreateTarget(str(exe))
    if not target.IsValid():
        _emit("capture_error", error="无法创建 LLDB 目标")
        return 2
    bp = target.BreakpointCreateByName("CCKeyDerivationPBKDF")
    if not bp.IsValid():
        _emit("capture_error", error="无法在 CCKeyDerivationPBKDF 下断点")
        return 2
    launch = lldb.SBLaunchInfo([])
    launch.AddSuppressFileAction(0, True, False)
    launch.AddSuppressFileAction(1, False, True)
    launch.AddSuppressFileAction(2, False, True)
    launch.SetWorkingDirectory(str(exe.parent))
    err = lldb.SBError()
    process = None
    try:
        process = target.Launch(launch, err)
        if err.Fail() or not process.IsValid():
            _emit("launch_failed", error=err.GetCString())
            return 2
        _emit("launched", pid=process.GetProcessID(), database_count=len(rows),
              breakpoint_locations=bp.GetNumLocations())
        deadline = time.monotonic() + min(max(args.timeout, 10), 600)
        last_update = time.monotonic()

        def mem(addr, size):
            e = lldb.SBError()
            b = process.ReadMemory(addr, size, e)
            return bytes(b) if e.Success() and len(b) == size else b""

        while time.monotonic() < deadline:
            event = lldb.SBEvent()
            if not listener.WaitForEvent(1, event):
                if time.monotonic() - last_update > 15:
                    _emit("waiting", verified_databases=len(found),
                          total_databases=len(rows), **counts)
                    last_update = time.monotonic()
                continue
            if not lldb.SBProcess.EventIsProcessEvent(event):
                continue
            state = lldb.SBProcess.GetStateFromEvent(event)
            if state in (lldb.eStateExited, lldb.eStateCrashed, lldb.eStateDetached):
                _emit("process_ended", state=state,
                      exit_status=process.GetExitStatus())
                break
            if state == lldb.eStateStopped:
                for thread in process:
                    if thread.GetStopReason() != lldb.eStopReasonBreakpoint:
                        continue
                    if (thread.GetStopReasonDataCount() < 2
                            or thread.GetStopReasonDataAtIndex(0) != bp.GetID()):
                        continue
                    counts["pbkdf_calls"] += 1
                    frame = thread.GetFrameAtIndex(0)

                    def reg(name):
                        return frame.FindRegister(name).GetValueAsUnsigned()

                    if not target.GetTriple().startswith("arm64"):
                        raise RuntimeError("仅实现 arm64 捕获")
                    pp, pl, sp, sl, prf, rounds = [reg("x%d" % i) for i in range(1, 7)]
                    if not (sl == SALT_SZ and 0 < pl <= 256 and prf == 5
                            and rounds in (2, 256000)):
                        continue
                    salt_arg = mem(sp, SALT_SZ)
                    salt = salt_arg if rounds == 256000 else macsalts.get(salt_arg)
                    if salt not in salts:
                        continue
                    counts["matched_salt_calls"] += 1
                    secret = mem(pp, pl)
                    if len(secret) != pl:
                        continue
                    key = (hashlib.pbkdf2_hmac("sha512", secret, salt, 256000, 32)
                           if rounds == 256000 else secret)
                    if len(key) != 32:
                        continue
                    changed = False
                    for rel, page in rows:
                        if rel not in found and page[:SALT_SZ] == salt \
                                and verify_key(key, page):
                            found[rel] = key.hex()
                            changed = True
                    if changed:
                        _write_private_json(out, found)
                        _emit("verified_progress", verified_databases=len(found),
                              total_databases=len(rows), **counts)
                e = process.Continue()
                if e.Fail():
                    raise RuntimeError("继续进程失败")
            if len(found) == len(rows):
                break
            if time.monotonic() - last_update > 15:
                _emit("waiting", verified_databases=len(found),
                      total_databases=len(rows), **counts)
                last_update = time.monotonic()
        _emit("capture_finished", verified_databases=len(found),
              total_databases=len(rows), **counts)
        if found:
            _write_private_json(out, found)
        return 0 if found else 3
    finally:
        if (process is not None and process.IsValid()
                and process.GetState() not in
                (lldb.eStateExited, lldb.eStateDetached, lldb.eStateInvalid)):
            process.Kill()
            _emit("owned_process_closed", pid=process.GetProcessID())
        lldb.SBDebugger.Destroy(debugger)


def _run_capture(exe: Path, db_storage: Path, partial: Path, timeout: int) -> dict:
    lldb_py = _run(["/usr/bin/lldb", "-P"]).stdout.strip()
    if not lldb_py:
        raise RuntimeError("无法获取 lldb Python 路径（需要 Xcode Command Line Tools）")
    env = dict(os.environ, PYTHONPATH=lldb_py)
    cmd = ["/usr/bin/python3", str(Path(__file__).resolve()), "--_capture",
           "--exe", str(exe), "--db-root", str(db_storage),
           "--out", str(partial), "--timeout", str(timeout)]
    print("临时微信将自动尝试点击「进入微信」；若停在扫码/登录页，请手动完成。", flush=True)
    print("捕获期间可点开聊天、通讯录、收藏、朋友圈以触发更多库读取。", flush=True)
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace")
    stop_enter = threading.Event()
    enter_started = threading.Event()

    def _start_enter_once(pid: int) -> None:
        if enter_started.is_set():
            return
        enter_started.set()
        threading.Thread(target=_auto_enter_loop, args=(stop_enter, pid),
                         daemon=True).start()

    last_wait = 0.0
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                print("  [lldb] %s" % line, flush=True)
                continue
            kind = ev.get("event")
            if kind == "launched":
                print("临时微信 PID=%s，数据库 %s 个" % (
                    ev.get("pid"), ev.get("database_count")), flush=True)
                _start_enter_once(int(ev.get("pid") or 0))
            elif kind == "verified_progress":
                print("已验证 %s/%s 个数据库" % (
                    ev.get("verified_databases"), ev.get("total_databases")),
                    flush=True)
            elif kind == "waiting":
                now = time.monotonic()
                if now - last_wait > 15:
                    print("等待微信读取数据库…（已验证 %s/%s）" % (
                        ev.get("verified_databases"), ev.get("total_databases")),
                        flush=True)
                    last_wait = now
            elif kind in ("launch_failed", "capture_error", "process_ended"):
                print("捕获事件 %s: %s" % (kind, ev), flush=True)
            elif kind == "capture_finished":
                print("捕获结束：验证通过 %s/%s 个数据库" % (
                    ev.get("verified_databases"), ev.get("total_databases")),
                    flush=True)
        rc = proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        raise
    finally:
        stop_enter.set()
    if rc not in (0, 3):
        print("捕获进程退出码: %s" % rc, flush=True)
    return _load_existing(partial) if partial.exists() else {}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--_capture" in argv:
        try:
            return _capture_main(argv)
        except Exception as exc:
            _emit("capture_error", error=str(exc))
            return 2
    ap = argparse.ArgumentParser(
        description="macOS 微信 4.x 数据库密钥提取（临时副本 + LLDB）")
    ap.add_argument("--app", default=str(WECHAT_APP), help="WeChat.app 路径")
    ap.add_argument("--db-root", default=None,
                    help="账号的 db_storage 目录（默认自动探测当前账号）")
    ap.add_argument("--account", default=None, help="多账号时指定账号目录名")
    ap.add_argument("--output", default=None,
                    help="keys.json 输出路径（默认 ~/Library/Application Support/wechatauto_keys/<account>.json）")
    ap.add_argument("--timeout", type=int, default=120, help="捕获等待秒数")
    ap.add_argument("--keep-shadow", action="store_true", help="调试用：保留临时副本")
    args = ap.parse_args(argv)
    if sys.platform != "darwin":
        print("× 仅支持 macOS", file=sys.stderr)
        return 2
    if platform.machine() != "arm64":
        print("× 仅支持 Apple Silicon（arm64）原生运行，请勿在 Rosetta 下执行",
              file=sys.stderr)
        return 2
    if os.geteuid() == 0:
        print("× 不要使用 sudo/root 运行；本工具只重签临时副本，不需要管理员权限",
              file=sys.stderr)
        return 2
    try:
        app = Path(args.app).expanduser().resolve()
        db_storage, account = find_db_storage(
            Path(args.db_root) if args.db_root else None, args.account)
        if subprocess.run(["pgrep", "-x", "WeChat"],
                          capture_output=True).returncode == 0:
            print("× 检测到微信正在运行。请先正常退出微信（Cmd+Q）再运行本工具，"
                  "退出后不会自动保存草稿的窗口请先处理。", file=sys.stderr)
            return 2
        out = Path(args.output).expanduser() if args.output else stable_key_path(account)
        existing = _load_existing(out)
        original_sig = _app_signature(app)
        state_dir = Path(tempfile.mkdtemp(prefix="wechatauto-keys-"))
        os.chmod(state_dir, 0o700)
        shadow = None
        try:
            shadow = _prepare_shadow(app, state_dir)
            partial = state_dir / "partial.json"
            found = _run_capture(shadow / "Contents" / "MacOS" / "WeChat",
                                 db_storage, partial, args.timeout)
            merged = dict(existing)
            merged.update(found)
            if found:
                _write_private_json(out, merged)
                print("已保存 %d 个已验证密钥（本次新增 %d）到: %s" % (
                    len(merged), len(found), out), flush=True)
                print("文件权限 0600，请妥善保管，不要提交到仓库或发给他人。", flush=True)
            else:
                print("× 未捕获到任何可验证密钥；原密钥文件未改动。", file=sys.stderr)
            return 0 if found else 1
        finally:
            _cleanup_shadow(state_dir, args.keep_shadow)
            try:
                if _app_signature(app) != original_sig:
                    print("! 警告：原版签名发生变化，请检查 %s" % app,
                          file=sys.stderr)
            except Exception:
                pass
            _relaunch_wechat(app)
    except Exception as exc:
        print("× %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
