from fractions import Fraction
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat, TiffImagePlugin

from exif_renderer import cli
from exif_renderer.exif import format_shutter_speed, camera_name
from exif_renderer.photo_io import open_image

W, H = 1200, 800


def _photo(seed: int = 0) -> Image.Image:
    """ノイズ入りのグラデーション(圧縮誤差が出やすい写真っぽい画像)。"""
    import random
    rnd = random.Random(seed)
    img = Image.linear_gradient("L").resize((W, H)).convert("RGB")
    noise = Image.frombytes("RGB", (W, H), bytes(rnd.randrange(256) for _ in range(W * H * 3)))
    return Image.blend(img, noise, 0.3)


def _exif(orientation: int = 1) -> Image.Exif:
    exif = Image.Exif()
    exif[0x010F] = "SONY"
    exif[0x0110] = "ILCE-7M4"
    exif[0x0112] = orientation
    sub = exif.get_ifd(0x8769)
    sub[0x829A] = TiffImagePlugin.IFDRational(1, 250)
    sub[0x829D] = TiffImagePlugin.IFDRational(18, 10)
    sub[0x8827] = 400
    sub[0x9003] = "2025:11:03 14:05:09"
    sub[0x920A] = TiffImagePlugin.IFDRational(50, 1)
    sub[0xA434] = "FE 50mm F1.8"
    return exif


@pytest.fixture
def jpeg(tmp_path: Path) -> Path:
    p = tmp_path / "DSC00001.JPG"
    _photo().save(p, quality=92, exif=_exif().tobytes())
    return p


def test_formatters():
    assert format_shutter_speed(1 / 250) == "1/250s"
    assert format_shutter_speed(0.8) == "0.8s"
    assert format_shutter_speed(2) == "2s"
    assert format_shutter_speed(1 / 3) == "1/3s"
    assert camera_name("Canon", "Canon EOS R5") == "Canon EOS R5"
    assert camera_name("NIKON CORPORATION", "NIKON Z 6_2") == "NIKON Z 6_2"
    assert camera_name("SONY", "ILCE-7M4") == "SONY ILCE-7M4"


def test_overlay_jpeg(jpeg: Path, tmp_path: Path):
    out_dir = tmp_path / "out"
    assert cli.main([str(jpeg), "-o", str(out_dir)]) == 0
    out = out_dir / "20251103140509.jpg"
    assert out.exists()
    src = Image.open(jpeg)
    res = Image.open(out)
    assert res.size == src.size
    exif = res.getexif()
    assert exif[0x0110] == "ILCE-7M4"
    assert exif.get_ifd(0x8769)[0xA434] == "FE 50mm F1.8"
    # 文字の無い左上領域は再圧縮誤差のみ(最大でもごくわずか)
    diff = ImageChops.difference(src.convert("RGB"), res.convert("RGB")).crop((0, 0, W // 2, H // 2))
    assert max(hi for _, hi in diff.getextrema()) <= 3
    assert max(ImageStat.Stat(diff).mean) < 0.5
    # 右下には文字が描かれている
    diff_br = ImageChops.difference(src.convert("RGB"), res.convert("RGB")).crop((W // 2, H * 3 // 4, W, H))
    assert max(hi for _, hi in diff_br.getextrema()) > 100


def test_png_output_is_pixel_exact_outside_text(jpeg: Path, tmp_path: Path):
    out_dir = tmp_path / "out"
    assert cli.main([str(jpeg), "-o", str(out_dir), "--format", "png"]) == 0
    _, decoded = open_image(jpeg)
    res = Image.open(out_dir / "20251103140509.png").convert("RGB")
    bbox = ImageChops.difference(decoded, res).getbbox()
    # 変化した範囲は右下の文字周辺だけ
    assert bbox is not None and bbox[0] > W // 3 and bbox[1] > H * 2 // 3


def test_frame_keeps_original_pixels(jpeg: Path, tmp_path: Path):
    out_dir = tmp_path / "out"
    assert cli.main([str(jpeg), "-o", str(out_dir), "--frame", "--format", "png"]) == 0
    _, decoded = open_image(jpeg)
    res = Image.open(out_dir / "20251103140509.png").convert("RGB")
    border = round(min(W, H) * 0.05)
    assert res.width == W + border * 2 and res.height > H + border
    inner = res.crop((border, border, border + W, border + H))
    assert ImageChops.difference(decoded, inner).getbbox() is None


def test_orientation_is_applied(tmp_path: Path):
    p = tmp_path / "rot.jpg"
    _photo().save(p, quality=95, exif=_exif(orientation=6).tobytes())
    out_dir = tmp_path / "out"
    assert cli.main([str(p), "-o", str(out_dir)]) == 0
    res = Image.open(out_dir / "20251103140509.jpg")
    assert res.size == (H, W)
    assert res.getexif()[0x0112] == 1


def test_name_collision(jpeg: Path, tmp_path: Path):
    out_dir = tmp_path / "out"
    assert cli.main([str(jpeg), "-o", str(out_dir)]) == 0
    assert cli.main([str(jpeg), "-o", str(out_dir)]) == 0
    assert (out_dir / "20251103140509_1.jpg").exists()


def test_16bit_png_rejected(tmp_path: Path):
    p = tmp_path / "deep.png"
    Image.new("I;16", (10, 10)).save(p)
    assert cli.main([str(p), "-o", str(tmp_path / "out")]) == 1


def test_keep_quality(jpeg: Path, tmp_path: Path):
    out_dir = tmp_path / "out"
    assert cli.main([str(jpeg), "-o", str(out_dir), "--jpeg-quality", "keep"]) == 0
    res = Image.open(out_dir / "20251103140509.jpg")
    assert res.quantization == Image.open(jpeg).quantization


def test_preview_reports_original_size(tmp_path: Path):
    from exif_renderer.core import render_preview
    p = tmp_path / "rot.jpg"
    _photo().save(p, quality=95, exif=_exif(orientation=6).tobytes())
    img, info = render_preview(p, cli_style(), max_side=400)
    assert (info.width, info.height) == (H, W)
    assert max(img.size) <= 800 and img.width < img.height


def cli_style():
    from exif_renderer.render import Style
    return Style()


def test_gui_settings_roundtrip(tmp_path: Path):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QSettings
    from exif_renderer.gui import Settings
    qs = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    s = Settings(mode="frame", pos_frame="bottom-left", color_overlay="white", size="large", shadow=False)
    s.save(qs)
    qs.sync()
    r = Settings.load(QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat))
    assert r == s
    # 白枠では文字色は黒で固定
    assert r.style().frame and r.style().color == "#000000" and r.style().position == "bottom-left"
