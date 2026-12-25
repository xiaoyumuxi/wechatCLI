"""对调用方明确提供的截图做本地文字识别；结果仅作图片上下文，不代表发送者发言。"""

from io import BytesIO
import subprocess

from PIL import Image, ImageOps


def screenshot_text(data: bytes) -> str:
    """本机需安装 Tesseract 中英文语言包；无结果或不可用时返回空串。"""
    if not isinstance(data, bytes) or not 0 < len(data) <= 12 * 1024 * 1024:
        return ''
    try:
        with Image.open(BytesIO(data), formats=('JPEG', 'PNG')) as im:
            if im.width * im.height > 16000000 or im.is_animated:
                return ''
            im.thumbnail((2000, 2400))
            image = ImageOps.exif_transpose(im).convert('RGBA')
            page = Image.new('RGB', image.size, 'white')
            page.paste(image, mask=image.getchannel('A'))
            buf = BytesIO()
            page.save(buf, 'PNG')
        result = subprocess.run(
            ['tesseract', 'stdin', 'stdout', '-l', 'chi_sim+eng', '--psm', '6'],
            input=buf.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=12,
        )
        return result.stdout.decode('utf-8', errors='replace').strip()[:2000]
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, subprocess.SubprocessError):
        return ''
