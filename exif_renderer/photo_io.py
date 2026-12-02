"""画像の読み込み・保存。画質を落とさないことを最優先にする。"""

from __future__ import annotations

import re
import struct
from pathlib import Path

from PIL import Image

from .exif import (
    TAG_EXIF_IFD, TAG_ORIENTATION, TAG_PIXEL_X, TAG_PIXEL_Y,
)

SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}

FORMAT_EXT = {"JPEG": ".jpg", "PNG": ".png", "TIFF": ".tif"}

_TRANSPOSE = {
    2: (Image.Transpose.FLIP_LEFT_RIGHT,),
    3: (Image.Transpose.ROTATE_180,),
    4: (Image.Transpose.FLIP_TOP_BOTTOM,),
    5: (Image.Transpose.TRANSPOSE,),
    6: (Image.Transpose.ROTATE_270,),
    7: (Image.Transpose.TRANSVERSE,),
    8: (Image.Transpose.ROTATE_90,),
}


class UnsupportedImage(Exception):
    pass


def _bit_depth_over_8(path: Path, img: Image.Image) -> bool:
    """Pillow は 16bit の RGB 画像を黙って 8bit に落として開くため、事前に検出する。"""
    if img.format == "PNG":
        with open(path, "rb") as f:
            head = f.read(25)
        return len(head) >= 25 and head[24] > 8
    if img.format == "TIFF":
        bps = img.tag_v2.get(258, (8,))
        if isinstance(bps, int):
            bps = (bps,)
        return any(b > 8 for b in bps)
    return False


def open_image(path: Path, draft_max: int | None = None) -> tuple[Image.Image, Image.Image]:
    """(元の Image, 向き補正済みで RGB/RGBA の Image) を返す。

    draft_max を指定すると、JPEG は縮小デコードして高速に開く(プレビュー専用。
    元画像の向き補正後サイズは src.info["full_size"] に入る)。
    """
    src = Image.open(path)
    if src.format not in ("JPEG", "MPO", "PNG", "TIFF"):
        raise UnsupportedImage(f"未対応の形式です: {src.format}")
    if _bit_depth_over_8(path, src):
        raise UnsupportedImage("8bit を超える画像は、劣化を避けるため現在は未対応です")

    orientation = src.getexif().get(TAG_ORIENTATION, 1)
    w, h = src.size
    src.info["full_size"] = (h, w) if orientation in (5, 6, 7, 8) else (w, h)
    if draft_max and src.format in ("JPEG", "MPO"):
        src.draft("RGB", (draft_max, draft_max))

    img = src
    if img.mode in ("L", "P"):
        img = img.convert("RGBA" if "transparency" in img.info else "RGB")
    elif img.mode == "LA":
        img = img.convert("RGBA")
    elif img.mode not in ("RGB", "RGBA"):
        # CMYK・16bit グレー等は変換すると色や階調が変わるため扱わない
        raise UnsupportedImage(f"未対応のカラーモードです: {img.mode}")
    else:
        img.load()

    for t in _TRANSPOSE.get(orientation, ()):
        img = img.transpose(t)  # 90 度単位の回転・反転なので画素値は変わらない
    return src, img


# ---------------------------------------------------------------- EXIF

def _patch_raw_exif(raw: bytes, size: tuple[int, int]) -> bytes | None:
    """JPEG の APP1 に入っていた EXIF バイト列を直接書き換える。

    Pillow で EXIF を作り直すとメーカーノート等のオフセットが壊れることがあるため、
    元のバイト列はそのまま残し、以下だけを上書きする。
      - Orientation を 1 に(画素側で向きを補正済みのため)
      - PixelXDimension / PixelYDimension を出力サイズに
      - IFD1(埋め込みサムネイル)へのリンクを切る(合成前の絵が表示されるのを防ぐ)
    """
    data = bytearray(raw)
    base = 6 if data.startswith(b"Exif\x00\x00") else 0
    order = bytes(data[base:base + 2])
    if order == b"II":
        e = "<"
    elif order == b"MM":
        e = ">"
    else:
        return None
    try:
        if struct.unpack_from(e + "H", data, base + 2)[0] != 42:
            return None

        def entries(ifd: int):
            n = struct.unpack_from(e + "H", data, base + ifd)[0]
            for i in range(n):
                pos = base + ifd + 2 + 12 * i
                tag, typ, count = struct.unpack_from(e + "HHI", data, pos)
                yield pos, tag, typ, count
            yield base + ifd + 2 + 12 * n, None, None, None  # 次の IFD へのポインタ位置

        def put(pos: int, typ: int, count: int, value: int) -> None:
            if count != 1:
                return
            if typ == 3 and value <= 0xFFFF:
                struct.pack_into(e + "H", data, pos + 8, value)
            elif typ == 4:
                struct.pack_into(e + "I", data, pos + 8, value)

        ifd0 = struct.unpack_from(e + "I", data, base + 4)[0]
        exif_ifd = None
        for pos, tag, typ, count in entries(ifd0):
            if tag is None:
                struct.pack_into(e + "I", data, pos, 0)
            elif tag == TAG_ORIENTATION:
                put(pos, typ, count, 1)
            elif tag == TAG_EXIF_IFD:
                exif_ifd = struct.unpack_from(e + "I", data, pos + 8)[0]
        if exif_ifd:
            for pos, tag, typ, count in entries(exif_ifd):
                if tag == TAG_PIXEL_X:
                    put(pos, typ, count, size[0])
                elif tag == TAG_PIXEL_Y:
                    put(pos, typ, count, size[1])
    except struct.error:
        return None
    return bytes(data)


def build_exif(src: Image.Image, size: tuple[int, int]) -> bytes | None:
    raw = src.info.get("exif")
    if raw:
        patched = _patch_raw_exif(raw, size)
        if patched is not None:
            return patched
    exif = src.getexif()
    if not exif:
        return None
    exif[TAG_ORIENTATION] = 1
    sub = exif.get_ifd(TAG_EXIF_IFD)
    if sub:
        sub[TAG_PIXEL_X] = size[0]
        sub[TAG_PIXEL_Y] = size[1]
    return exif.tobytes()


def _patch_xmp(xmp):
    if not xmp:
        return None
    if isinstance(xmp, str):
        xmp = xmp.encode("utf-8")
    xmp = re.sub(rb'tiff:Orientation="\d"', b'tiff:Orientation="1"', xmp)
    xmp = re.sub(rb"<tiff:Orientation>\d</tiff:Orientation>",
                 b"<tiff:Orientation>1</tiff:Orientation>", xmp)
    return xmp


# ---------------------------------------------------------------- 保存

def save_image(out: Image.Image, src: Image.Image, path: Path, fmt: str,
               jpeg_quality: str = "max") -> None:
    exif = build_exif(src, out.size)
    icc = src.info.get("icc_profile")
    xmp = _patch_xmp(src.info.get("xmp") or src.info.get("XML:com.adobe.xmp"))

    params: dict = {}
    if icc:
        params["icc_profile"] = icc

    if fmt == "JPEG":
        if out.mode == "RGBA":
            raise UnsupportedImage("透過付き画像は JPEG で保存できません。--format png を指定してください")
        if jpeg_quality == "keep" and src.format in ("JPEG", "MPO"):
            # 元ファイルと同じ量子化テーブル・サブサンプリングで保存(ファイルサイズが元に近い)
            params["qtables"] = src.quantization
            params["subsampling"] = _jpeg_subsampling(src)
        elif jpeg_quality in ("max", "keep"):
            # 量子化を最小(全係数 1)・色差の間引き無し(4:4:4)。再圧縮による誤差を最小にする
            params["quality"] = 100
            params["subsampling"] = 0
        else:
            params["quality"] = int(jpeg_quality)
            params["subsampling"] = 0
        params["optimize"] = True
        if xmp:
            params["xmp"] = xmp
        if exif:
            if len(exif) > 65533:
                print(f"  警告: EXIF が JPEG の上限(64KB)を超えるため、{path.name} には EXIF を書き込みません")
                exif = None
            else:
                params["exif"] = exif
    elif fmt == "PNG":
        params["compress_level"] = 6  # PNG は可逆圧縮。画質には影響しない
        if exif:
            params["exif"] = exif
        if xmp:
            params["pnginfo"] = _png_xmp(xmp)
    elif fmt == "TIFF":
        params["compression"] = "tiff_lzw"  # 可逆圧縮
        if exif:
            params["exif"] = exif
    else:
        raise ValueError(fmt)

    out.save(path, format=fmt, **params)


def _png_xmp(xmp: bytes):
    from PIL.PngImagePlugin import PngInfo
    info = PngInfo()
    info.add_itxt("XML:com.adobe.xmp", xmp.decode("utf-8", errors="ignore"))
    return info


def _jpeg_subsampling(src: Image.Image) -> int:
    from PIL import JpegImagePlugin
    s = JpegImagePlugin.get_sampling(src)
    return s if s in (0, 1, 2) else 0
