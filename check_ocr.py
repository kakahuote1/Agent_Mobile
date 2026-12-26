"""Use local Windows OCR on synthetic text without touching a device."""

import io
import os
from pathlib import Path
from PIL import Image, ImageFont, ImageDraw
from Agent_Mobile.vision import ocr


def main():
    if os.name != "nt":
        raise SystemExit("Windows OCR probe requires Windows.")
    image = Image.new("RGB", (920, 550), "white")
    font = ImageFont.truetype(
        str(Path(os.environ["SystemRoot"]) / "Fonts/msyh.ttc"), 56
    )
    draw = ImageDraw.Draw(image)
    draw.text((120, 100), "测试笔记 2026", font=font, fill="black")
    draw.text((120, 330), "ANDROID 123", font=font, fill="black")
    buf = io.BytesIO()
    image.save(buf, "PNG")
    for lang, word in [("zh-Hans-CN", "笔记"), ("en-US", "ANDROID")]:
        result = ocr(buf.getvalue(), image.size, [70, 50, 860, 510], lang, word)
        print(lang, result)
        assert result["matched"] > 0
        x, y, r, b = result["lines"][0]["bounds"]
        assert x >= 70 and y >= 50 and x < r <= 860 and y < b <= 510
        assert (y < 250) == (lang == "zh-Hans-CN")


if __name__ == "__main__":
    main()
