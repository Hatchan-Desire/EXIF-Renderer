"""コマンドライン入口。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .exif import read_info
from .photo_io import FORMAT_EXT, SUPPORTED_EXTS, UnsupportedImage, open_image, save_image
from .render import POSITIONS, Style, render

DEFAULT_OUT_DIRNAME = "exif-rendered"


def _collect_inputs(paths: list[Path]) -> list[Path]:
    files = []
    for p in paths:
        if p.is_dir():
            files.extend(sorted(c for c in p.iterdir()
                                if c.is_file() and c.suffix.lower() in SUPPORTED_EXTS))
        elif p.is_file():
            files.append(p)
        else:
            print(f"見つかりません: {p}", file=sys.stderr)
    return files


def _output_path(out_dir: Path, stem: str, ext: str, used: set[Path]) -> Path:
    """yyyymmddhhmmss.拡張子。同じ秒の写真や既存ファイルと重なる場合は _1, _2 … を付ける。"""
    candidate = out_dir / f"{stem}{ext}"
    i = 1
    while candidate in used or candidate.exists():
        candidate = out_dir / f"{stem}_{i}{ext}"
        i += 1
    used.add(candidate)
    return candidate


def _jpeg_quality(v: str) -> str:
    if v in ("max", "keep"):
        return v
    if v.isdigit() and 1 <= int(v) <= 100:
        return v
    raise argparse.ArgumentTypeError("max / keep / 1〜100 のいずれかを指定してください")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="exif-renderer",
        description="写真の撮影情報(EXIF)を画像に合成します。元ファイルは変更しません。",
    )
    p.add_argument("inputs", nargs="+", type=Path, help="写真ファイルまたはフォルダ")
    p.add_argument("-o", "--output", type=Path,
                   help=f"出力フォルダ(既定: 入力ファイルと同じ場所の {DEFAULT_OUT_DIRNAME}/)")
    p.add_argument("--frame", action="store_true",
                   help="チェキ風の白枠を付け、枠の部分に情報を書く")
    p.add_argument("--frame-color", default="#FFFFFF", help="白枠の色(既定: #FFFFFF)")
    p.add_argument("--position", choices=POSITIONS,
                   help="文字の位置(既定: 重ね書きは bottom-right、白枠は bottom-center)。"
                        "白枠モードでは left/center/right の部分だけが使われる")
    p.add_argument("--font-size", type=int, help="下段の文字サイズ(px)。上段はこの 1.1 倍。既定は画像サイズから自動")
    p.add_argument("--color", help="文字色(例: #FFFFFF, white)。既定: 重ね書き=白 / 白枠=#333333")
    p.add_argument("--no-shadow", action="store_true", help="重ね書き時の文字の影を付けない")
    p.add_argument("--font", type=Path, help="下段のフォントファイル(既定: Noto Sans Regular)")
    p.add_argument("--font-bold", type=Path, help="上段のフォントファイル(既定: Noto Sans Bold)")
    p.add_argument("--format", choices=("keep", "jpeg", "png", "tiff"), default="keep",
                   help="出力形式(既定: 入力と同じ)。png / tiff は可逆圧縮")
    p.add_argument("--jpeg-quality", type=_jpeg_quality, default="max",
                   help="JPEG 出力時の画質。max=品質100・4:4:4(既定) / "
                        "keep=元ファイルと同じ量子化テーブル / 1〜100")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    style = Style(
        position=args.position,
        font_size=args.font_size,
        color=args.color,
        frame=args.frame,
        frame_color=args.frame_color,
        shadow=not args.no_shadow,
        font_regular=args.font,
        font_bold=args.font_bold,
    )

    files = _collect_inputs(args.inputs)
    if not files:
        print("処理する画像がありません", file=sys.stderr)
        return 1

    used: set[Path] = set()
    failed = 0
    for path in files:
        try:
            src, img = open_image(path)
            info = read_info(path, src, img.size)
            out = render(img, info, style)

            fmt = "JPEG" if src.format == "MPO" else src.format
            if args.format != "keep":
                fmt = args.format.upper()
            ext = FORMAT_EXT[fmt]
            if args.format == "keep" and path.suffix.lower() in SUPPORTED_EXTS:
                ext = path.suffix.lower()

            out_dir = args.output or (path.parent / DEFAULT_OUT_DIRNAME)
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = _output_path(out_dir, info.taken_at.strftime("%Y%m%d%H%M%S"), ext, used)
            if out_path.resolve() == path.resolve():
                raise RuntimeError("出力先が入力ファイルと同じです")
            save_image(out, src, out_path, fmt, args.jpeg_quality)
            print(f"{path} -> {out_path}")
            print(f"    {info.upper_line()}")
            print(f"    {info.lower_line()}")
        except (UnsupportedImage, OSError, ValueError, RuntimeError) as e:
            failed += 1
            print(f"{path}: 失敗しました: {e}", file=sys.stderr)

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
