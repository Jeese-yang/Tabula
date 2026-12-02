"""资源图片 → 安装包用图（图标 .ico + 向导大小图的多 DPI 版本）。

用法：
    .venv\\Scripts\\python.exe packaged\\assets\\make_assets.py
源图（packaged\\资源图片\\）：
    两张方图里"纯 T 标志"那张 → icon.ico + 向导右上角小图（按内容自动挑，见 _pick_icon_src）
    左侧竖屏大图.png  约 1:1.92 竖版 → 向导左侧大图
产物落在本目录（packaged\\assets\\），.iss 直接引用。源图换了重跑一次即可。

满幅插画那张（含 Excel 图标、大脑图标）不进安装包：缩到 55px 什么都看不清，
且 Excel 图标是微软商标。留给工作台封面用。
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "资源图片"

# ★ 两张方图里选"纯 T 标志"那张当图标源（不信文件名：实测 图标.png 存的是满幅插画、
#   右上角小图.png 才是纯标志 —— 名字和内容对调了）。判据 = 与底色不同的像素占比，标志图远小于插画。
_SQUARE_CANDIDATES = [SRC / "右上角小图.png", SRC / "图标.png"]
BIG_SRC = SRC / "左侧竖屏大图.png"


def _busy_ratio(p: Path) -> float:
    rgb = Image.open(p).convert("RGB").resize((256, 256))
    bg = Image.new("RGB", rgb.size, rgb.getpixel((2, 2)))
    diff = ImageChops.difference(rgb, bg).convert("L").point(lambda v: 255 if v > 24 else 0)
    return diff.histogram()[255] / (256 * 256)


def _pick_icon_src() -> Path:
    found = [p for p in _SQUARE_CANDIDATES if p.exists()]
    if not found:
        raise SystemExit("[make_assets] 资源图片里没有方形标志图")
    return min(found, key=_busy_ratio)

ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]
# Inno Setup 6 各 DPI 下的标准尺寸（100% / 150% / 200%）
WIZARD_BIG = {"100": (164, 314), "150": (246, 459), "200": (328, 628)}
WIZARD_SMALL = {"100": (55, 55), "150": (83, 80), "200": (110, 106)}


def _log(msg: str) -> None:
    print(f"[make_assets] {msg}", flush=True)


def _mark_bbox(img: Image.Image) -> tuple[int, int, int, int]:
    """标志（与底色差异明显的像素）的外接框。底色取左上角像素。"""
    rgb = img.convert("RGB")
    bg = Image.new("RGB", rgb.size, rgb.getpixel((5, 5)))
    diff = ImageChops.difference(rgb, bg).convert("L").point(lambda v: 255 if v > 40 else 0)
    box = diff.getbbox()
    if not box:
        raise SystemExit("[make_assets] 图标源里找不到标志")
    return box


def _square_around(box: tuple[int, int, int, int], pad_ratio: float,
                   limit: tuple[int, int]) -> tuple[int, int, int, int]:
    """以标志中心取正方形，边长 = 标志长边 × (1 + 2·pad)，不越出原图。"""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    side = max(x1 - x0, y1 - y0) * (1 + 2 * pad_ratio)
    side = min(side, *limit)
    left = min(max(cx - side / 2, 0), limit[0] - side)
    top = min(max(cy - side / 2, 0), limit[1] - side)
    return int(left), int(top), int(left + side), int(top + side)


def _rounded(img: Image.Image, radius_ratio: float) -> Image.Image:
    """圆角方块：任务栏/开始菜单里直角的浅色方块很突兀。"""
    img = img.convert("RGBA")
    mask = Image.new("L", img.size, 0)
    r = int(img.width * radius_ratio)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, img.width - 1, img.height - 1), r, fill=255)
    img.putalpha(mask)
    return img


def _fit(img: Image.Image, size: tuple[int, int], bg: tuple[int, ...]) -> Image.Image:
    """等比缩放后居中放到 size 画布上（向导小图不是严格正方形）。bg 给 4 元组 = 透明底。"""
    w, h = size
    scale = min(w / img.width, h / img.height)
    resized = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                         Image.LANCZOS)
    canvas = Image.new("RGBA" if len(bg) == 4 else "RGB", size, bg)
    canvas.paste(resized, ((w - resized.width) // 2, (h - resized.height) // 2),
                 resized if resized.mode == "RGBA" else None)
    return canvas


def make_icon_and_small() -> None:
    icon_src = _pick_icon_src()
    _log(f"图标源：{icon_src.name}（busy={_busy_ratio(icon_src):.3f}）")
    src = Image.open(icon_src).convert("RGB")
    bg = src.getpixel((5, 5))
    box = _mark_bbox(src)

    # 图标：T 占约 70%，否则 16px 下只剩一个点
    ico = _rounded(src.crop(_square_around(box, 0.18, src.size)), 0.22)
    ico.save(HERE / "icon.ico", format="ICO", sizes=[(s, s) for s in ICO_SIZES])
    ico.resize((256, 256), Image.LANCZOS).save(HERE / "icon_256.png")
    _log(f"icon.ico（{', '.join(map(str, ICO_SIZES))}）")

    # 向导右上角小图：同一个标志做成圆角方块，四角透明。
    # ★ 直角的米色方块贴在白色向导页右上角像一块补丁（2026-10-15 用户反馈），圆角 + 透明角才融得进去。
    #   先在大图上切圆角再缩小，边缘抗锯齿比缩小后再切干净。
    #   四周留 6% 透明边：贴着页面边缘的圆角看不出是圆角。
    mark = _rounded(src.crop(_square_around(box, 0.16, src.size)), 0.22)
    pad = round(mark.width * 0.06)
    padded = Image.new("RGBA", (mark.width + 2 * pad, mark.height + 2 * pad), (0, 0, 0, 0))
    padded.paste(mark, (pad, pad), mark)
    for dpi, size in WIZARD_SMALL.items():
        _fit(padded, size, (0, 0, 0, 0)).save(HERE / f"wizard_small_{dpi}.png")
    _log("wizard_small_{100,150,200}.png")


def make_big() -> None:
    src = Image.open(BIG_SRC).convert("RGB")
    for dpi, (w, h) in WIZARD_BIG.items():
        # 源图比例与目标几乎一致（1:1.917 vs 1:1.915），按宽缩放后居中裁掉多出的几像素
        scale = w / src.width
        resized = src.resize((w, round(src.height * scale)), Image.LANCZOS)
        top = max(0, (resized.height - h) // 2)
        resized.crop((0, top, w, top + h)).save(HERE / f"wizard_big_{dpi}.png")
    _log("wizard_big_{100,150,200}.png")


def main() -> None:
    if not BIG_SRC.exists():
        raise SystemExit(f"[make_assets] 缺源图 {BIG_SRC}")
    make_icon_and_small()
    make_big()


if __name__ == "__main__":
    main()
