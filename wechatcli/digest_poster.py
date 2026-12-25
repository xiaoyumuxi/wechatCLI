"""单会话对话小报：只使用调用方给出的内容和系统字体，在内存中排版。"""

import re
from datetime import datetime
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


class PosterError(Exception):
    """可直接展示给用户的海报生成错误。"""


_ACCENT = '#4556db'
_INK = '#14213d'
_MUTED = '#53617a'
_RULE = '#dce1ed'
_TINT = '#e9edff'
_PAPER = '#fffefa'
_WIDTH = 1080
_LEFT, _RIGHT = 44, _WIDTH - 44
_INSET = 24
_MAX_HEIGHT = 64000
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_MAX_IMAGE_PIXELS = 12_000_000
_FONTS = (
    ('/System/Library/Fonts/PingFang.ttc', 0),
    ('/System/Library/Fonts/Supplemental/PingFang.ttc', 0),
    ('/System/Library/Fonts/STHeiti Light.ttc', 0),
    ('/System/Library/Fonts/Supplemental/Songti.ttc', 0),
    ('C:/Windows/Fonts/msyh.ttc', 0),
    ('C:/Windows/Fonts/msyh.ttf', 0),
    ('C:/Windows/Fonts/simhei.ttf', 0),
    ('C:/Windows/Fonts/simsun.ttc', 0),
    ('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', 2),
    ('/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc', 2),
    ('/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc', 2),
    ('/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf', 0),
    ('/usr/share/fonts/truetype/wqy/wqy-microhei.ttc', 0),
    ('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc', 0),
)


def _font():
    for path, index in _FONTS:
        if not Path(path).is_file():
            continue
        try:
            font = ImageFont.truetype(path, 36, index=index)
            # 同一个缺字符号会产生相同的位图，不能只检查字宽。
            masks = {bytes(font.getmask(c)) for c in '对话小报\uffff'}
            if len(masks) == 5:
                return font
        except (OSError, ValueError):
            continue
    raise PosterError('未找到可用的中文字体，请安装苹方、微软雅黑或思源黑体（Noto Sans CJK SC）。')


def _period(start, end):
    first, last = datetime.fromtimestamp(start), datetime.fromtimestamp(end)
    full = '%Y年%m月%d日 %H:%M'
    return first.strftime(full) + ' — ' + last.strftime(
        '%H:%M' if first.date() == last.date() else full
    )


def _width(value, font, stroke=0):
    left, _, right, _ = font.getbbox(value, stroke_width=stroke)
    return right - left


def _wrap(text, font, width, first_width=None):
    """按实际墨迹宽度断行，首行可让出行内标签的位置，长串则逐字拆开。"""
    lines = []
    for paragraph in text.splitlines():
        paragraph = ' '.join(paragraph.split())
        pos = 0
        while pos < len(paragraph):
            available = first_width if not lines and first_width is not None else width
            # 限制单次测量长度，避免对超长数字串反复测量整个余串。
            lo, hi = pos, min(len(paragraph), pos + 160)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if _width(paragraph[pos:mid], font, 1) <= available:
                    lo = mid
                else:
                    hi = mid - 1
            if lo == pos:
                raise PosterError('文字过宽，无法排版。')
            cut = lo
            if cut < len(paragraph):
                while cut > pos + 1 and (paragraph[cut] in '，。！？、：；）》】”’…,.!?;:)' or
                                         paragraph[cut - 1] in '（《【“‘('):
                    cut -= 1
                if paragraph[cut].isascii() and paragraph[cut].isalnum():
                    boundary = cut
                    while boundary > pos and paragraph[boundary - 1].isascii() and paragraph[boundary - 1].isalnum():
                        boundary -= 1
                    if boundary > pos:
                        cut = boundary
                    elif available < width and paragraph[cut].isascii() and paragraph[cut].isalnum():
                        # 英文首词放不下时，从标签下方的完整一行开始。
                        lines.append('')
                        continue
            lines.append(paragraph[pos:cut].rstrip())
            pos = cut + int(paragraph[cut:cut + 1] == ' ')
            if len(lines) > _MAX_HEIGHT // 44:
                raise PosterError('内容过长，请缩短总结后重试。')
    return lines


def _field(value, *, optional=False):
    if not isinstance(value, str) or (not optional and not value.strip()):
        raise PosterError('请检查小报中的文字内容。')
    return value.strip()


def _heading(topic):
    title = _field(topic['title']).rstrip('：:').strip()
    focus = _field(topic['focus'])
    for prefix in (title + '：', title + ':'):
        if focus.startswith(prefix):
            focus = focus[len(prefix):].strip()
            break
    if not title or not focus:
        raise PosterError('请检查小报中的文字内容。')
    conclusion = _field(topic['conclusion'], optional=True)
    conclusion = re.sub(r'^(?:结论|结果|进展)\s*[：:]\s*', '', conclusion)

    # 只合并完整的重复句，不按子串删减，保留否定、条件和问句的差异。
    def key(sentence):
        return ' '.join(sentence.split()).rstrip('。.;；！!')

    boundary = r'(?<=[。！？!?；;])'
    seen = {key(part) for part in re.split(boundary, focus)}
    seen.update(('', key(title), '无', '暂无', '无结论', '暂无结论', '无明确结论', '暂无明确结论'))
    extra = []
    for part in re.split(boundary, conclusion):
        if key(part) not in seen:
            extra.append(part.strip())
            seen.add(key(part))
    if extra:
        separator = '' if focus[-1] in '。！？!?；;，,：:.' else '；'
        focus += separator + ''.join(extra)
    return f'{title}：{focus}'


def _draw_mark(image):
    # 按品牌标的 36 × 36 坐标绘制双气泡，缩小后边缘更平滑。
    mark = Image.new('RGB', (288, 288), _PAPER)
    draw = ImageDraw.Draw(mark)
    draw.rounded_rectangle((8, 8, 216, 192), 56, fill='#a9b5ff')
    for pad, color in ((7, _PAPER), (0, _ACCENT)):
        draw.rounded_rectangle((56 - pad, 56 - pad, 280 + pad, 248 + pad), 56 + pad, fill=color)
        draw.polygon([(96 - pad, 224), (96 - pad, 280 + pad * 2), (208 + pad, 224)], fill=color)
    for y, end in ((128, 216), (176, 176)):
        draw.rounded_rectangle((110, y - 10, end + 10, y + 10), 10, fill=_PAPER)
    image.paste(mark.resize((72, 72), Image.Resampling.LANCZOS), (_LEFT, 60))


def _fit(image, width, height):
    scale = min(width / image.width, height / image.height)
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.Resampling.LANCZOS)


def _illustration_rows(items):
    if not isinstance(items, list):
        return
    width = _RIGHT - _LEFT - 2 * _INSET
    gap = 16
    photos, seen = [], set()
    for data in items:
        if not isinstance(data, bytes) or not 0 < len(data) <= _MAX_IMAGE_BYTES or data in seen:
            continue
        seen.add(data)
        try:
            with Image.open(BytesIO(data), formats=('PNG', 'JPEG')) as source:
                if source.width * source.height > _MAX_IMAGE_PIXELS:
                    continue
                photos.append(_fit(source.convert('RGBA'), width, 560))
        except (OSError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError):
            continue
        if len(photos) == 3:
            break

    if len(photos) in (1, 3):
        photo = photos.pop(0)
        yield [((_WIDTH - photo.width) // 2, photo)]
    if photos:
        cell = (width - gap) // 2
        pair = [_fit(photo, cell, 300) for photo in photos]
        yield [(_LEFT + _INSET + i * (cell + gap) + (cell - photo.width) // 2, photo)
               for i, photo in enumerate(pair)]


def _render(name, start, end, count, summary, is_group, illustrations):
    overview, topics = summary['overview'], summary['topics']
    if not isinstance(overview, list) or not 1 <= len(overview) <= 4:
        raise PosterError('整体概览应有 1 至 4 条。')
    # 轮数不设上限，由实际排版高度决定是否能生成完整长图。
    if not isinstance(topics, list) or not topics:
        raise PosterError('至少需要一轮对话。')

    base = _font()
    label = base.font_variant(size=30)
    title = base.font_variant(size=60)
    topic_font = base.font_variant(size=42)

    # 先记录实际墨迹位置，再按末行分配一张长图，不为可选内容预留空栏。
    texts, rules, bars, pictures = [], [], [], []

    def text(x, center, value, font, color=_INK, stroke=0):
        if center > _MAX_HEIGHT:
            raise PosterError('内容过长，请缩短总结后重试。')
        left, top, right, bottom = font.getbbox(value, stroke_width=stroke)
        xy = (x - left, center - (top + bottom) // 2)
        texts.append((xy, value, font, color, stroke))
        return x + right - left

    def paragraph(y, value, prefix):
        x = _LEFT + _INSET
        width = _RIGHT - x
        if prefix:
            for line in _wrap(prefix + '：', base, width):
                x = text(_LEFT + _INSET, y + 29, line, base, _ACCENT, 1) + 6
                y += 58
            if _RIGHT - x >= 2 * base.size:
                y -= 58
            else:
                x = _LEFT + _INSET
        for line in _wrap(value, base, width, _RIGHT - x):
            if line:
                text(x, y + 29, line, base)
            x = _LEFT + _INSET
            y += 58
        return y + 12

    text(_LEFT + 92, 96, '对话小报', base, _ACCENT, 1)
    kind = '群聊' if is_group else '私聊'
    badge = (_RIGHT - 132, 67, _RIGHT, 125)
    text(_RIGHT - 66 - _width(kind, label, 1) // 2, 96, kind, label, _ACCENT, 1)
    y = 158
    for line in _wrap(_field(name), title, _RIGHT - _LEFT - 2):
        text(_LEFT, y + 42, line, title, stroke=2)
        y += 84
    y += 10
    total = f'{count} 条消息'
    total_x = _RIGHT - _width(total, label, 1)
    period = _period(start, end)
    text(_LEFT, y + 22, period, label, _MUTED)
    if _LEFT + _width(period, label) + 24 > total_x:
        y += 44
    text(total_x, y + 22, total, label, _ACCENT, 1)
    y += 44

    card_top = y + 28
    y = card_top + 24
    for item in dict.fromkeys(_field(item) for item in overview):
        for line in _wrap(item, base, _RIGHT - _LEFT - 2 * _INSET):
            text(_LEFT + _INSET, y + 27, line, base, '#ffffff', 1)
            y += 54
        y += 6
    card = (_LEFT, card_top, _RIGHT, y + 18)
    y = card[3] + 36

    # 每个元素都是新一轮；同题重提或同一人追问也按输入顺序逐条排版。
    for number, topic in enumerate(topics, 1):
        if number > 1:
            rules.append(y + 22)
            y += 54
        meta = f'第 {number} 轮'
        period = _field(topic.get('time', ''), optional=True)
        if period:
            meta += ' · ' + period
        for line in _wrap(meta, label, _RIGHT - _LEFT - _INSET):
            text(_LEFT + _INSET, y + 22, line, label, _MUTED)
            y += 44
        y += 6
        bars.append((_LEFT, y + 10, _LEFT + 8, y + 54))
        heading = _heading(topic)
        width = _RIGHT - _LEFT - _INSET
        lines = _wrap(heading, topic_font, width)
        # 末行只剩几个字时，优先让完整的进展句另起一行。
        if len(lines) > 1 and len(lines[-1]) <= 4:
            previous = lines[-2]
            cut = max(previous.rfind(mark) for mark in '。！？；') + 1
            tail = previous[cut:] + lines[-1]
            if 0 < cut < len(previous) and heading.endswith(tail) and _width(tail, topic_font, 1) <= width:
                lines[-2:] = [previous[:cut], tail]
        for line in lines:
            text(_LEFT + _INSET, y + 32, line, topic_font, stroke=1)
            y += 64
        y += 12
        if illustrations:
            for row in _illustration_rows(illustrations.get(number)):
                row_height = max(photo.height for _, photo in row)
                for x, photo in row:
                    pictures.append(((x, y + (row_height - photo.height) // 2), photo))
                y += row_height + 16
        views = topic['views']
        if not isinstance(views, list):
            raise PosterError('发言应为列表。')
        for view in views:
            speaker = _field(view['name'], optional=True)
            y = paragraph(y, _field(view['text']), speaker)

    height = y + 58
    if height > _MAX_HEIGHT:
        raise PosterError('内容过长，请缩短总结后重试。')
    image = Image.new('RGB', (_WIDTH, height), _PAPER)
    draw = ImageDraw.Draw(image)
    _draw_mark(image)
    draw.rounded_rectangle(badge, 29, fill=_TINT)
    draw.rounded_rectangle(card, 32, fill=_ACCENT)
    for box in bars:
        draw.rounded_rectangle(box, 4, fill=_ACCENT)
    for y in rules:
        draw.line((_LEFT, y, _RIGHT, y), fill=_RULE, width=2)
    for xy, photo in pictures:
        image.paste(photo, xy, photo)
    for xy, value, font, color, stroke in texts:
        draw.text(xy, value, font=font, fill=color, stroke_width=stroke)
    output = BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


def render_png(chat_name: str, start: int, end: int, count: int, summary: dict, *,
               is_group: bool, illustrations: dict = None) -> bytes:
    """时间按本地时区显示。illustrations 按从 1 开始的轮次提供 PNG/JPEG 字节列表。

    每轮取前三张不重复的有效图片，单张上限 8 MiB、1200 万像素。
    """
    try:
        if not all(type(n) is int for n in (start, end, count)) or end < start or not 0 <= count < 10**12:
            raise PosterError('请检查时间范围和消息条数。')
        return _render(chat_name, start, end, count, summary, is_group, illustrations)
    except PosterError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError, RuntimeError):
        raise PosterError('无法生成对话小报，请检查总结内容、时间和系统字体。') from None
