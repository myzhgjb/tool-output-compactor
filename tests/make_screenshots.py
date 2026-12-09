"""生成真实运行截图：微软雅黑渲染中文，subprocess stderr=STDOUT 捕获测试输出。

必须用带 PIL 的专用解释器运行：
  C:/Users/mayuzhou/.workbuddy/binaries/python/envs/default/Scripts/python.exe tests/make_screenshots.py
"""
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
SHOT = ROOT / "screenshots"
SHOT.mkdir(exist_ok=True)
FONT_PATH = "C:/Windows/Fonts/msyh.ttc"
PY = sys.executable

W, H = 1080, 1400
BG = (18, 20, 28)
FG = (230, 235, 245)
GREEN = (110, 231, 183)
BLUE = (118, 180, 255)
GREY = (150, 160, 178)


def font(size):
    return ImageFont.truetype(FONT_PATH, size)


def wrap(draw, text, fnt, maxw):
    lines = []
    for raw in str(text).splitlines():
        cur = ""
        for ch in raw:
            if draw.textlength(cur + ch, font=fnt) > maxw:
                lines.append(cur)
                cur = ch
            else:
                cur += ch
        lines.append(cur)
    return lines


def render(title, body, out, tag):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 64], fill=(30, 34, 48))
    d.text((28, 16), title, font=font(28), fill=FG)
    d.text((W - 250, 24), tag, font=font(18), fill=BLUE)
    y = 84
    f = font(16)
    for line in wrap(d, body, f, W - 56):
        if y > H - 40:
            break
        color = GREEN if ("OK" in line or "Ran " in line) else FG
        d.text((28, y), line, font=f, fill=color)
        y += 22
    img.save(out)
    print(f"saved {out}")


def main():
    # 1) unittest 真实输出
    proc = subprocess.run(
        [PY, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    render("tool-output-compactor · 单元测试", proc.stdout,
           SHOT / "01-tests.png", "unittest")

    # 2) demo 真实输出
    proc = subprocess.run(
        [PY, "src/tool_output_compactor.py", "--demo"],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    )
    render("tool-output-compactor · 运行演示", proc.stdout,
           SHOT / "02-demo.png", "demo")


if __name__ == "__main__":
    main()
