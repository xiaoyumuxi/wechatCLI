"""让 NSH 的短生命周期助手复用宿主现有的读取器，退出窗口即断开。"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener
from pathlib import Path

from .digest_live import LiveError, Readers


_LINK = 'WECHATCLI_DIGEST_LINK'
_LIVE = 'WECHATCLI_DIGEST_LIVE'
_API = 'WECHATCLI_DIGEST_API'
_FAMILY = 'AF_PIPE' if os.name == 'nt' else 'AF_UNIX'
_LOST = '微信读取连接已断开，请从项目交互菜单选 8 重新打开小报。'
_MAX_REPLY = 16 * 1024 * 1024
_local = None
_local_lock = threading.Lock()


def _encode(data):
    return json.dumps(data, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


def _serve(listener, readers):
    # 仅传 JSON 字节，不能用会反序列化对象的 Connection.recv()。
    while True:
        try:
            with listener.accept() as conn:
                if not conn.poll(5):
                    continue
                data = conn.recv_bytes(8192)
                if not data:
                    return
                try:
                    reply = _encode(dict(result=readers(json.loads(data))))
                    if len(reply) > _MAX_REPLY:
                        raise LiveError('本次消息过大，请降低条数上限。')
                except LiveError as exc:
                    reply = _encode(dict(error=str(exc)))
                except (ValueError, TypeError):
                    reply = _encode(dict(error='微信读取结果无效。'))
                conn.send_bytes(reply)
        except (EOFError, AuthenticationError, OSError):
            # 用户关闭窗口或助手超时退出，不影响下一次读取。
            if listener.address is None:
                return


@contextmanager
def connected(readers, *, directory=None):
    """仅在本次启动期间开放本机专用管道，不开网络端口、不写认证信息。"""
    with tempfile.TemporaryDirectory(prefix='wx-', dir=directory) as root:
        address = (r'\\.\pipe\wechatcli-digest-' + secrets.token_hex(12) if os.name == 'nt'
                   else os.path.join(root, 'reader'))
        auth = secrets.token_bytes(32)
        with Listener(address, family=_FAMILY, authkey=auth) as server:
            worker = threading.Thread(target=_serve, args=(server, readers), daemon=True)
            worker.start()
            try:
                yield {_LINK: json.dumps([address, auth.hex()])}
            finally:
                if worker.is_alive():
                    try:
                        with Client(address, family=_FAMILY, authkey=auth) as conn:
                            conn.send_bytes(b'')
                    except (EOFError, AuthenticationError, OSError):
                        pass
                    worker.join(timeout=3)


def _local_read(query):
    """独立启动时由助手自行打开上游读取器，不再依赖交互菜单常驻。"""
    global _local
    with _local_lock:
        if _local is None:
            try:
                from . import WeChatDB
                _local = Readers(WeChatDB())
            except LiveError:
                raise
            except Exception:
                raise LiveError('未打开微信数据库，请确认微信已登录、已准备密钥并授予完全磁盘访问权限。') from None
        return _local(query)


def read(query):
    """只传读操作及会话游标，模型配置和 API 密钥不发给读取器。"""
    if _LINK not in os.environ:
        return _local_read(query)
    try:
        address, key = json.loads(os.environ[_LINK])
        with Client(address, family=_FAMILY, authkey=bytes.fromhex(key)) as conn:
            conn.send_bytes(_encode(query))
            if not conn.poll(60):
                raise LiveError('读取微信消息超时，本次未生成小报。')
            data = json.loads(conn.recv_bytes(_MAX_REPLY))
        if 'error' in data:
            raise LiveError(data['error'])
        return data['result']
    except LiveError:
        raise
    except (EOFError, AuthenticationError, OSError, ValueError, TypeError, KeyError):
        raise LiveError(_LOST) from None


def _launch_env(helper=True):
    desktop = Path(__file__).resolve().parents[1] / 'desktop'
    nsh = shutil.which('nsh')
    if not nsh or not (desktop / 'App.tsx').is_file():
        raise LiveError('请在含 desktop 的源码项目中安装 NSH 0.11 后再启动小报。')
    env = os.environ.copy()
    env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + env.get('PATH', '')
    if helper and not shutil.which('wechatcli-digest', path=env['PATH']):
        raise LiveError('找不到小报助手，请先在项目虚拟环境中重新安装本地包。')
    return desktop, nsh, env


def open_desktop(*readers):
    """由已经具备读取权限的项目会话调用；可传入多个独立账号。"""
    desktop, nsh, env = _launch_env()
    env.pop(_API, None)
    env.pop(_LIVE, None)
    try:
        with connected(Readers(*readers)) as link:
            env.update(link)
            return subprocess.run([nsh, 'run', 'desktop', '--offline'], cwd=desktop.parent,
                                  env=env, check=False).returncode
    except OSError:
        raise LiveError('启动小报失败，请检查桌面运行环境。') from None


def open_standalone(*, live=False, api=None):
    """不依赖交互菜单启动小报；可传本机 HTTP 上游 API 地址。"""
    desktop, nsh, env = _launch_env(helper=not api)
    env.pop(_LINK, None)
    if api:
        env[_API] = api
    else:
        env.pop(_API, None)
    if live:
        env[_LIVE] = '1'
    else:
        env.pop(_LIVE, None)
    try:
        return subprocess.run([nsh, 'run', 'desktop', '--offline'], cwd=desktop.parent,
                              env=env, check=False).returncode
    except OSError:
        raise LiveError('启动小报失败，请检查桌面运行环境。') from None
