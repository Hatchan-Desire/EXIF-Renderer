"""撮影情報テキストを画像に合成する。

元画像のピクセルは拡大縮小・色変換を一切せず、テキストが乗る範囲以外は
そのままの値を保つ。白枠モードでは元画像をキャンバスへ 1:1 で貼り付ける。
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont

from .exif import PhotoInfo

POSITIONS = (
    "top-left", "top-center", "top-right",
    "bottom-left", "bottom-center", "bottom-right",
)


@dataclass
class Style:
    position: str | None = None      # None のときモードに応じた既定値
    font_size: int | None = None     # 下段の文字サイズ(px)。None で画像サイズから自動
    font_scale: float = 1.0          # 自動サイズに掛ける倍率(font_size 指定時は無視)
    color: str | None = None         # None のとき 重ね書き=白 / 白枠=濃いグレー
    frame: bool = False              # チェキ風の白枠を付けてそこに書く
    frame_color: str = "#FFFFFF"
    shadow: bool = True              # 重ね書き時に影を付ける
    font_regular: Path | None = None
    font_bold: Path | None = None
    separator: str = "  |  "


def _default_font(name: str) -> Path:
    return Path(str(resources.files("exif_renderer") / "fonts" / name))


def _load_fonts(style: Style, lower_size: int) -> tuple[ImageFont.FreeTypeFont, ImageFont.FreeTypeFont]:
    upper_size = max(1, round(lower_size * 1.1))
    bold = style.font_bold or style.font_regular or _default_font("NotoSans-Bold.ttf")
    regular = style.font_regular or _default_font("NotoSans-Regular.ttf")
    return (
        ImageFont.truetype(str(bold), upper_size),
        ImageFont.truetype(str(regular), lower_size),
    )


@dataclass
class _Block:
    lines: list[tuple[str, ImageFont.FreeTypeFont, float]]  # 文字列, フォント, 幅
    line_heights: list[int]
    gap: int
    width: int
    height: int


def _layout(info: PhotoInfo, style: Style, lower_size: int) -> _Block:
    f_upper, f_lower = _load_fonts(style, lower_size)
    lines = []
    for text, font in ((info.upper_line(style.separator), f_upper),
                       (info.lower_line(style.separator), f_lower)):
        if text:
            lines.append((text, font, font.getlength(text)))
    heights = [sum(f.getmetrics()) for _, f, _ in lines]
    gap = round(lower_size * 0.25)
    width = int(max(w for _, _, w in lines) + 0.999)
    height = sum(heights) + gap * (len(lines) - 1)
    return _Block(lines, heights, gap, width, height)


def _text_mask(block: _Block, align: str, pad: int) -> Image.Image:
    """テキスト部分を 0-255 の濃度で表したマスク(周囲に pad の余白付き)。"""
    mask = Image.new("L", (block.width + pad * 2, block.height + pad * 2), 0)
    draw = ImageDraw.Draw(mask)
    y = pad
    for (text, font, w), h in zip(block.lines, block.line_heights):
        if align == "left":
            x = pad
        elif align == "right":
            x = pad + block.width - w
        else:
            x = pad + (block.width - w) / 2
        draw.text((x, y), text, font=font, fill=255, anchor="la")
        y += h + block.gap
    return mask


def _composite(img: Image.Image, xy: tuple[int, int], mask: Image.Image,
               color: tuple[int, ...], shadow: Image.Image | None) -> None:
    """mask の範囲だけ img を書き換える(それ以外のピクセルは触らない)。

    影は文字色と反対の明るさ(明るい文字なら黒、暗い文字なら白)で付ける。
    """
    x, y = xy
    box = (x, y, x + mask.width, y + mask.height)
    region = img.crop(box)
    if shadow is not None:
        luminance = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
        v = 0 if luminance >= 128 else 255
        shade = (v, v, v, 255)[: len(img.getbands())]
        region = Image.composite(Image.new(img.mode, region.size, shade), region, shadow)
    fill = color[: len(img.getbands())]
    if img.mode == "RGBA" and len(fill) == 3:
        fill = (*fill, 255)
    region = Image.composite(Image.new(img.mode, region.size, fill), region, mask)
    # マスクが 0 の画素は Image.composite の結果が元の値と完全に一致するので、そのまま貼り戻す。
    # 画像の外にはみ出した部分は paste 時に切り捨てられる。
    img.paste(region, (x, y))


def _align_of(position: str) -> str:
    return position.rsplit("-", 1)[1] if "-" in position else "center"


def render(img: Image.Image, info: PhotoInfo, style: Style) -> Image.Image:
    """img(向き補正済み、RGB / RGBA)に撮影情報を合成した新しい画像を返す。"""
    if img.mode not in ("RGB", "RGBA"):
        raise ValueError(f"unsupported mode: {img.mode}")

    short = min(img.size)
    if style.frame:
        return _render_frame(img, info, style, short)
    return _render_overlay(img, info, style, short)


def _render_overlay(img: Image.Image, info: PhotoInfo, style: Style, short: int) -> Image.Image:
    position = style.position or "bottom-right"
    if position not in POSITIONS:
        raise ValueError(f"position must be one of {POSITIONS}")
    size = style.font_size or max(8, round(short * 0.022 * style.font_scale))
    color = ImageColor.getrgb(style.color or "#FFFFFF")
    block = _layout(info, style, size)

    margin = round(short * 0.03)
    pad = max(2, round(size * 0.4))
    align = _align_of(position)
    vert = position.split("-")[0]

    if align == "left":
        bx = margin
    elif align == "right":
        bx = img.width - margin - block.width
    else:
        bx = (img.width - block.width) // 2
    by = margin if vert == "top" else img.height - margin - block.height

    mask = _text_mask(block, align, pad)
    shadow = None
    if style.shadow:
        off = max(1, round(size * 0.04))
        shadow = Image.new("L", mask.size, 0)
        shadow.paste(mask, (off, off))
        shadow = shadow.filter(ImageFilter.GaussianBlur(max(1, size * 0.08)))
        shadow = shadow.point(lambda v: round(v * 0.6))

    out = img.copy()
    _composite(out, (bx - pad, by - pad), mask, color, shadow)
    return out


def _render_frame(img: Image.Image, info: PhotoInfo, style: Style, short: int) -> Image.Image:
    position = style.position or "bottom-center"
    if position not in POSITIONS:
        raise ValueError(f"position must be one of {POSITIONS}")
    size = style.font_size or max(8, round(short * 0.028 * style.font_scale))
    color = ImageColor.getrgb(style.color or "#333333")
    frame_color = ImageColor.getrgb(style.frame_color)
    block = _layout(info, style, size)

    border = round(short * 0.05)
    bottom = max(round(short * 0.18), block.height + border * 2)
    W, H = img.width + border * 2, img.height + border + bottom

    fill = frame_color[:3] + ((255,) if img.mode == "RGBA" else ())
    canvas = Image.new(img.mode, (W, H), fill)
    canvas.paste(img, (border, border))  # 元画像は 1:1 でそのまま配置

    align = _align_of(position)
    if align == "left":
        bx = border
    elif align == "right":
        bx = W - border - block.width
    else:
        bx = (W - block.width) // 2
    by = img.height + border + (bottom - block.height) // 2

    pad = 2
    mask = _text_mask(block, align, pad)
    _composite(canvas, (bx - pad, by - pad), mask, color, None)
    return canvas
