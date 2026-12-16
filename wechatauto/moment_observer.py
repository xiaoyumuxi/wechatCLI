# -*- coding: utf-8 -*-
"""朋友圈缓存观察器（``MomentObserver``）——「观察即固化」。

微信把朋友圈媒体缓存在 ``cache/<月>/Sns/{Img,Video}/<2hex>/<30hex>``：目录 2 位
加文件名 30 位组成一个 32 位十六进制不透明会话 key，与 feed 里的 md5 不存在可
代数推导的映射，且缓存易失。本模块负责：

1. :meth:`MomentObserver.snapshot` / :meth:`MomentObserver.diff` —— 快照与轮询
2. :meth:`MomentObserver.export` —— 立即解密并复制到持久目录，写映射条目
   （幂等：同 key 同内容跳过；跨 key 同内容记别名）

只依赖 :class:`~wechatauto.moment.MomentDB`，不需要朋友圈界面。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List, Optional

from wechatauto.logger import wxlog
from wechatauto.moment import MomentDB

__all__ = ["MomentObserver"]


class MomentObserver:
    """把易失的 Sns 缓存转成持久映射 + 解密字节。

    Args:
        db: 可选的 :class:`~wechatauto.db.WeChatDB`；缺省时按需创建。
        export_root: 持久导出根目录，缺省 ``~/Documents/wechatauto_moments/_cache_export``。
        mapping_path: 映射 JSON 路径，缺省 ``<export_root>/mapping.json``。
    """

    def __init__(self, db=None, export_root: Optional[str] = None,
                 mapping_path: Optional[str] = None) -> None:
        self._db = db
        self._mdb = MomentDB(db) if db is not None else None
        self.export_root = export_root or MomentDB._export_root()
        self.mapping_path = mapping_path or os.path.join(self.export_root, "mapping.json")

    # ------------------------------------------------------------------
    # 惰性依赖
    # ------------------------------------------------------------------
    @property
    def db(self):
        """底层 :class:`WeChatDB`（首次访问时创建）。"""
        if self._db is None:
            from wechatauto.db import WeChatDB
            self._db = WeChatDB()
        return self._db

    @property
    def mdb(self) -> MomentDB:
        """底层 :class:`MomentDB`（首次访问时创建）。"""
        if self._mdb is None:
            self._mdb = MomentDB(self.db)
        return self._mdb

    # ------------------------------------------------------------------
    # 缓存快照 / 差分（无需 UI）
    # ------------------------------------------------------------------
    def snapshot(self) -> Dict[tuple, str]:
        """快照当前全部 Sns 缓存 key → 路径。"""
        return self.mdb.snapshot_cache_keys()

    def diff(self, before: Dict[tuple, str]) -> Dict[tuple, str]:
        """相对基线 ``before`` 的新增 key → 路径。"""
        return self.mdb.diff_cache_keys(before)

    def poll(self, before: Dict[tuple, str], interval: float = 0.3,
             timeout: float = 15.0) -> Dict[tuple, str]:
        """轮询新增 key（点击/滚动触发下载后调用）。"""
        return self.mdb.poll_new_cache_keys(before, poll_interval=interval,
                                            timeout=timeout)

    # ------------------------------------------------------------------
    # 固化导出（无需 UI）
    # ------------------------------------------------------------------
    def mapping(self) -> Dict[str, Any]:
        """读取当前映射表（不存在时返回空 dict）。"""
        if not os.path.isfile(self.mapping_path):
            return {}
        try:
            with open(self.mapping_path, "r", encoding="utf-8") as fp:
                return json.load(fp)
        except (OSError, ValueError) as e:
            wxlog.debug(f'读取映射失败：{e}')
            return {}

    def export(self, key: tuple, path: str, tid: Optional[int] = None,
               username: str = "", nickname: str = "",
               create_time: int = 0, media_index: int = 0,
               kind: str = "image") -> dict:
        """解密单个缓存 key 并固化到 ``<export_root>/<tid|unknown>/``。

        幂等由底层 :meth:`MomentDB.export_cache_key` 保证。
        """
        group = str(tid) if tid else "unknown"
        group_dir = os.path.join(self.export_root, group)
        for d in (group_dir, os.path.dirname(self.mapping_path)):
            if not d:
                continue
            try:
                os.makedirs(d, exist_ok=True)
            except OSError as e:
                return {"status": "error", "reason": f"mkdir: {e}"}
        return self.mdb.export_cache_key(
            key, path, export_dir=group_dir, tid=tid, username=username,
            nickname=nickname, create_time=create_time,
            media_index=media_index, kind=kind,
            mapping_path=self.mapping_path)

    def export_new(self, new_keys: Dict[tuple, str], **meta) -> List[dict]:
        """把 ``diff``/``poll`` 得到的新增 key 全部固化导出。"""
        return [self.export(k, p, **meta) for k, p in sorted(new_keys.items())]

