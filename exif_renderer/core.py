"""1 枚の写真を処理する共通処理(CLI・GUI 共用)。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from .exif import PhotoInfo, read_info
from .photo_io import FORMAT_EXT, SUPPORTED_EXTS, open_image, save_image
from .render import Style, render

DEFAULT_OUT_DIRNAME = "exif-rendered"


@dataclass
class OutputOptions:
    output_dir: Path | None = None   # None のとき入力ファイルと同じ場所の exif-rendered/
    format: str = "keep"             # keep / jpeg / png / tiff
    jpeg_quality: str = "max"        # max / keep / "1"〜"100"


@dataclass
class Result:
    src: Path
    dst: Path
    info: PhotoInfo


def collect_inputs(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    """(処理対象のファイル, 見つからなかったパス)。フォルダは直下の対応画像を対象にする。"""
    files, missing = [], []
    for p in paths:
        if p.is_dir():
            files.extend(sorted(c for c in p.iterdir()
                                if c.is_file() and c.suffix.lower() in SUPPORTED_EXTS))
        elif p.is_file():
            files.append(p)
        else:
            missing.append(p)
    return files, missing


def _output_path(out_dir: Path, stem: str, ext: str, used: set[Path]) -> Path:
    """yyyymmddhhmmss.拡張子。同じ秒の写真や既存ファイルと重なる場合は _1, _2 … を付ける。"""
    candidate = out_dir / f"{stem}{ext}"
    i = 1
    while candidate in used or candidate.exists():
        candidate = out_dir / f"{stem}_{i}{ext}"
        i += 1
    used.add(candidate)
    return candidate


def process_file(path: Path, style: Style, opts: OutputOptions,
                 used: set[Path] | None = None) -> Result:
    if used is None:
        used = set()
    src, img = open_image(path)
    info = read_info(path, src, img.size)
    out = render(img, info, style)

    fmt = "JPEG" if src.format == "MPO" else src.format
    if opts.format != "keep":
        fmt = opts.format.upper()
    ext = FORMAT_EXT[fmt]
    if opts.format == "keep" and path.suffix.lower() in SUPPORTED_EXTS:
        ext = path.suffix.lower()

    out_dir = opts.output_dir or (path.parent / DEFAULT_OUT_DIRNAME)
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = _output_path(out_dir, info.taken_at.strftime("%Y%m%d%H%M%S"), ext, used)
    if dst.resolve() == path.resolve():
        raise RuntimeError("出力先が入力ファイルと同じです")
    save_image(out, src, dst, fmt, opts.jpeg_quality)
    return Result(path, dst, info)


def render_preview(path: Path, style: Style, max_side: int = 1600):
    """プレビュー用に縮小した画像へ合成する。

    文字サイズや余白は画像の短辺に対する比率で決まるため、縮小画像に描いても
    実際の出力と同じ見た目になる。表示する解像度・容量は元画像の値を使う。
    """
    src, img = open_image(path, draft_max=max_side)
    info = read_info(path, src, src.info["full_size"])
    scale = min(1.0, max_side / max(img.size))
    if scale < 1.0:
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))))
    preview_style = style
    if style.font_size:
        ratio = min(img.size) / min(info.width, info.height)
        preview_style = replace(style, font_size=max(1, round(style.font_size * ratio)))
    return render(img, info, preview_style), info
