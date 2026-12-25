"""对话小报的离线测试；所有示例均为虚构内容。"""

import unittest
from datetime import datetime
from io import BytesIO
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw

from wechatcli import digest_poster as poster


_START = int(datetime(2025, 12, 31, 23, 45).timestamp())
_END = int(datetime(2026, 1, 1, 0, 15).timestamp())
_TOPIC = {
    'title': '月面观测', 'focus': '哪里能看清环形山？',
    'views': [{'name': '阿榆', 'text': '东坡视野开阔。'}, {'name': '', 'text': '西坡风小。'}],
    'conclusion': '先到东坡看月亮。',
}
_SUMMARY = {'overview': ['周末一起看星星。', '器材：大家合用一架望远镜。'], 'topics': [_TOPIC]}


def _png(summary=_SUMMARY, name='月球观星社', group=True, **kwargs):
    return poster.render_png(name, _START, _END, 42, summary, is_group=group, **kwargs)


def _photo(color, size=(120, 60), fmt='PNG'):
    output = BytesIO()
    Image.new('RGB', size, color).save(output, fmt)
    return output.getvalue()


def _color_box(image, color):
    diff = ImageChops.difference(image, Image.new('RGB', image.size, color))
    return diff.convert('L').point(lambda n: 255 if n < 5 else 0).getbbox()


def _drawn(*args, **kwargs):
    # 包装而非替换 Pillow 绘制，同时保留实际输出和每段文字的墨迹范围。
    original = ImageDraw.ImageDraw.text
    with patch.object(ImageDraw.ImageDraw, 'text', autospec=True, side_effect=original) as draw:
        png = _png(*args, **kwargs)
    runs = []
    for call in draw.call_args_list:
        pen, xy, value = call.args
        style = call.kwargs
        box = pen.textbbox(xy, value, font=style['font'], stroke_width=style['stroke_width'])
        runs.append((value, box, style))
    return png, runs


def _colors(image):
    return {rgb: n for n, rgb in image.getcolors(4096)}


class PosterTests(unittest.TestCase):
    def test_illustration_layouts(self):
        photos = [_photo('red'), _photo('lime', fmt='JPEG'), _photo('blue')]
        summary = dict(_SUMMARY, topics=[_TOPIC, _TOPIC])
        for count in (1, 2, 3):
            with self.subTest(count=count):
                png, runs = _drawn(summary, illustrations={2: photos[:count]})
                heading = [box for value, box, _ in runs if value.startswith('月面观测')][-1]
                speaker = [box for value, box, _ in runs if value == '阿榆：'][-1]
                with Image.open(BytesIO(png)) as image:
                    boxes = [_color_box(image, color) for color in ('red', 'lime', 'blue')[:count]]
                    for left, top, right, bottom in boxes:
                        self.assertGreater(top, heading[3])
                        self.assertLess(bottom, speaker[1])
                        self.assertEqual(right - left, 2 * (bottom - top))
                    first = boxes[0]
                    if count != 2:
                        self.assertEqual(first[0] + first[2], image.width)
                    if count >= 2:
                        left, right = boxes[-2:]
                        self.assertLess(left[2], right[0])
                        self.assertEqual(left[1::2], right[1::2])
                    if count == 3:
                        self.assertLess(first[3], left[1])
                        self.assertGreater(first[2] - first[0], left[2] - left[0])

    def test_illustration_filtering(self):
        red = _photo('red', (30, 90))
        plain = _png()
        summary = dict(_SUMMARY, illustrations={1: [red]}, topics=[dict(_TOPIC, images=[red])])
        self.assertEqual(_png(summary), plain)
        bad = [None, b'bad', red[:50], _photo('blue', fmt='GIF')]
        self.assertEqual(_png(illustrations={0: [red], 1: bad}), plain)
        with patch.object(poster, '_MAX_IMAGE_BYTES', len(red) - 1):
            self.assertEqual(_png(illustrations={1: [red]}), plain)
        with patch.object(poster, '_MAX_IMAGE_PIXELS', 2699):
            self.assertEqual(_png(illustrations={1: [red]}), plain)
        photos = [red, _photo('lime'), _photo('blue')]
        png = _png(illustrations={1: bad + [red] + photos + [_photo('yellow')]})
        self.assertEqual(png, _png(illustrations={1: photos}))
        with Image.open(BytesIO(png)) as image:
            x, y, right, bottom = _color_box(image, 'red')
            self.assertAlmostEqual((right - x) / (bottom - y), 1 / 3, places=2)

    def test_local_period(self):
        self.assertEqual(poster._period(_START, _END), '2025年12月31日 23:45 — 2026年01月01日 00:15')
        self.assertEqual(poster._period(_START, _START + 60), '2025年12月31日 23:45 — 23:46')

    def test_missing_font(self):
        with patch.object(poster, '_FONTS', ()):
            with self.assertRaisesRegex(poster.PosterError, '中文字体'):
                _png()

    def test_safe_error(self):
        with self.assertRaises(poster.PosterError) as error:
            poster.render_png('虚构社团', _END, _START, 1, _SUMMARY, is_group=False)
        self.assertNotIn('虚构社团', str(error.exception))

    def test_invalid_summary(self):
        for summary in ({'headline': '旧摘要'}, dict(_SUMMARY, overview=[]),
                        dict(_SUMMARY, overview=['星空'] * 5), dict(_SUMMARY, topics=[]),
                        dict(_SUMMARY, topics=[dict(_TOPIC, time=42)]), dict(_SUMMARY, overview=[' ']),
                        dict(_SUMMARY, topics=[dict(_TOPIC, views='发言')]),
                        dict(_SUMMARY, topics=[dict(_TOPIC, focus='')]),
                        dict(_SUMMARY, topics=[dict(_TOPIC, views=[{'name': '', 'text': 42}])])):
            with self.subTest(summary=summary), self.assertRaises(poster.PosterError):
                _png(summary)

    def test_png_and_brand_colors(self):
        png, runs = _drawn()
        with Image.open(BytesIO(png)) as image:
            self.assertEqual(image.format, 'PNG')
            self.assertEqual(image.width, 1080)
            image.verify()
        with Image.open(BytesIO(png)) as image:
            paper, blue = (255, 254, 250), (69, 86, 219)
            self.assertEqual(image.getpixel((0, 0)), paper)
            # 双气泡的后层、前层和两条白色横线。
            self.assertEqual(image.getpixel((52, 84)), (169, 181, 255))
            self.assertEqual(image.getpixel((74, 98)), blue)
            for y in (92, 104):
                self.assertGreater(min(image.getpixel((80, y))), 245)  # 缩放后的白色笔画
            colors = _colors(image)
            self.assertGreater(colors[blue], 100000)
            for rgb in ((20, 33, 61), (83, 97, 122), (233, 237, 255)):
                self.assertIn(rgb, colors)
            for orange in ((173, 73, 40), (208, 96, 53), (250, 233, 223)):
                self.assertNotIn(orange, colors)
            for value, box, _ in runs:
                if value in _SUMMARY['overview']:
                    self.assertEqual(image.getpixel((900, box[1])), blue)
                    foreground = (255, 255, 255)
                    self.assertGreater(_colors(image.crop(box)).get(foreground, 0), 100)
                if value == '阿榆：':
                    self.assertIn(blue, _colors(image.crop(box)))

    def test_visible_fields(self):
        summary = dict(_SUMMARY, account='虚构账号', other='别的聊天室', headline='旧头条',
                       points=['旧要点'], todo='收好星图', todos=['准备望远镜'], risks=['旧提示'])
        png, runs = _drawn(summary)
        self.assertEqual(png, _png())
        fields = [value for value, _, _ in runs]
        for value in ('对话小报', '群聊', '月球观星社', '42 条消息',
                      poster._period(_START, _END), *_SUMMARY['overview'],
                      '第 1 轮', '月面观测：哪里能看清环形山？先到东坡看月亮。',
                      '阿榆：', '东坡视野开阔。', '西坡风小。'):
            self.assertIn(value, fields)
        for value in ('待办', '虚构账号', '别的聊天室', '私聊', '一句话结论', '话题要点', '重点发言',
                      '焦点：', '讨论焦点', '结果：',
                      '收好星图', '准备望远镜', '风险', '旧提示', '语录', '数据', '匿名', '某人'):
            self.assertNotIn(value, ''.join(fields))
        _, speaker, emphasis = runs[fields.index('阿榆：')]
        _, body, normal = runs[fields.index('东坡视野开阔。')]
        self.assertEqual(emphasis['fill'], '#4556db')
        self.assertEqual(normal['fill'], '#14213d')
        self.assertGreater(emphasis['stroke_width'], normal['stroke_width'])
        self.assertGreaterEqual(normal['font'].size, 36)
        self.assertLess(speaker[2], body[0])
        self.assertLess(abs((speaker[1] + speaker[3]) - (body[1] + body[3])), 3)
        self.assertEqual(fields[fields.index('西坡风小。') - 1], '东坡视野开阔。')

    def test_rounds_and_replies_in_reading_order(self):
        topics = [
            dict(_TOPIC, conclusion='', views=[
                {'name': '阿榆', 'text': '东坡视野开阔。'},
                {'name': '小满', 'text': '那边风大吗？'},
                {'name': '阿榆', 'text': '山顶风大。'},
                {'name': '阿榆', 'text': '半山有挡风墙。'},
            ]),
            dict(_TOPIC, title='器材', time='23:53–23:59', focus='谁带脚架？', conclusion='小满带脚架。',
                 views=[{'name': '小满', 'text': '我有折叠脚架。'}]),
            dict(_TOPIC, focus='半山能看到月亮吗？', conclusion='', views=[
                {'name': '小满', 'text': '树会挡住视线吗？'},
                {'name': '阿榆', 'text': '还没去过，不确定。'},
            ]),
        ]
        _, runs = _drawn(dict(_SUMMARY, topics=topics))
        fields = [value for value, _, _ in runs]
        body = runs[fields.index('第 1 轮'):]
        self.assertEqual([value for value, _, _ in body], [
            '第 1 轮', '月面观测：哪里能看清环形山？',
            '阿榆：', '东坡视野开阔。', '小满：', '那边风大吗？',
            '阿榆：', '山顶风大。', '阿榆：', '半山有挡风墙。',
            '第 2 轮 · 23:53–23:59', '器材：谁带脚架？小满带脚架。', '小满：', '我有折叠脚架。',
            '第 3 轮', '月面观测：半山能看到月亮吗？',
            '小满：', '树会挡住视线吗？', '阿榆：', '还没去过，不确定。',
        ])
        for (value, box, style), (_, following, _) in zip(body, body[1:]):
            if value.endswith('：'):
                self.assertLess(box[2], following[0])
                self.assertLess(abs(sum(box[1::2]) - sum(following[1::2])), 3)
                if value in ('小满：', '阿榆：'):
                    self.assertEqual(style['fill'], '#4556db')
            else:
                self.assertLess(box[3], following[1])

    def test_no_empty_sections_or_invented_attribution(self):
        topic = dict(_TOPIC, views=[], conclusion='  ')
        png, runs = _drawn({'overview': ['讨论观测地点。'], 'topics': [topic]}, group=False)
        fields = [value for value, _, _ in runs]
        self.assertIn('私聊', fields)
        self.assertNotIn('群聊', fields)
        self.assertNotIn('重点发言', ''.join(fields))
        self.assertNotIn('结果', ''.join(fields))
        self.assertEqual(fields[-1], '月面观测：' + topic['focus'])
        with Image.open(BytesIO(png)) as image:
            self.assertLess(image.height - runs[-1][1][3], 120)

    def test_progress_and_compact_overview(self):
        topic = dict(_TOPIC, focus='月面观测：比较了两处坡地',
                     conclusion='结论：比较了两处坡地。先去东坡。')
        summary = dict(overview=['周末观星。'] * 3, topics=[topic])
        png, runs = _drawn(summary)
        fields = [value for value, _, _ in runs]
        self.assertEqual(fields.count('周末观星。'), 1)
        self.assertNotIn('整体概览', fields)
        i = fields.index('月面观测：比较了两处坡地；先去东坡。')
        self.assertEqual(fields[i + 1], '阿榆：')
        self.assertGreater(runs[i][2]['font'].size, runs[i + 1][2]['font'].size)
        self.assertEqual(png, _png(dict(overview=['周末观星。'], topics=[
            dict(topic, focus='比较了两处坡地；先去东坡。', conclusion='暂无明确结论。')
        ])))

    def test_wrapping(self):
        font = poster._font()
        for value in ('观星社' * 60, '1234567890' * 35, 'Moonlight' * 50):
            lines = poster._wrap(value, font, 848)
            self.assertEqual(''.join(lines), value)
            for line in lines:
                left, _, right, _ = font.getbbox(line, stroke_width=1)
                self.assertLessEqual(right - left, 848)
        self.assertEqual(poster._wrap('星夜\n月光', font, 848), ['星夜', '月光'])
        self.assertEqual(poster._wrap('Moonlight 星图', font, 848, 76), ['', 'Moonlight 星图'])

    def test_more_than_sixty_rounds_keep_last_reply(self):
        last = dict(_TOPIC, views=[{'name': '阿榆', 'text': '月亮刚刚升起。'}], conclusion='')
        png, runs = _drawn(dict(_SUMMARY, topics=[_TOPIC] * 64 + [last]))
        self.assertEqual([value for value, _, _ in runs if value.startswith('第 ')],
                         [f'第 {i} 轮' for i in range(1, 66)])
        self.assertEqual([value for value, _, _ in runs[-2:]], ['阿榆：', '月亮刚刚升起。'])
        with Image.open(BytesIO(png)) as image:
            self.assertLessEqual(image.height, 64000)
            self.assertLess(runs[-1][1][3], image.height)
            self.assertIn((20, 33, 61), _colors(image.crop(runs[-1][1])))

    def test_too_tall_raises_instead_of_truncating(self):
        # 每轮单独都可排版，合计仅发言就超过 64000 像素。
        topic = dict(_TOPIC, views=[{'name': '阿榆', 'text': '风停了。'}] * 20)
        with self.assertRaisesRegex(poster.PosterError, '内容过长'):
            _png(dict(_SUMMARY, topics=[topic] * 60))

    def test_long_content(self):
        speaker = '星图编辑部' * 8
        body = 'Moonlight' * 12 + '望远镜 2026 Edition\n' + '1234567890' * 8
        topic = dict(_TOPIC, title='星空观测与器材' * 4, views=[{'name': speaker, 'text': body}])
        summary = {'overview': ['星图说明：今晚观察月面。' * 4] * 4, 'topics': [topic] * 15}
        png, runs = _drawn(summary, '星空研究会' * 8)
        text = ''.join(value for value, _, _ in runs).replace(' ', '')
        for i in range(1, 16):
            self.assertIn(f'第{i}轮' + topic['title'] + '：' + topic['focus'], text)
        self.assertEqual(text.count(speaker + '：' + ''.join(body.split())), 15)
        with Image.open(BytesIO(png)) as image:
            self.assertGreater(image.height, 10000)
            paper = Image.new('RGB', image.size, image.getpixel((0, 0)))
            left, _, right, bottom = ImageChops.difference(image, paper).getbbox()
            self.assertEqual((left, right), (44, 1037))
            self.assertTrue(60 < image.height - bottom < 120)
            previous = None
            for value, box, _ in runs:
                x, top, right, bottom = box
                self.assertTrue(44 <= x < right <= 1036, value)
                self.assertTrue(0 <= top < bottom < image.height, value)
                if previous:
                    self.assertTrue(top >= previous[3] or x > previous[2], value)
                    self.assertLess(top - previous[3], 200, value)
                previous = box
