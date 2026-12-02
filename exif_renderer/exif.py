"""写真ファイルから合成用の撮影情報を取り出す。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image

# IFD0
TAG_MAKE = 0x010F
TAG_MODEL = 0x0110
TAG_ORIENTATION = 0x0112
TAG_DATETIME = 0x0132
TAG_EXIF_IFD = 0x8769
# Exif IFD
TAG_EXPOSURE_TIME = 0x829A
TAG_F_NUMBER = 0x829D
TAG_ISO = 0x8827
TAG_DATETIME_ORIGINAL = 0x9003
TAG_DATETIME_DIGITIZED = 0x9004
TAG_FOCAL_LENGTH = 0x920A
TAG_PIXEL_X = 0xA002
TAG_PIXEL_Y = 0xA003
TAG_LENS_MODEL = 0xA434


@dataclass
class PhotoInfo:
    camera: str | None
    lens: str | None
    width: int
    height: int
    file_size: int
    iso: int | None
    focal_length: float | None
    f_number: float | None
    exposure_time: float | None
    taken_at: datetime

    # ---- 表示用文字列 ----
    def upper_line(self, sep: str = "  |  ") -> str:
        return sep.join(p for p in (self.camera, self.lens) if p)

    def lower_line(self, sep: str = "  |  ") -> str:
        parts = [
            f"{self.width}×{self.height}",
            format_file_size(self.file_size),
        ]
        if self.iso:
            parts.append(f"ISO {self.iso}")
        if self.focal_length:
            parts.append(f"{_fmt_number(self.focal_length)}mm")
        if self.f_number:
            parts.append(f"f/{_fmt_number(self.f_number)}")
        if self.exposure_time:
            parts.append(format_shutter_speed(self.exposure_time))
        return sep.join(parts)


def _fmt_number(v: float) -> str:
    return f"{round(v, 1):.1f}".rstrip("0").rstrip(".")


def format_file_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f}MB"
    return f"{size / 1024:.0f}KB"


def format_shutter_speed(t: float) -> str:
    if t <= 0:
        return ""
    if t < 1:
        n = 1 / t
        # 1/250 のように分母が整数になる値は分数表記、0.8 秒などは小数表記
        if abs(n - round(n)) / n < 0.03:
            return f"1/{round(n)}s"
        return f"{_fmt_number(t)}s"
    return f"{_fmt_number(t)}s"


def _clean_str(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, bytes):
        v = v.decode("utf-8", errors="ignore")
    v = str(v).replace("\x00", "").strip()
    return v or None


def _to_float(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, tuple):
        if len(v) == 2 and all(isinstance(x, int) for x in v):  # (分子, 分母)
            return v[0] / v[1] if v[1] else None
        v = v[0] if v else None
        if v is None:
            return None
    try:
        f = float(v)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return f if f > 0 else None


def _to_int(v) -> int | None:
    f = _to_float(v)
    return int(round(f)) if f else None


def _parse_datetime(v) -> datetime | None:
    s = _clean_str(v)
    if not s:
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M"):
        try:
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    return None


def camera_name(make: str | None, model: str | None) -> str | None:
    """"Canon" + "Canon EOS R5" のようにメーカー名が重複する場合は機種名だけにする。"""
    if not model:
        return make
    if not make:
        return model
    first = make.split()[0].lower()
    if model.lower().startswith(first):
        return model
    return f"{make} {model}"


def read_info(path: Path, img: Image.Image, oriented_size: tuple[int, int]) -> PhotoInfo:
    exif = img.getexif()
    sub = exif.get_ifd(TAG_EXIF_IFD)

    taken = (
        _parse_datetime(sub.get(TAG_DATETIME_ORIGINAL))
        or _parse_datetime(sub.get(TAG_DATETIME_DIGITIZED))
        or _parse_datetime(exif.get(TAG_DATETIME))
        or datetime.fromtimestamp(os.path.getmtime(path))
    )

    return PhotoInfo(
        camera=camera_name(_clean_str(exif.get(TAG_MAKE)), _clean_str(exif.get(TAG_MODEL))),
        lens=_clean_str(sub.get(TAG_LENS_MODEL)),
        width=oriented_size[0],
        height=oriented_size[1],
        file_size=path.stat().st_size,
        iso=_to_int(sub.get(TAG_ISO)),
        focal_length=_to_float(sub.get(TAG_FOCAL_LENGTH)),
        f_number=_to_float(sub.get(TAG_F_NUMBER)),
        exposure_time=_to_float(sub.get(TAG_EXPOSURE_TIME)),
        taken_at=taken,
    )
