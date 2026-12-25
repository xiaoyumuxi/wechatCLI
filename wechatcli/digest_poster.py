"""单会话对话小报：只使用调用方给出的内容和系统字体，在内存中排版。"""

import glob
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont


class PosterError(Exception):
    """可直接展示给用户的海报生成错误。"""


# 「素笺·墨韵」统一色板（与桌面端 desktop/theme.ts 同源）
_PAPER = '#FCFBF8'
_INK = '#181B22'
_BODY = '#363B47'
_MUTED = '#5E6575'
_ACCENT = '#284B7A'
_TINT = '#EBF1F8'
_ACCENT_BORDER = '#C6D6E8'
_SPEAKER_DOT = '#9BB2CF'
_WARM = '#C47B50'
_WARM_TEXT = '#9A502C'
_WARM_SOFT = '#F7EFE9'
_RULE = '#E3DFD7'
_SUBTLE = '#F4F1EB'
_CARD_META = '#E4ECF6'
_WHITE = '#FFFFFF'

_WIDTH = 1080
_LEFT, _RIGHT = 56, _WIDTH - 56
_INSET = 24
_MAX_HEIGHT = 64000
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_MAX_IMAGE_PIXELS = 12_000_000

# 每项为 (路径或通配符, 默认索引, 优先匹配族名, 可选独立粗体路径)。
# 优先加载真实 Regular / Medium / Semibold 字重，彻底避免粗暴描边伪加粗。
_FONTS = (
    ('/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc', 3, 'PingFang SC', None),
    ('/System/Library/Fonts/PingFang.ttc', 0, 'PingFang SC', None),
    ('/System/Library/Fonts/Supplemental/PingFang.ttc', 0, 'PingFang SC', None),
    ('/System/Library/Fonts/Hiragino Sans GB.ttc', 0, 'Hiragino Sans GB', None),
    ('/System/Library/Fonts/STHeiti Light.ttc', 1, 'Heiti SC', '/System/Library/Fonts/STHeiti Medium.ttc'),
    ('/System/Library/Fonts/Supplemental/Songti.ttc', 6, 'Songti SC', None),
    ('C:/Windows/Fonts/msyh.ttc', 0, None, 'C:/Windows/Fonts/msyhbd.ttc'),
    ('C:/Windows/Fonts/msyh.ttf', 0, None, 'C:/Windows/Fonts/msyhbd.ttf'),
    ('C:/Windows/Fonts/simhei.ttf', 0, None, None),
    ('C:/Windows/Fonts/simsun.ttc', 0, None, None),
    ('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', 2, None,
     '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc'),
    ('/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc', 2, None,
     '/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Bold.ttc'),
    ('/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc', 2, None,
     '/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc'),
    ('/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf', 0, None,
     '/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf'),
    ('/usr/share/fonts/truetype/wqy/wqy-microhei.ttc', 0, None, None),
    ('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc', 0, None, None),
)

_FONT_CACHE = {}


def _cjk_ok(font):
    # 同一个缺字符号会产生相同的位图，不能只检查字宽。
    masks = {bytes(font.getmask(c)) for c in '对话小报\uffff'}
    return len(masks) == 5


def _expand_font_paths(pattern):
    if any(ch in pattern for ch in '*?['):
        return sorted(glob.glob(pattern), reverse=True)
    return [pattern] if Path(pattern).is_file() else []


def _scan_ttc_faces(path, family_hint):
    """扫描字体集合中的 Regular / Medium / Semibold 字重索引。"""
    faces = {}
    for idx in range(20):
        try:
            font = ImageFont.truetype(path, 36, index=idx)
            family, style = font.getname()
        except (OSError, ValueError):
            break
        if family_hint and family != family_hint:
            continue
        low = style.lower()
        if any(k in low for k in ('regular', 'w3', 'light')) and 'regular' not in faces:
            faces['regular'] = idx
        if any(k in low for k in ('medium', 'w5')) and 'medium' not in faces:
            faces['medium'] = idx
        if any(k in low for k in ('semibold', 'demibold', 'bold', 'w6', 'heavy')) and 'semibold' not in faces:
            faces['semibold'] = idx
    return faces


def _resolve_font_specs():
    """解析系统可用中文字体族的 (path, index) 规格，按 _FONTS 内容缓存。"""
    cache_key = tuple(_FONTS)
    if cache_key in _FONT_CACHE:
        return _FONT_CACHE[cache_key]

    for entry in _FONTS:
        if len(entry) == 2:
            pattern, default_idx = entry
            family_hint, bold_path = None, None
        else:
            pattern, default_idx, family_hint, bold_path = entry

        for path in _expand_font_paths(pattern):
            try:
                faces = _scan_ttc_faces(path, family_hint)
                reg_idx = faces.get('regular', default_idx)
                reg_font = ImageFont.truetype(path, 36, index=reg_idx)
                if not _cjk_ok(reg_font):
                    continue

                med_spec = (path, faces['medium']) if 'medium' in faces else None
                semi_spec = (path, faces['semibold']) if 'semibold' in faces else None

                if bold_path and Path(bold_path).is_file():
                    b_faces = _scan_ttc_faces(bold_path, family_hint)
                    b_idx = (b_faces.get('semibold') or b_faces.get('medium')
                             or b_faces.get('regular') or default_idx)
                    try:
                        if _cjk_ok(ImageFont.truetype(bold_path, 36, index=b_idx)):
                            if med_spec is None:
                                med_spec = (bold_path, b_idx)
                            if semi_spec is None:
                                semi_spec = (bold_path, b_idx)
                    except (OSError, ValueError):
                        pass

                reg_spec = (path, reg_idx)
                if med_spec is None:
                    med_spec = semi_spec or reg_spec
                if semi_spec is None:
                    semi_spec = med_spec or reg_spec

                specs = {
                    'regular': reg_spec,
                    'medium': med_spec,
                    'semibold': semi_spec,
                    'has_medium': med_spec != reg_spec,
                    'has_bold': semi_spec != reg_spec,
                }
                _FONT_CACHE[cache_key] = specs
                return specs
            except (OSError, ValueError):
                continue

    raise PosterError('未找到可用的中文字体，请安装苹方、微软雅黑或思源黑体（Noto Sans CJK SC）。')


def _font():
    specs = _resolve_font_specs()
    path, index = specs['regular']
    return ImageFont.truetype(path, 36, index=index)


def _load_font(spec, size):
    path, index = spec
    return ImageFont.truetype(path, size, index=index)


def _period(start, end):
    first, last = datetime.fromtimestamp(start), datetime.fromtimestamp(end)
    full = '%Y年%m月%d日 %H:%M'
    return first.strftime(full) + ' — ' + last.strftime(
        '%H:%M' if first.date() == last.date() else full
    )


def _width(value, font, stroke=0):
    if not value:
        return 0
    left, _, right, _ = font.getbbox(value, stroke_width=stroke)
    return right - left


_FORBIDDEN_START = '，。！？、：；）》】”’…,.!?;:)'
_FORBIDDEN_END = '（《【“‘('


def _is_token_char(text, index):
    """判断字符是否属于不应从中间断开的 ASCII 词元（含小数点、冒号、连字符）。"""
    ch = text[index]
    if not ch.isascii():
        return False
    if ch.isalnum():
        return True
    if ch in '._-:' and 0 < index < len(text) - 1:
        return (text[index - 1].isascii() and text[index - 1].isalnum()
                and text[index + 1].isascii() and text[index + 1].isalnum())
    return False


def _wrap(text, font, width, first_width=None, stroke=0):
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
                if _width(paragraph[pos:mid], font, stroke) <= available:
                    lo = mid
                else:
                    hi = mid - 1
            if lo == pos:
                raise PosterError('文字过宽，无法排版。')
            cut = lo
            if cut < len(paragraph):
                while cut > pos + 1 and (paragraph[cut] in _FORBIDDEN_START or
                                         paragraph[cut - 1] in _FORBIDDEN_END):
                    cut -= 1
                if _is_token_char(paragraph, cut):
                    boundary = cut
                    while boundary > pos and _is_token_char(paragraph, boundary - 1):
                        boundary -= 1
                    if boundary > pos:
                        cut = boundary
                    elif available < width and _is_token_char(paragraph, cut):
                        # 英文或数字首词放不下时，从标签下方的完整一行开始。
                        lines.append('')
                        continue
            lines.append(paragraph[pos:cut].rstrip())
            pos = cut + int(paragraph[cut:cut + 1] == ' ')
            if len(lines) > _MAX_HEIGHT // 44:
                raise PosterError('内容过长，请缩短总结后重试。')
    return lines


def _balance_widow(lines, font, width, stroke=0, *, is_heading=False, min_prev=8):
    """避免末行孤字（如单字加句号），在不增删字符的前提下微调倒数第二行断点。"""
    if len(lines) < 2 or not lines[-2] or not lines[-1]:
        return lines
    prev, last = lines[-2], lines[-1]
    core_last = last.rstrip('。！？!?；;，,.”’）》】')
    if len(core_last) > 2:
        return lines
    # 英文/数字连续串不做拆词调整
    if prev[-1].isascii() and prev[-1].isalnum() and last[0].isascii() and last[0].isalnum():
        return lines

    # 标题优先把末段短从句整体挪到下一行，让语意更自然。
    if is_heading:
        for marks in ('。！？；', '，：'):
            cut = max(prev.rfind(m) for m in marks) + 1
            if 6 <= cut < len(prev):
                cand_prev = prev[:cut].rstrip()
                cand_last = prev[cut:].lstrip() + last
                if (len(cand_prev) >= 6
                        and _width(cand_last, font, stroke) <= width
                        and cand_last[0] not in _FORBIDDEN_START):
                    return lines[:-2] + [cand_prev, cand_last]

    # 否则从上一行末尾平滑下移 2~3 个汉字，消除 1~2 字孤行。
    for shift in (2, 3, 1):
        cut = len(prev) - shift
        if cut < min_prev:
            continue
        if prev[cut] in _FORBIDDEN_START or prev[cut - 1] in _FORBIDDEN_END:
            continue
        if _is_token_char(prev, cut) and _is_token_char(prev, cut - 1):
            continue
        cand_prev = prev[:cut].rstrip()
        cand_last = prev[cut:].lstrip() + last
        if cand_prev and _width(cand_last, font, stroke) <= width:
            return lines[:-2] + [cand_prev, cand_last]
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
    # 标题末尾已有问号、感叹号或句号时不再硬拼冒号，避免出现“？：”撞标点。
    joiner = ' ' if title[-1] in '？?！!。.' else '：'
    return f'{title}{joiner}{focus}'


def _parse_rgb(hex_color):
    value = hex_color.lstrip('#')
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _paste_rounded_box(image, box, radius, fill, outline=None, outline_width=0, scale=2):
    """使用超采样抗锯齿绘制圆角矩形（可选描边），让卡片与胶囊边缘顺滑。"""
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    patch = Image.new('RGBA', (w * scale, h * scale), (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(patch)
    r = min(radius, w // 2, h // 2) * scale
    ow = int(round(outline_width * scale)) if outline and outline_width else 0
    pdraw.rounded_rectangle(
        (0, 0, w * scale - 1, h * scale - 1),
        radius=r,
        fill=_parse_rgb(fill) + (255,),
        outline=_parse_rgb(outline) + (255,) if ow else None,
        width=ow,
    )
    resized = patch.resize((w, h), Image.Resampling.LANCZOS)
    image.paste(resized, (x0, y0), resized)


def _make_dot_sprite(diameter, color):
    """生成超采样抗锯齿实心圆点图元。"""
    scale = 4
    s = diameter * scale
    patch = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(patch).ellipse((0, 0, s - 1, s - 1), fill=_parse_rgb(color) + (255,))
    return patch.resize((diameter, diameter), Image.Resampling.LANCZOS)


def _draw_mark(image, x=_LEFT, y=50, size=64):
    """按 36×36 坐标精确还原 desktop/icons/mark.svg 品牌印记，8× 超采样抗锯齿。"""
    canvas = 288
    s = canvas / 36.0
    mark = Image.new('RGBA', (canvas, canvas), _parse_rgb(_PAPER) + (255,))

    # 圆角底板垂直群青渐变 (#30588D → #22416A)
    top_rgb, bot_rgb = _parse_rgb('#30588D'), _parse_rgb('#22416A')
    grad = Image.new('RGBA', (canvas, canvas), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grad)
    y0_bg, y1_bg = round(2.0 * s), round(34.0 * s)
    span = max(1, y1_bg - y0_bg)
    for row in range(y0_bg, y1_bg + 1):
        t = (row - y0_bg) / span
        rgb = tuple(round(top_rgb[i] + (bot_rgb[i] - top_rgb[i]) * t) for i in range(3))
        gdraw.line((round(2.0 * s), row, round(34.0 * s), row), fill=rgb + (255,))
    bg_mask = Image.new('L', (canvas, canvas), 0)
    ImageDraw.Draw(bg_mask).rounded_rectangle(
        (round(2.0 * s), y0_bg, round(34.0 * s), y1_bg),
        radius=round(8.5 * s),
        fill=255,
    )
    mark.paste(grad, (0, 0), bg_mask)

    draw = ImageDraw.Draw(mark)
    paper_rgba = _parse_rgb(_PAPER) + (255,)
    # 纸白对话气泡主体 + 左下对话尾角
    draw.rounded_rectangle(
        (round(8.0 * s), round(8.5 * s), round(28.0 * s), round(24.0 * s)),
        radius=round(3.5 * s),
        fill=paper_rgba,
    )
    draw.polygon(
        [
            (round(10.85 * s), round(22.8 * s)),
            (round(16.7 * s), round(23.8 * s)),
            (round(11.6 * s), round(28.1 * s)),
            (round(10.85 * s), round(27.5 * s)),
        ],
        fill=paper_rgba,
    )

    # 气泡内三条编辑栏线：暖赭眉标 + 群青主线 + 浅蓝灰副线
    draw.rounded_rectangle(
        (round(12.0 * s), round(11.6 * s), round(18.5 * s), round(14.0 * s)),
        radius=round(1.2 * s),
        fill=_parse_rgb(_WARM) + (255,),
    )
    draw.rounded_rectangle(
        (round(12.0 * s), round(15.8 * s), round(24.0 * s), round(17.8 * s)),
        radius=round(1.0 * s),
        fill=_parse_rgb(_ACCENT) + (255,),
    )
    draw.rounded_rectangle(
        (round(12.0 * s), round(19.4 * s), round(20.2 * s), round(21.2 * s)),
        radius=round(0.9 * s),
        fill=_parse_rgb('#8FA4BF') + (255,),
    )

    icon = mark.convert('RGB').resize((size, size), Image.Resampling.LANCZOS)
    image.paste(icon, (x, y))


def _fit(image, width, height):
    scale = min(width / image.width, height / image.height)
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.Resampling.LANCZOS)


def _frame_photo(photo):
    """为配图加抗锯齿圆角、精致外描边与柔和纸面阴影，不裁切不缩放原图内容区。"""
    w, h = photo.size
    radius = min(16, max(4, w // 6), max(4, h // 6))
    border = 2
    pad = 12

    # 透明底 PNG 先铺在纯白纸面，避免露出深色噪边
    if photo.mode == 'RGBA':
        base = Image.new('RGB', (w, h), _WHITE)
        base.paste(photo, (0, 0), photo)
    else:
        base = photo.convert('RGB')

    # 4× 超采样抗锯齿圆角蒙版
    scale = 4
    mask_hi = Image.new('L', (w * scale, h * scale), 0)
    ImageDraw.Draw(mask_hi).rounded_rectangle(
        (0, 0, w * scale - 1, h * scale - 1),
        radius=radius * scale,
        fill=255,
    )
    mask = mask_hi.resize((w, h), Image.Resampling.LANCZOS)

    # 柔和纸面投影 + 外围 2px _RULE 细画框
    canvas = Image.new('RGBA', (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    shadow = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (pad - border, pad - border + 3, pad + w + border - 1, pad + h + border + 2),
        radius=radius + border,
        fill=(24, 27, 34, 20),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=5))
    canvas.alpha_composite(shadow)

    fw, fh = w + 2 * border, h + 2 * border
    frame_hi = Image.new('RGBA', (fw * 2, fh * 2), (0, 0, 0, 0))
    ImageDraw.Draw(frame_hi).rounded_rectangle(
        (0, 0, fw * 2 - 1, fh * 2 - 1),
        radius=(radius + border) * 2,
        fill=_parse_rgb(_RULE) + (255,),
    )
    frame = frame_hi.resize((fw, fh), Image.Resampling.LANCZOS)
    canvas.alpha_composite(frame, (pad - border, pad - border))
    canvas.paste(base.convert('RGBA'), (pad, pad), mask)
    return canvas, pad


def _illustration_rows(items):
    if not isinstance(items, list):
        return
    width = _RIGHT - _LEFT - 2 * _INSET
    gap = 20
    photos, seen = [], set()
    for data in items:
        if not isinstance(data, bytes) or not 0 < len(data) <= _MAX_IMAGE_BYTES or data in seen:
            continue
        seen.add(data)
        try:
            with Image.open(BytesIO(data), formats=('PNG', 'JPEG')) as source:
                if source.width * source.height > _MAX_IMAGE_PIXELS:
                    continue
                photos.append(_fit(source.convert('RGBA'), width, 540))
        except (OSError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError):
            continue
        if len(photos) == 3:
            break

    if len(photos) in (1, 3):
        photo = photos.pop(0)
        yield [((_WIDTH - photo.width) // 2, photo)]
    if photos:
        cell = (width - gap) // 2
        pair = [_fit(photo, cell, 310) for photo in photos]
        yield [(_LEFT + _INSET + i * (cell + gap) + (cell - photo.width) // 2, photo)
               for i, photo in enumerate(pair)]


def _render(name, start, end, count, summary, is_group, illustrations, *, watermark=True):
    overview, topics = summary['overview'], summary['topics']
    if not isinstance(overview, list) or not 1 <= len(overview) <= 4:
        raise PosterError('整体概览应有 1 至 4 条。')
    # 轮数不设上限，由实际排版高度决定是否能生成完整长图。
    if not isinstance(topics, list) or not topics:
        raise PosterError('至少需要一轮对话。')

    specs = _resolve_font_specs()
    # 真实多字重存在时取消描边伪加粗，仅单字重字体做克制兜底。
    stroke_med = 0 if specs['has_medium'] else 1
    stroke_bold = 0 if specs['has_bold'] else 1
    stroke_title = 0 if specs['has_bold'] else 2

    base = _load_font(specs['regular'], 36)
    base_med = _load_font(specs['medium'], 36)
    base_bold = _load_font(specs['semibold'], 36)
    brand_font = _load_font(specs['semibold'], 34)
    label_reg = _load_font(specs['regular'], 28)
    label_med = _load_font(specs['medium'], 26)
    pill_font = _load_font(specs['semibold'], 24)
    kicker_font = _load_font(specs['medium'], 24)
    footer_med = _load_font(specs['medium'], 24)
    footer_reg = _load_font(specs['regular'], 24)
    title_font = _load_font(specs['semibold'], 58)
    topic_font = _load_font(specs['semibold'], 42)

    # 先记录所有排版图元与墨迹位置，再按实际末行分配整张长图。
    texts = []
    rules = []
    bars = []
    pills = []
    dots = []
    pictures = []
    card_decor = []

    def text(x, center, value, font, color=_BODY, stroke=0):
        if center > _MAX_HEIGHT:
            raise PosterError('内容过长，请缩短总结后重试。')
        left, top, right, bottom = font.getbbox(value, stroke_width=stroke)
        xy = (x - left, center - (top + bottom) // 2)
        texts.append((xy, value, font, color, stroke))
        return x + right - left

    def paragraph(y, value, prefix):
        dot_x = _LEFT + 10
        text_x = _LEFT + 30
        width = _RIGHT - text_x
        dot_color = _SPEAKER_DOT if prefix else _RULE
        dots.append((dot_x, y + 29, 8, dot_color))

        x = text_x
        if prefix:
            for line in _wrap(prefix + '：', base_bold, width, stroke=stroke_bold):
                x = text(text_x, y + 29, line, base_bold, _ACCENT, stroke_bold) + 6
                y += 58
            if _RIGHT - x >= 2 * base.size:
                y -= 58
            else:
                x = text_x
        body_lines = _wrap(value, base, width, _RIGHT - x, stroke=0)
        if x == text_x:
            body_lines = _balance_widow(body_lines, base, width, stroke=0)
        elif len(body_lines) == 2 and body_lines[0]:
            body_lines = _balance_widow(body_lines, base, width, stroke=0, min_prev=6)
        elif len(body_lines) >= 3:
            body_lines = body_lines[:1] + _balance_widow(body_lines[1:], base, width, stroke=0)
        for line in body_lines:
            if line:
                text(x, y + 29, line, base, _BODY, 0)
            x = text_x
            y += 58
        return y + 18

    # === 一、刊头（Masthead） ===
    mark_size = 64
    mark_y = 48
    mark_center = mark_y + mark_size // 2
    text(_LEFT + mark_size + 18, mark_center, '对话小报', brand_font, _ACCENT, stroke_bold)

    kind = '群聊' if is_group else '私聊'
    kind_w = _width(kind, label_med, stroke_med)
    badge_w = kind_w + 44
    badge_h = 46
    badge_top = mark_center - badge_h // 2
    badge_box = (_RIGHT - badge_w, badge_top, _RIGHT, badge_top + badge_h)
    pills.append((badge_box, 12, _TINT, _ACCENT_BORDER, 2))
    text(_RIGHT - badge_w + (badge_w - kind_w) // 2, mark_center, kind, label_med, _ACCENT, stroke_med)

    y = mark_y + mark_size + 32
    for line in _wrap(_field(name), title_font, _RIGHT - _LEFT - 2, stroke=stroke_title):
        text(_LEFT, y + 36, line, title_font, _INK, stroke_title)
        y += 74

    y += 14
    total = f'{count} 条消息'
    total_w = _width(total, label_med, stroke_med)
    total_pill_w = total_w + 34
    total_pill_h = 42
    total_pill_x = _RIGHT - total_pill_w
    period = _period(start, end)
    period_w = _width(period, label_reg)

    meta_center = y + total_pill_h // 2
    text(_LEFT, meta_center, period, label_reg, _MUTED, 0)
    if _LEFT + period_w + 24 > total_pill_x:
        y += total_pill_h + 10
        meta_center = y + total_pill_h // 2
    total_box = (total_pill_x, meta_center - total_pill_h // 2, _RIGHT, meta_center + total_pill_h // 2)
    pills.append((total_box, 10, _SUBTLE, _RULE, 1.5))
    text(total_pill_x + (total_pill_w - total_w) // 2, meta_center, total, label_med, _ACCENT, stroke_med)
    y = total_box[3] + 28

    # === 二、核心导读卡（沉稳群青墨蓝 + 暖赭微标） ===
    card_top = y
    card_pad_x = 36
    y = card_top + 28
    # 顶部暖赭短色条 + 「核心导读」眉标
    kicker_y = y + 14
    card_decor.append((_LEFT + card_pad_x, kicker_y - 2, _LEFT + card_pad_x + 26, kicker_y + 3))
    text(_LEFT + card_pad_x + 38, kicker_y, '核心导读', kicker_font, _CARD_META, stroke_med)
    y += 46

    unique_overview = list(dict.fromkeys(_field(item) for item in overview))
    multi_overview = len(unique_overview) > 1
    ov_text_x = _LEFT + card_pad_x + (22 if multi_overview else 0)
    ov_width = _RIGHT - card_pad_x - ov_text_x
    for idx, item in enumerate(unique_overview):
        if multi_overview:
            dots.append((_LEFT + card_pad_x + 5, y + 29, 8, _WARM))
        ov_lines = _balance_widow(_wrap(item, base_med, ov_width, stroke=stroke_med), base_med, ov_width, stroke=stroke_med)
        for line in ov_lines:
            text(ov_text_x, y + 29, line, base_med, _WHITE, stroke_med)
            y += 58
        if idx + 1 < len(unique_overview):
            y += 12
    card_box = (_LEFT, card_top, _RIGHT, y + 18)
    y = card_box[3] + 40

    # === 三、对话轮次正文（严格按轮次时间顺序） ===
    for number, topic in enumerate(topics, 1):
        if number > 1:
            rules.append(y + 18)
            y += 52

        # 轮次胶囊徽标 + 紧凑时间
        round_label = f'第 {number} 轮'
        rl_w = _width(round_label, pill_font, stroke_bold)
        rl_pill_w = rl_w + 30
        rl_pill_h = 38
        rl_center = y + rl_pill_h // 2
        pills.append(((_LEFT, y, _LEFT + rl_pill_w, y + rl_pill_h), 10, _TINT, _ACCENT_BORDER, 1.5))
        text(_LEFT + (rl_pill_w - rl_w) // 2, rl_center, round_label, pill_font, _ACCENT, stroke_bold)

        topic_time = _field(topic.get('time', ''), optional=True)
        if topic_time:
            time_x = _LEFT + rl_pill_w + 16
            dots.append((time_x + 3, rl_center, 5, _MUTED))
            time_text_x = time_x + 18
            time_avail = _RIGHT - time_text_x
            time_lines = _wrap(topic_time, label_reg, time_avail, stroke=0)
            for ti, tline in enumerate(time_lines):
                if ti == 0:
                    text(time_text_x, rl_center, tline, label_reg, _MUTED, 0)
                else:
                    y += 40
                    text(time_text_x, y + rl_pill_h // 2, tline, label_reg, _MUTED, 0)
        y += rl_pill_h + 18

        # 轮次主标题 + 通高左侧群青强调竖条
        heading = _heading(topic)
        heading_x = _LEFT + _INSET
        heading_w = _RIGHT - heading_x
        lines = _wrap(heading, topic_font, heading_w, stroke=stroke_bold)
        # 末行只剩几个字时，优先让完整的进展句另起一行。
        if len(lines) > 1 and len(lines[-1]) <= 4:
            previous = lines[-2]
            cut = max(previous.rfind(mark) for mark in '。！？；') + 1
            tail = previous[cut:] + lines[-1]
            if 0 < cut < len(previous) and heading.endswith(tail) and _width(tail, topic_font, stroke_bold) <= heading_w:
                lines[-2:] = [previous[:cut], tail]
        lines = _balance_widow(lines, topic_font, heading_w, stroke=stroke_bold, is_heading=True)

        heading_top = y
        for line in lines:
            text(heading_x, y + 31, line, topic_font, _INK, stroke_bold)
            y += 62
        bars.append((_LEFT, heading_top + 9, _LEFT + 6, y - 9))
        y += 18

        # 配图画框区
        if illustrations:
            rows = list(_illustration_rows(illustrations.get(number)))
            if rows:
                y += 4
                for row in rows:
                    row_height = max(photo.height for _, photo in row)
                    for px, photo in row:
                        pictures.append(((px, y + (row_height - photo.height) // 2), photo))
                    y += row_height + 22
                y += 6

        # 发言区
        views = topic['views']
        if not isinstance(views, list):
            raise PosterError('发言应为列表。')
        for view in views:
            speaker = _field(view['name'], optional=True)
            y = paragraph(y, _field(view['text']), speaker)

    # === 四、杂志页脚落款（可选） ===
    footer_rule_y = None
    if watermark:
        y += 22
        footer_rule_y = y
        y += 30
        foot_center = y + 14
        dots.append((_LEFT + 5, foot_center, 8, _WARM))
        text(_LEFT + 22, foot_center, '对话小报', footer_med, _MUTED, 0)
        summary_note = f'共 {len(topics)} 轮 · 整理自选定对话'
        note_w = _width(summary_note, footer_reg)
        text(_RIGHT - note_w, foot_center, summary_note, footer_reg, _MUTED, 0)
        height = foot_center + 54
    else:
        height = y + 48

    if height > _MAX_HEIGHT:
        raise PosterError('内容过长，请缩短总结后重试。')

    # === 五、合成输出 PNG ===
    image = Image.new('RGB', (_WIDTH, height), _PAPER)
    draw = ImageDraw.Draw(image)

    # 顶部杂志刊头色带：群青墨蓝主带 + 右侧暖赭点睛段
    draw.rectangle((0, 0, _WIDTH, 8), fill=_ACCENT)
    draw.rectangle((_WIDTH - 220, 0, _WIDTH, 8), fill=_WARM)

    _draw_mark(image, _LEFT, mark_y, mark_size)

    # 概览卡片与内部暖赭微标线
    _paste_rounded_box(image, card_box, 24, _ACCENT, scale=2)
    for decor in card_decor:
        draw.rounded_rectangle(decor, radius=2, fill=_WARM)

    # 所有徽标胶囊（群聊/私聊、消息数、第 N 轮）
    for box, radius, fill, outline, ow in pills:
        _paste_rounded_box(image, box, radius, fill, outline=outline, outline_width=ow, scale=2)

    # 轮次强调竖条与分割线
    for box in bars:
        _paste_rounded_box(image, box, 3, _ACCENT, scale=2)
    for ry in rules:
        draw.line((_LEFT, ry, _RIGHT, ry), fill=_RULE, width=2)
    if footer_rule_y is not None:
        draw.line((_LEFT, footer_rule_y, _RIGHT, footer_rule_y), fill=_RULE, width=2)

    # 抗锯齿圆点图元（按 (直径, 颜色) 缓存复用）
    dot_cache = {}
    for cx, cy, diam, color in dots:
        key = (diam, color)
        sprite = dot_cache.get(key)
        if sprite is None:
            sprite = _make_dot_sprite(diam, color)
            dot_cache[key] = sprite
        image.paste(sprite, (int(round(cx - diam / 2)), int(round(cy - diam / 2))), sprite)

    # 装帧配图
    for (px, py), photo in pictures:
        framed, pad = _frame_photo(photo)
        image.paste(framed, (px - pad, py - pad), framed)

    # 全部文字（确保最后绘制、零遮挡）
    for xy, value, font, color, stroke in texts:
        draw.text(xy, value, font=font, fill=color, stroke_width=stroke)

    output = BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


def render_png(chat_name: str, start: int, end: int, count: int, summary: dict, *,
               is_group: bool, illustrations: dict = None, watermark: bool = True) -> bytes:
    """时间按本地时区显示。illustrations 按从 1 开始的轮次提供 PNG/JPEG 字节列表。

    每轮取前三张不重复的有效图片，单张上限 8 MiB、1200 万像素。
    watermark 控制是否绘制底部杂志落款栏（默认开启）。
    """
    try:
        if not all(type(n) is int for n in (start, end, count)) or end < start or not 0 <= count < 10**12:
            raise PosterError('请检查时间范围和消息条数。')
        return _render(chat_name, start, end, count, summary, is_group, illustrations, watermark=watermark)
    except PosterError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError, RuntimeError):
        raise PosterError('无法生成对话小报，请检查总结内容、时间和系统字体。') from None
