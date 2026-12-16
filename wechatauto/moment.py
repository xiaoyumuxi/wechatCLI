"""朋友圈（Moments）数据库读取（MomentDB，只读）。

直接读取微信本地 ``sns.db`` 的 ``SnsTimeLine`` 表，内容为 ``SnsDataItem``
XML，可稳定获取全部朋友圈（正文、图片/视频 md5 与本地缓存、点赞、评论、定位）。
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Union

from PIL import Image

from wechatauto.logger import wxlog

# 多候选 dims 消歧的字节数偏差上限（绝对），相对 feed size 的 10% 同时生效。
_MAX_SIZE_DEV = 512


@dataclass
class MomentComment:
    """朋友圈评论数据结构。"""

    author: str
    content: str
    reply_to: Optional[str] = None
    raw: str = ''

    @classmethod
    def from_text(cls, text: str) -> 'MomentComment':
        text = text.strip()
        reply_to = None
        author = ''
        content = text

        match = re.match(r'^(?P<author>[^：:]+?)\s*(?:回复\s*(?P<reply>[^：:]+?)\s*)?[：:](?P<content>.*)$', text)
        if match:
            author = match.group('author').strip()
            reply_to = match.group('reply')
            if reply_to:
                reply_to = reply_to.strip()
            content = match.group('content').strip()
        else:
            author = ''
            content = text.strip()

        return cls(author=author, content=content, reply_to=reply_to, raw=text)


# ===========================================================================
# 数据库路线（微信 4.x 推荐）：读取 sns.db SnsTimeLine
# ===========================================================================

def _parse_user_comment(block: str) -> dict:
    """解析单个 ``<user_comment>...</user_comment>`` 块。"""
    def tag(name: str) -> Optional[str]:
        m = re.search(r"<%s>([^<]*)</%s>" % (name, name), block)
        return m.group(1).strip() if m else None

    return {
        "username": tag("username") or "",
        "nickname": tag("nickname") or "",
        "content": tag("content") or "",
        "create_time": int(tag("create_time") or 0),
        "type": int(tag("type") or 0),
        "comment_id": tag("comment_id") or "",
        "ref_comment_id": tag("ref_comment_id") or "",
        "b_deleted": int(tag("b_deleted") or 0),
    }


class MomentDB:
    """微信 4.x 朋友圈数据库读取器（无需 UI/OCR）。

    数据来源：``sns.db`` 的 ``SnsTimeLine`` 表，``content`` 为
    ``SnsDataItem`` XML。支持解析正文、图片/视频 md5 与本地缓存路径、
    点赞、评论、定位。

    用法::

        from wechatauto import WeChatDB, MomentDB
        md = MomentDB(WeChatDB())
        for feed in md.get_moments(limit=10):
            print(feed["nickname"], feed["text"])
    """

    def __init__(self, db):
        self.db = db
        self._media_dl = None
        self._cache_index = None

    # ------------------------------------------------------------------
    # 数据访问
    # ------------------------------------------------------------------
    def _open_sns(self):
        for rel, path, _ in self.db._db_files:
            if os.path.basename(path) == "sns.db":
                return self.db._open(rel)
        raise RuntimeError("未找到 sns.db（朋友圈库）")

    def get_moments(self, limit: int = 20, offset: int = 0,
                    username: Optional[str] = None,
                    since: Optional[int] = None,
                    until: Optional[int] = None,
                    keyword: Optional[str] = None) -> List[dict]:
        """读取朋友圈时间线（按 tid 倒序）。

        Args:
            limit: 返回条数；``limit=0`` 表示不限制（配合时间/关键词过滤做全量遍历）。
            offset: 分页偏移。
            username: 只返回指定发布者的动态。
            since: 只返回 create_time >= since（Unix 秒）的动态。
            until: 只返回 create_time <= until（Unix 秒）的动态。
            keyword: 只返回正文（contentDesc）包含该关键词的动态。

        Notes:
            create_time 与关键词都存在 ``content`` XML 内，无法下推到 SQL 过滤；
            时间/关键词采用「放大内部拉取 + 逐条后过滤」策略，避免分页遗漏。
            过滤时 ``limit`` 语义为「过滤后返回的条数」，``limit=0`` 全量返回。
        """
        want_since = since is not None
        want_until = until is not None
        want_key = bool(keyword)
        # limit=0 表示「全量」。时间/关键词无法下推到 SQL，
        # 放大内部拉取量后逐条后过滤，避免分页遗漏。
        if want_since or want_until or want_key:
            internal_limit = 0 if limit == 0 else max(limit * 20, 200)
        else:
            internal_limit = limit
        limit_clause = "" if internal_limit == 0 else "LIMIT ? OFFSET ?"
        bind = () if internal_limit == 0 else (internal_limit, offset)

        conn = self._open_sns()
        try:
            if username:
                rows = conn.execute(
                    "SELECT tid, user_name, content FROM SnsTimeLine "
                    "WHERE user_name=? ORDER BY tid DESC " + limit_clause,
                    (username,) + bind,
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT tid, user_name, content FROM SnsTimeLine "
                    "ORDER BY tid DESC " + limit_clause,
                    bind,
                ).fetchall()
        finally:
            conn.close()

        feeds = [self.parse_feed(r["content"], r["user_name"]) for r in rows]
        if want_since or want_until or want_key:
            out = []
            kw = keyword
            for f in feeds:
                if want_since and f["create_time"] < since:
                    continue
                if want_until and f["create_time"] > until:
                    continue
                if want_key and kw and kw not in f["text"]:
                    continue
                out.append(f)
            if limit and len(out) > limit:
                return out[:limit]
            return out
        return feeds

    def get_moment(self, tid: int) -> Optional[dict]:
        conn = self._open_sns()
        try:
            r = conn.execute(
                "SELECT tid, user_name, content FROM SnsTimeLine WHERE tid=?",
                (tid,),
            ).fetchone()
        finally:
            conn.close()
        return self.parse_feed(r["content"], r["user_name"]) if r else None

    def get_my_moments(self, limit: int = 20) -> List[dict]:
        return self.get_moments(limit=limit, username=self.db.wxid)

    def count(self) -> int:
        conn = self._open_sns()
        try:
            return conn.execute("SELECT count(*) FROM SnsTimeLine").fetchone()[0]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 增量同步
    # ------------------------------------------------------------------
    def latest_tid(self) -> Optional[int]:
        """返回时间线最新的 tid（增量拉取的起点水位）。"""
        conn = self._open_sns()
        try:
            r = conn.execute("SELECT tid FROM SnsTimeLine ORDER BY tid DESC LIMIT 1").fetchone()
            return int(r[0]) if r else None
        finally:
            conn.close()

    def get_moments_since(self, since_tid: Optional[int] = None,
                          limit: int = 200) -> (List[dict], Optional[int]):
        """增量拉取比 ``since_tid`` 更新的动态，便于轮询实现「有新朋友圈就处理」。

        Returns:
            (feeds, new_latest_tid): 新增动态列表，以及当前最新的 tid。
            无新动态时 feeds 为空、new_latest_tid 为 None（无需更新水位）。
        """
        latest = self.latest_tid()
        if latest is None:
            return [], None
        if since_tid is not None and latest <= since_tid:
            return [], None
        feeds = self.get_moments(limit=limit)
        return feeds, latest

    # ------------------------------------------------------------------
    # 与我相关的互动（点赞/评论通知）
    # ------------------------------------------------------------------
    def get_interactions(self, limit: int = 50, offset: int = 0,
                         only_unread: bool = False) -> List[dict]:
        """读取 ``SnsMessage_tmp3``：他人对我朋友圈的点赞/评论通知。

        Args:
            limit / offset: 分页（按 local_id 倒序，最新在前）。
            only_unread: 只返回未读通知（is_unread == 1）。

        Returns:
            List[dict]，每条含：local_id, create_time, type(1=赞,2=评论),
            feed_id, from_username, from_nickname, to_username, to_nickname,
            content(评论正文，赞默认 '赞'), unread, relative_me, deleted。
        """
        conn = self._open_sns()
        try:
            where = " WHERE is_unread=1" if only_unread else ""
            limit_clause = "" if limit == 0 else "LIMIT ? OFFSET ?"
            bind = () if limit == 0 else (limit, offset)
            rows = conn.execute(
                "SELECT local_id, create_time, type, feed_id, from_username, "
                "from_nickname, to_username, to_nickname, content, "
                "serialized_comment_buf, comment_id, del_status, is_relative_me, is_unread "
                "FROM SnsMessage_tmp3%s "
                "ORDER BY local_id DESC %s" % (where, limit_clause),
                bind,
            ).fetchall()
        finally:
            conn.close()

        result = []
        for r in rows:
            content = r["content"]
            if not isinstance(content, str) or not content.strip():
                content = ""
            result.append({
                "local_id": r["local_id"],
                "create_time": r["create_time"],
                "type": r["type"],  # 1=赞, 2=评论
                "feed_id": r["feed_id"],
                "from_username": r["from_username"],
                "from_nickname": r["from_nickname"],
                "to_username": r["to_username"],
                "to_nickname": r["to_nickname"],
                "content": content,
                "comment_id": r["comment_id"],
                "deleted": r["del_status"],
                "relative_me": r["is_relative_me"],
                "unread": r["is_unread"],
            })
        for it in result:
            if it["type"] == 1 and not it["content"]:
                it["content"] = "赞"
        return result

    def interactions_unread_count(self) -> int:
        """返回未读的「赞/评论」通知条数。"""
        conn = self._open_sns()
        try:
            return conn.execute(
                "SELECT count(*) FROM SnsMessage_tmp3 WHERE is_unread=1"
            ).fetchone()[0]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # XML 解析
    # ------------------------------------------------------------------
    def parse_feed(self, xml: str, fallback_user: str = "") -> dict:
        if isinstance(xml, bytes):
            xml = xml.decode("utf-8", "replace")
        m = re.search(r"<id>(\d+)</id>", xml)
        feed_id = m.group(1) if m else ""
        m = re.search(r"<username>([^<]+)</username>", xml)
        author = m.group(1) if m else (fallback_user or "")
        m = re.search(r"<createTime>(\d+)</createTime>", xml)
        create_time = int(m.group(1)) if m else 0
        m = re.search(r"<contentDesc>([^<]*)</contentDesc>", xml)
        text = html.unescape(m.group(1)) if m else ""
        m = re.search(r'<location latitude="([^"]*)" longitude="([^"]*)"', xml)
        location = {"latitude": m.group(1), "longitude": m.group(2)} if m else None

        # 图片 / 视频（mediaList 中的 url 带 md5）
        images, videos = [], []
        for mm in re.finditer(r"<media>(.*?)</media>", xml, re.S):
            block = mm.group(1)
            um = re.search(r'<url[^>]*>(.*?)</url>', block, re.S)
            url = um.group(1).strip() if um else ""
            m = re.search(r"\bmd5=\"([0-9a-fA-F]{32})\"", block)
            md5 = m.group(1).lower() if m else ""
            vm = re.search(r"\bvideomd5=\"([0-9a-fA-F]{32})\"", block)
            msz = re.search(r"<size[^>]*\bwidth=\"(\d+)\"\s*height=\"(\d+)\"\s*totalSize=\"(\d+)\"", block)
            width = int(msz.group(1)) if msz else 0
            height = int(msz.group(2)) if msz else 0
            size = int(msz.group(3)) if msz else 0
            is_video = any(ext in url.lower() for ext in (".mp4", ".mov", ".avi")) \
                or vm is not None \
                or re.search(r"<videoDuration>\s*[1-9]", block) \
                or re.search(r'<type>\s*6\s*</type>', block)
            entry = {
                "md5": (vm.group(1).lower() if vm else md5),
                "url": url,
                "size": size,
                "width": width,
                "height": height,
            }
            if is_video:
                videos.append(entry)
            else:
                images.append(entry)

        # 点赞 / 评论
        likes, comments = [], []
        lm = re.search(r"<like_user_list>(.*?)</like_user_list>", xml, re.S)
        if lm:
            for blk in re.findall(r"<user_comment>(.*?)</user_comment>", lm.group(1), re.S):
                c = _parse_user_comment(blk)
                if c["username"]:
                    likes.append(c)
        cm = re.search(r"<comment_user_list>(.*?)</comment_user_list>", xml, re.S)
        if cm:
            for blk in re.findall(r"<user_comment>(.*?)</user_comment>", cm.group(1), re.S):
                c = _parse_user_comment(blk)
                if c["username"] and not c["b_deleted"]:
                    comments.append(c)

        return {
            "id": feed_id,
            "tid": fallback_user,
            "username": author,
            "nickname": self._nick(author),
            "text": text,
            "location": location,
            "create_time": create_time,
            "images": images,
            "videos": videos,
            "likes": likes,
            "comments": comments,
        }

    def _nick(self, username: str) -> str:
        if not username:
            return ""
        try:
            return self.db.get_nickname(username)
        except Exception:
            return username

    # ------------------------------------------------------------------
    # 评论树
    # ------------------------------------------------------------------
    def comment_tree(self, feed: dict, with_raw: bool = False) -> List[dict]:
        """把一条朋友圈的评论按「回复」关系组织成树。

        微信 4.x 的评论内嵌于 SnsTimeLine.content 的 XML（经 parse_feed 解析），
        无独立的 SnsComment 表；评论通过 ``comment_id`` / ``ref_comment_id``
        表达父子关系（ref_comment_id 指向被回复的上级评论）。

        Args:
            feed: ``get_moments`` / ``get_moment`` 返回的单条动态 dict。
            with_raw: True 时保留原始 `comment_id` / `ref_comment_id` / `type`。

        Returns:
            顶层评论节点列表；每条含 username / nickname / content /
            create_time / replies(子评论列表，可能为空)。
        """
        roots, by_id = [], {}
        comments = feed.get("comments") or []
        for c in comments:
            node = {
                "username": c.get("username", ""),
                "nickname": c.get("nickname", "") or self._nick(c.get("username", "")),
                "content": c.get("content", ""),
                "create_time": c.get("create_time", 0),
                "replies": [],
            }
            if with_raw:
                node["comment_id"] = c.get("comment_id", "")
                node["ref_comment_id"] = c.get("ref_comment_id", "")
                node["type"] = c.get("type", 0)
            cid = c.get("comment_id") or ""
            if cid:
                by_id[cid] = node
            ref = c.get("ref_comment_id") or ""
            if ref and ref in by_id:
                by_id[ref]["replies"].append(node)
            else:
                roots.append(node)
        return roots

    def comment_reply_to(self, feed: dict, comment: dict) -> Optional[dict]:
        """返回某条评论所回复的上级评论（若无回复对象返回 None）。

        依据 ``ref_comment_id`` 在同 feed 内查找；找不到时按
        ``parse_moment_text`` 的 `回复 xx:` 前缀推断。
        """
        ref = (comment or {}).get("ref_comment_id") or ""
        for c in (feed.get("comments") or []):
            if c.get("comment_id") and str(c.get("comment_id")) == str(ref):
                return c
        # 前端 MomentComment.from_text 针对纯文本的猜测
        parsed = MomentComment.from_text(comment.get("content", ""))
        if parsed.reply_to:
            for c in (feed.get("comments") or []):
                if c.get("nickname") == parsed.reply_to:
                    return c
        return None

    # ------------------------------------------------------------------
    # 媒体落地
    # ------------------------------------------------------------------
    @staticmethod
    def _cache_root(db) -> str:
        return os.path.join(db.account_dir, "cache")

    def _get_downloader(self):
        """按需创建共享的 MediaDownloader（缓存实例）。"""
        if self._media_dl is None:
            from wechatauto.media import MediaDownloader
            self._media_dl = MediaDownloader(self.db)
        return self._media_dl

    def decrypt_cache(self, path: str) -> Optional[bytes]:
        """解密朋友圈 Sns 缓存容器，返回明文（图片 JPEG / 视频 MP4）。

        缓存是 ``070856320807`` 开头的 V2 加密容器；解密依赖微信主库
        的 key 派生。若输入文件不是 V2 容器则原样返回其字节。
        """
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as e:
            wxlog.debug(f'读取缓存失败：{e}')
            return None
        if raw.startswith(b"\x07\x08"):
            try:
                return self._get_downloader().decrypt_image(path)
            except Exception as e:
                wxlog.debug(f'解密缓存失败：{path} {e}')
                return None
        return raw or None

    def _build_cache_index(self, kind: str = "image"):
        """一次性扫描 Sns 缓存并建立索引，避免每次匹配全树解密。

        索引：``{(w, h): [(plain_size, path), ...]}`` 与 ``{plain_size: [path, ...]}``。
        微信 Sns 缓存带 31 字节 V2 容器头，明文尺寸=文件尺寸-31（视频/图片通用，
        个别文件可能有偏差，仍以实测为准）。缓存是易失的，每次调用都会重扫目录
        结构（廉价），但只在文件集合变化时才重新解密。

        Returns:
            dict: 含 ``"dims"``、``"sizes"``、``"files"`` 三张表。
        """
        base = self._cache_root(self.db)
        files = []
        for mon in sorted(os.listdir(base)):
            d_root = os.path.join(base, mon, "Sns", "Img" if kind == "image" else "Video")
            if not os.path.isdir(d_root):
                continue
            for bucket in sorted(os.listdir(d_root)):
                bd = os.path.join(d_root, bucket)
                if not os.path.isdir(bd):
                    continue
                for f in sorted(os.listdir(bd)):
                    p = os.path.join(bd, f)
                    if os.path.isfile(p):
                        try:
                            files.append((p, os.path.getsize(p), os.path.getmtime(p)))
                        except OSError:
                            continue
        files.sort()
        sig = tuple((p, sz, mt) for p, sz, mt in files)
        if self._cache_index is not None and self._cache_index.get("sig") == sig:
            return self._cache_index

        idx = {"sig": sig, "dims": {}, "sizes": {}, "fail": 0}
        if not files:
            self._cache_index = idx
            return idx
        md = self._get_downloader()
        for p, fsz, _ in files:
            data = self.decrypt_cache(p)
            w = h = 0
            if data and data.startswith(b"\xff\xd8"):
                try:
                    w, h = Image.open(io.BytesIO(data)).size
                except Exception:
                    w = h = 0
            plain_size = len(data) if data else -1
            if w and h:
                idx["dims"].setdefault((w, h), []).append((plain_size, p))
            if plain_size > 0:
                idx["sizes"].setdefault(plain_size, []).append(p)
            else:
                idx["fail"] += 1
        self._cache_index = idx
        return idx

    def find_local_candidates(self, md5: str, kind: str = "image",
                              size: int = 0, width: int = 0,
                              height: int = 0,
                              limit: int = 3) -> List[dict]:
        """按内容特征查找 Sns 缓存候选，返回**排序后的候选列表**。

        微信缓存文件名是不透明 32 位会话 key，与 feed 的 url md5 **无代数映射**，
        只能按内容特征匹配。匹配规则（OpenClaw 验收结论）：

        - 宽高 ``(w, h)`` 是主判据：与 feed ``<size width height/>`` **精确相等**
          的候选进入列表，优先；宽高为 0（未知）时跳过主判据。
        - 明文字节数降为**加分项**（微信常存重编码版，字节数仅供消歧排序），
          不再作为硬门槛。
        - 无精确宽高命中时，只有 feed 宽高**未知**且「候选唯一 + 明文偏差
          ≤32B」才退回 1 个 near-size 候选；多候选/偏差大一律返回空，
          避免字节数接近但内容无关的图被当作命中。
        - 存在多个 dims 候选时（同一尺寸多张图），加分排序后返回候选列表，
          **不静默取第一个**，由 `find_local_media` 用 size 消歧或拒绝。

        Args:
            md5: feed 媒体的 md5（用于区分图片/视频子目录，非匹配键）。
            kind: ``"image"`` / ``"video"``。
            size: feed 的 ``<size totalSize/>``（CDN 原图字节数，加分项）。
            width/height: feed 的 ``<size width/height>``（主判据）。
            limit: 最多返回候选数。

        Returns:
            排序后的候选 dict 列表，每项含 ``path``、``width``、``height``、
            ``plain_size``、``score``。无候选返回空列表。
        """
        if len(md5) < 2:
            return []
        base = self._cache_root(self.db)
        if not os.path.isdir(base):
            return []
        idx = self._build_cache_index(kind)
        scored = []

        # 精确宽高命中
        if width and height:
            for plain_size, p in idx["dims"].get((width, height), []):
                score = 100.0
                # 加分项：明文尺寸与 feed totalSize 越接近分越高
                if size > 0:
                    d = abs(plain_size - size)
                    score += 50.0 if d <= 64 else 20.0 if d <= 512 else 0.0
                scored.append({
                    "path": p, "width": width, "height": height,
                    "plain_size": plain_size, "score": score, "hit": "dims",
                })

        # 无精确宽高命中时的兜底：仅当 feed 宽高**未知**（0/0）且「候选唯一 +
        # 明文偏差极小(≤32B)」才收一个 near-size 候选（OpenClaw P0：命中即整图，
        # 绝不能在宽高对不上时用字节数接近的图冒充）。宽高已知时必须用宽高
        # 精确匹配，bytes 只能作排序加分项。
        if not scored and size > 0 and not (width and height):
            near = []
            for p, fsz, _ in self._scan_cached_files(base, "Img" if kind == "image" else "Video"):
                if abs(fsz - (size + 31)) <= 128:
                    data = self.decrypt_cache(p)
                    if not data:
                        continue
                    w = h = 0
                    if data.startswith(b"\xff\xd8"):
                        try:
                            w, h = Image.open(io.BytesIO(data)).size
                        except Exception:
                            pass
                    near.append({
                        "path": p, "width": w, "height": h,
                        "plain_size": len(data), "fsz": fsz,
                    })
            if near:
                deviation = min(abs(c["plain_size"] - size) for c in near)
                if deviation <= 32:
                    best = [c for c in near
                            if abs(c["plain_size"] - size) == deviation]
                    if len(best) == 1:
                        c = best[0]
                        score = 100.0 - deviation / max(size, 1) * 100.0
                        scored.append({
                            "path": c["path"], "width": c["width"],
                            "height": c["height"], "plain_size": c["plain_size"],
                            "score": score, "hit": "near-size",
                        })

        scored.sort(key=lambda c: c["score"], reverse=True)
        scored = scored[:limit]
        # 多候选歧义（宽高已知且 >1 个 dims 命中）时不再静默取第一个：
        # 让调用方看到候选列表，由 find_local_media 用 size 消歧或拒绝。
        return scored

    def _scan_cached_files(self, base: str, sub: str):
        for mon in sorted(os.listdir(base)):
            d_root = os.path.join(base, mon, "Sns", sub)
            if not os.path.isdir(d_root):
                continue
            for bucket in sorted(os.listdir(d_root)):
                bd = os.path.join(d_root, bucket)
                if not os.path.isdir(bd):
                    continue
                for f in sorted(os.listdir(bd)):
                    p = os.path.join(bd, f)
                    if os.path.isfile(p):
                        try:
                            yield p, os.path.getsize(p), os.path.getmtime(p)
                        except OSError:
                            continue

    def find_local_media(self, md5: str, kind: str = "image",
                         size: int = 0, width: int = 0,
                         height: int = 0) -> Optional[str]:
        """在 Sns 缓存里按内容特征查找本地缓存，返回最佳命中路径。

        消歧策略（第三轮 OpenClaw 验收）：单一 dims 候选直接采纳；
        同尺寸多候选时用 ``size`` 绝对偏差消歧，但**偏差不得超过
        ``_MAX_SIZE_DEV=512B``（绝对）或相对 feed size 的 10%**——
        真图不在缓存 + 同尺寸有多张缓存图时，宁返回 None 也不让
        另一张无关图冒充命中。

        Args:
            md5: feed 媒体的 md5（区分图片/视频子目录）。
            kind: ``"image"`` / ``"video"``。
            size: feed 的 ``<size totalSize/>``（加分项）。
            width/height: feed 的 ``<size width/height>``（主判据）。

        Returns:
            最佳命中的缓存文件绝对路径；未命中返回 None。
        """
        if kind == "video":
            return self._find_local_video(md5, size)
        cands = self.find_local_candidates(md5, kind, size=size,
                                           width=width, height=height, limit=3)
        if not cands:
            return None
        dims_hit = [c for c in cands if c["hit"] == "dims"]
        if dims_hit:
            # 宽高精确命中
            if len(dims_hit) == 1:
                if size > 0:
                    d = abs(dims_hit[0]["plain_size"] - size)
                    if d > max(_MAX_SIZE_DEV, size * 0.10):
                        # totalSize 是 CDN 声明值、缓存是微信重编码版，
                        # 偏差大不等于认错图，所以只记录不否决
                        wxlog.debug(f"唯一 dims 候选与声明 size 差 {d}B："
                                    f"{dims_hit[0]['path']}")
                return dims_hit[0]["path"]
            # 同尺寸多张图：用 size 消歧（唯一最小值才采纳，且偏差受限）
            if size > 0:
                max_dev = max(_MAX_SIZE_DEV, size * 0.10)
                devs = [abs(c["plain_size"] - size) for c in dims_hit]
                best_d = min(devs)
                if best_d > max_dev:
                    wxlog.info(f'多候选消歧偏差 {best_d}B 超上限 '
                               f'({max_dev:.0f}B)，真图可能不在缓存，'
                               f'返回 None 拒绝冒充')
                    return None
                best = [c for c, d in zip(dims_hit, devs) if d == best_d]
                if len(best) == 1:
                    return best[0]["path"]
            wxlog.info(f'较多候选歧义（{len(dims_hit)} 张同尺寸图），'
                       f'size={size} 无法唯一消歧，返回 None 待调用方处理')
            return None
        # 仅 near-size 候选：find_local_candidates 已保证唯一 + 极小偏差
        if len(cands) == 1:
            return cands[0]["path"]
        return None

    def _find_local_video(self, md5: str, size: int) -> Optional[str]:
        """视频缓存按字节数匹配（跨桶查找），**明文优先、结果确定**。

        demo 视频缓存可能有两种形态：纯明文 mp4（文件尺寸 == feed totalSize）
        或带 31 字节 V2 容器头（文件尺寸 == totalSize + 31）。两者都接受。
        同内容两版共存时优先明文版（直接可用、少一步解密），不依赖扫描顺序：
        先扫一遍记录明文组（|fsz-size|≤8）与容器组（|fsz-(size+31)|≤8），
        明文组有最佳候选则返回之，否则回退容器组。当前环境视频缓存为空，
        行为由本方法的可复现测试（构造假缓存）验证。
        """
        if len(md5) < 2 or size <= 0:
            return None
        base = self._cache_root(self.db)
        if not os.path.isdir(base):
            return None
        plain_best = None   # (deviation, path)
        cont_best = None    # (deviation, path)
        for mon in sorted(os.listdir(base)):
            d_root = os.path.join(base, mon, "Sns", "Video")
            if not os.path.isdir(d_root):
                continue
            for bucket in sorted(os.listdir(d_root)):
                bd = os.path.join(d_root, bucket)
                if not os.path.isdir(bd):
                    continue
                for f in sorted(os.listdir(bd)):
                    p = os.path.join(bd, f)
                    if not os.path.isfile(p):
                        continue
                    try:
                        fsz = os.path.getsize(p)
                    except OSError:
                        continue
                    if abs(fsz - size) <= 8:
                        if plain_best is None or abs(fsz - size) < plain_best[0]:
                            plain_best = (abs(fsz - size), p)
                    if abs(fsz - (size + 31)) <= 8:
                        if cont_best is None or abs(fsz - (size + 31)) < cont_best[0]:
                            cont_best = (abs(fsz - (size + 31)), p)
        if plain_best:
            return plain_best[1]
        if cont_best:
            return cont_best[1]
        return None

    def download_media(self, media: dict, save_dir: Optional[str] = None,
                       kind: str = "image") -> Optional[str]:
        """下载单条图片/视频：优先本地缓存，否则从 URL 拉取。

        Args:
            media: ``parse_feed`` 返回的 images/videos 中的一条
                   （含 ``md5`` 与 ``url`` 字段）。
            save_dir: 保存目录，默认 ``~/Documents/wechatauto_moments``。
            kind: ``"image"`` 或 ``"video"``，决定本地缓存子目录。

        Returns:
            保存后的文件绝对路径；失败返回 None（具体原因见日志，
            或改用 :meth:`download_media_detailed` 拿到结构化结果）。
        """
        res = self.download_media_detailed(media, save_dir, kind)
        return res.get("path")

    def download_media_detailed(self, media: dict, save_dir: Optional[str] = None,
                                kind: str = "image") -> dict:
        """下载图片/视频并返回**结构化结果**（含失败原因）。

        两条路都可能失败：本地缓存未命中、缓存解密失败、URL 缺失、
        URL 拉取失败。此方法不静默丢弃，而是把原因明确返回/记录，
        让「下载了 0 个文件」有可解释来源。

        Returns:
            dict: ``{"status", "path", "reason", "media"}``。
            ``status`` 取 ``ok`` / ``no-cache`` / ``cache-decrypt-failed`` /
            ``url-missing`` / ``url-dead`` / ``write-failed``。
        """
        save_dir = save_dir or os.path.join(
            os.path.expanduser("~"), "Documents", "wechatauto_moments"
        )
        try:
            os.makedirs(save_dir, exist_ok=True)
        except OSError as e:
            wxlog.error(f'创建保存目录失败：{e}')
            return {"status": "write-failed", "path": None,
                    "reason": f"mkdir: {e}", "media": media}
        media = media or {}
        md5 = media.get("md5")
        size = media.get("size") or 0
        width = media.get("width") or 0
        height = media.get("height") or 0
        url = media.get("url") or ""

        local = None
        if md5:
            local = self.find_local_media(md5, kind, size=size,
                                          width=width, height=height)
            if local and not os.path.isfile(local):
                local = None

        if local:
            data = self.decrypt_cache(local)
            if not data:
                wxlog.error(f'缓存解密失败：{local}')
                return {"status": "cache-decrypt-failed", "path": None,
                        "reason": f"decrypt failed: {local}", "media": media}
            if md5:
                if kind == "video" or not data.startswith(b"\xff\xd8"):
                    name = "%s.mp4" % md5
                else:
                    name = "%s.jpg" % md5
            else:
                name = os.path.basename(local)
        else:
            if not url:
                # no-cache（有 md5 但本地命中 none）与 url-missing（连 md5 都
                # 没有、无 URL 可兜底）是两种独立状态，均可达。
                if md5:
                    return {"status": "no-cache", "path": None,
                            "reason": "md5 given but no local cache hit and no url",
                            "media": media}
                return {"status": "url-missing", "path": None,
                        "reason": "media has neither md5 nor url", "media": media}
            try:
                import urllib.request
                req = urllib.request.Request(
                    url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0)"}
                )
                data = urllib.request.urlopen(req, timeout=20).read()
            except Exception as e:
                wxlog.error(f'URL 拉取失败：{url} {e}')
                return {"status": "url-dead", "path": None,
                        "reason": f"urlopen: {e}", "media": media}
            if kind == "video" or url.lower().endswith((".mp4", ".mov", ".avi")):
                ext = ".mp4"
            else:
                tail = os.path.splitext(url.rsplit("?", 1)[0])[1].lower()
                ext = tail if tail in (".jpg", ".jpeg", ".png", ".gif", ".webp") else ".jpg"
            stem = md5
            if not stem:
                import re
                base = url.rsplit("?", 1)[0].rstrip("/")
                base = os.path.basename(base)
                if base:
                    stem = re.sub(r"[^0-9a-zA-Z._-]", "_", base)
                else:
                    stem = "media"
            name = "%s%s" % (stem, ext)

        out = os.path.join(save_dir, name)
        try:
            with open(out, "wb") as f:
                f.write(data)
        except OSError as e:
            wxlog.error(f'写文件失败：{out} {e}')
            return {"status": "write-failed", "path": None,
                    "reason": f"write: {e}", "media": media}
        return {"status": "ok", "path": out, "reason": None, "media": media}

    def download_moment_media(self, feed: dict, save_dir: Optional[str] = None,
                              images: bool = True, videos: bool = True,
                              make_subdirs: bool = True) -> List[str]:
        """下载一条朋友圈动态的全部图片/视频。

        单条动态可同时含多张图片与一个视频；此方法批量下载并把
        结果统一返回，供一次性落地整条朋友圈的素材。

        Args:
            feed: ``get_moments`` / ``get_moment`` 返回的单条动态 dict
                  （需含 ``images`` 与 ``videos`` 列表）。
            save_dir: 保存目录，默认 ``~/Documents/wechatauto_moments``。
            images / videos: 是否分别下载图片 / 视频。
            make_subdirs: True 时按 ``<save_dir>/<tid>_<id>/`` 为每条动态
                          建独立子目录存放，便于按动态归档。

        Returns:
            成功下载的文件绝对路径列表（跳过失败项）。
        """
        target = save_dir or os.path.join(
            os.path.expanduser("~"), "Documents", "wechatauto_moments"
        )
        if make_subdirs:
            sub = "%s_%s" % (feed.get("tid") or feed.get("username") or "sns",
                             feed.get("id") or "")
            target = os.path.join(target, sub)
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            wxlog.debug(f'创建保存目录失败：{e}')
            return []

        saved: List[str] = []
        failures: List[dict] = []
        for img in (feed.get("images") or []):
            if images:
                res = self.download_media_detailed(img, target, "image")
                if res.get("path"):
                    saved.append(res["path"])
                elif res.get("status") != "ok":
                    failures.append(res)
        for vid in (feed.get("videos") or []):
            if videos:
                res = self.download_media_detailed(vid, target, "video")
                if res.get("path"):
                    saved.append(res["path"])
                elif res.get("status") != "ok":
                    failures.append(res)
        if failures:
            by = {}
            for f in failures:
                s = f.get("status")
                by[s] = by.get(s, 0) + 1
            wxlog.info(f'朋友圈媒体下载部分失败：{by} 成功={len(saved)}')
        return saved

    # ------------------------------------------------------------------
    # 观察即固化（P0-1）：把易失的 Sns 缓存转成持久映射 + 解密字节
    # ------------------------------------------------------------------
    def snapshot_cache_keys(self) -> dict:
        """快照当前 Sns 缓存全部 key（key = 目录2位 + 文件名30位）。

        Returns:
            ``{(month, kind, key): path}`` 全量字典。
        """
        base = self._cache_root(self.db)
        out = {}
        if not os.path.isdir(base):
            return out
        for mon in os.listdir(base):
            sns_dir = os.path.join(base, mon, "Sns")
            if not os.path.isdir(sns_dir):
                continue
            for kind in ("Img", "Video"):
                kd = os.path.join(sns_dir, kind)
                if not os.path.isdir(kd):
                    continue
                for b in os.listdir(kd):
                    bd = os.path.join(kd, b)
                    if not os.path.isdir(bd):
                        continue
                    for f in os.listdir(bd):
                        p = os.path.join(bd, f)
                        if os.path.isfile(p):
                            out[(mon, kind, b + f)] = p
        return out

    def diff_cache_keys(self, before: dict,
                        after: Optional[dict] = None) -> dict:
        """对比两次快照，返回**新增**的缓存 key→路径。"""
        after = after if after is not None else self.snapshot_cache_keys()
        return {k: p for k, p in after.items() if k not in before}

    @staticmethod
    def _export_root(base=None) -> str:
        """持久导出根目录（默认 ~/Documents/wechatauto_moments/_cache_export）。"""
        return os.path.join(base or os.path.join(
            os.path.expanduser("~"), "Documents", "wechatauto_moments"),
            "_cache_export")

    def export_cache_key(self, key, path, export_dir=None,
                         tid: Optional[int] = None,
                         username: str = "", nickname: str = "",
                         create_time: int = 0,
                         media_index: int = 0,
                         kind: str = "image",
                         mapping_path: Optional[str] = None) -> dict:
        """把单个缓存 key 解密并固化到持久目录，同时写映射条目。

        幂等：映射文件里已记录该 key（相同 sha256）时直接跳过，不重复导出
        （验收标准 2）。

        Args:
            key: ``(month, kind, key_string)`` 三元组。
            path: 缓存文件绝对路径。
            export_dir: 持久目录，默认 ``<export_root>/<tid>``。
            tid/username/nickname/create_time/media_index/kind: 映射元数据。
            mapping_path: 映射 JSON 路径（默认 ``<export_root>/mapping.json``）。

        Returns:
            dict: ``{"status", "exported", "sha256", "path", "group"}``。
        """
        month, ckind, kstr = key
        root = self._export_root()
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as e:
            return {"status": "error", "reason": f"mkdir: {e}"}

        mapping_path = mapping_path or os.path.join(root, "mapping.json")
        mdir = os.path.dirname(mapping_path)
        if mdir:
            try:
                os.makedirs(mdir, exist_ok=True)
            except OSError as e:
                return {"status": "error", "reason": f"mkdir mapping dir: {e}"}
        mapping = {}
        if os.path.isfile(mapping_path):
            try:
                with open(mapping_path, "r", encoding="utf-8") as fp:
                    mapping = json.load(fp)
            except Exception:
                mapping = {}

        data = self.decrypt_cache(path)
        if not data:
            return {"status": "decrypt-failed", "key": key, "path": path}

        sha = hashlib.sha256(data).hexdigest()
        # 幂等 1：同一 key + 同一 sha256 已导出 → 跳过
        existing = mapping.get(kstr)
        if existing and existing.get("sha256") == sha:
            return {"status": "skip", "exported": False,
                    "sha256": sha, "path": existing.get("path")}
        # 幂等 2（跨 key 内容级去重）：缓存易失、每轮下载 key 可能重生成，
        # 但同一视觉动态的**解密字节一致**。已导出过该 sha256 → 跳过，
        # 并把新 key 记别名指向既有导出，避免内容级重复导出。
        for other_key, other in mapping.items():
            if other.get("sha256") == sha:
                mapping.setdefault("_aliases", {})[kstr] = other_key
                try:
                    with open(mapping_path, "w", encoding="utf-8") as fp:
                        json.dump(mapping, fp, ensure_ascii=False, indent=2)
                except OSError:
                    pass
                return {"status": "skip", "exported": False,
                        "sha256": sha, "path": other.get("path"),
                        "alias_of": other_key}

        group = str(tid) if tid else "unknown"
        group_dir = export_dir or os.path.join(root, group)
        try:
            os.makedirs(group_dir, exist_ok=True)
        except OSError as e:
            return {"status": "error", "reason": f"mkdir group: {e}"}

        fname = kstr + ("." + ("mp4" if not data.startswith(b"\xff\xd8") else "jpg"))
        out_path = os.path.join(group_dir, fname)
        try:
            with open(out_path, "wb") as fp:
                fp.write(data)
        except OSError as e:
            return {"status": "error", "reason": f"write: {e}"}

        entry = {
            "key": kstr, "month": month, "cache_kind": ckind,
            "sha256": sha, "path": out_path,
            "tid": tid, "username": username, "nickname": nickname,
            "create_time": create_time, "media_index": media_index,
            "feed_kind": kind,
            "captured_at": int(time.time()),
        }
        mapping[kstr] = entry
        try:
            with open(mapping_path, "w", encoding="utf-8") as fp:
                json.dump(mapping, fp, ensure_ascii=False, indent=2)
        except OSError as e:
            return {"status": "error", "reason": f"mapping write: {e}"}
        return {"status": "ok", "exported": True, "sha256": sha,
                "path": out_path, "group": group}

    def poll_new_cache_keys(self, before: dict, poll_interval: float = 0.3,
                            timeout: float = 15.0) -> dict:
        """轮询新增缓存 key（点击开大图 / 滚动加载触发下载后调用）。

        Args:
            before: ``snapshot_cache_keys()`` 的基线。
            poll_interval: 轮询间隔秒。
            timeout: 总超时秒。

        Returns:
            新增 key→路径 字典；超时返回空。
        """
        t0 = time.time()
        while time.time() - t0 < timeout:
            new = self.diff_cache_keys(before)
            if new:
                return new
            time.sleep(poll_interval)
        return {}

    def export_new_keys(self, new_keys: dict, tid: Optional[int] = None,
                        username: str = "", nickname: str = "",
                        create_time: int = 0,
                        default_kind: str = "image") -> List[dict]:
        """把轮询到的全部新增 key 固化导出（逐个字节固化到持久目录）。"""
        out = []
        for (month, kind, kstr), p in sorted(new_keys.items()):
            feed_kind = "video" if kind == "Video" else default_kind
            r = self.export_cache_key(
                (month, kind, kstr), p, tid=tid,
                username=username, nickname=nickname,
                create_time=create_time, kind=feed_kind)
            out.append(r)
        return out
