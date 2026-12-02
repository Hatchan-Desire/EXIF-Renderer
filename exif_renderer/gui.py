"""ドラッグ&ドロップで使える GUI(PySide6)。

起動: exif-renderer-gui  または  python -m exif_renderer.gui
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSettings, Qt, QThread, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)

from .core import DEFAULT_OUT_DIRNAME, OutputOptions, collect_inputs, process_file, render_preview
from .photo_io import SUPPORTED_EXTS, UnsupportedImage
from .render import Style

COLORS = {"white": "#FFFFFF", "black": "#000000"}
SIZES = {"small": 0.75, "medium": 1.0, "large": 1.35}
POSITION_LABELS = [
    ("top-left", "↖ 左上"), ("top-center", "↑ 上"), ("top-right", "↗ 右上"),
    ("bottom-left", "↙ 左下"), ("bottom-center", "↓ 下"), ("bottom-right", "↘ 右下"),
]


# ------------------------------------------------------------------ 設定

@dataclass
class Settings:
    mode: str = "overlay"                        # overlay / frame
    pos_overlay: str = "bottom-right"
    pos_frame: str = "bottom-center"
    color_overlay: str = "white"                 # 白枠モードの文字色は黒で固定
    size: str = "medium"
    shadow: bool = True
    format: str = "keep"                         # keep / png / tiff
    jpeg_quality: str = "max"                    # max / keep
    output_dir: str = ""                         # 空なら入力と同じ場所の exif-rendered/

    @property
    def position(self) -> str:
        return self.pos_frame if self.mode == "frame" else self.pos_overlay

    @property
    def color(self) -> str:
        return "black" if self.mode == "frame" else self.color_overlay

    def style(self) -> Style:
        return Style(
            position=self.position,
            frame=self.mode == "frame",
            color=COLORS[self.color],
            font_scale=SIZES[self.size],
            shadow=self.shadow,
        )

    def output_options(self) -> OutputOptions:
        return OutputOptions(
            output_dir=Path(self.output_dir) if self.output_dir else None,
            format=self.format,
            jpeg_quality=self.jpeg_quality,
        )

    # QSettings への保存・復元
    def save(self, qs: QSettings) -> None:
        for k, v in self.__dict__.items():
            qs.setValue(k, v)

    @classmethod
    def load(cls, qs: QSettings) -> "Settings":
        s = cls()
        for k, default in s.__dict__.items():
            v = qs.value(k, default)
            if isinstance(default, bool):
                v = v if isinstance(v, bool) else str(v).lower() == "true"
            setattr(s, k, v)
        # 想定外の値が保存されていた場合は既定値に戻す
        d = cls()
        valid = {
            "mode": ("overlay", "frame"), "size": tuple(SIZES), "format": ("keep", "png", "tiff"),
            "jpeg_quality": ("max", "keep"), "color_overlay": tuple(COLORS),
            "pos_overlay": tuple(p for p, _ in POSITION_LABELS),
            "pos_frame": ("bottom-left", "bottom-center", "bottom-right"),
        }
        for k, allowed in valid.items():
            if getattr(s, k) not in allowed:
                setattr(s, k, getattr(d, k))
        return s


# ------------------------------------------------------------------ 部品

SEGMENT_STYLE = """
QPushButton { padding: 4px 6px; }
QPushButton:checked { background-color: #2563EB; color: white; border: 1px solid #1D4ED8; border-radius: 4px; }
QPushButton:checked:disabled { background-color: #93A8D6; color: #F3F4F6; }
"""


class Segmented(QWidget):
    """排他的に 1 つを選ぶボタン列。"""

    changed = Signal(str)

    def __init__(self, items: list[tuple[str, str]], columns: int | None = None):
        super().__init__()
        self.setStyleSheet(SEGMENT_STYLE)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        columns = columns or len(items)
        for i, (key, label) in enumerate(items):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setMinimumHeight(30)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.clicked.connect(lambda _=False, k=key: self.changed.emit(k))
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b, i // columns, i % columns)

    def set_value(self, key: str) -> None:
        if key in self.buttons:
            self.buttons[key].setChecked(True)

    def set_enabled_keys(self, keys) -> None:
        for k, b in self.buttons.items():
            b.setEnabled(k in keys)


class Preview(QWidget):
    """プレビュー表示 兼 ドロップ先。"""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(360, 300)
        self.pixmap: QPixmap | None = None
        self.message = "ここに写真またはフォルダをドラッグ&ドロップ\n(JPEG / PNG / TIFF)"
        self.hover = False

    def set_image(self, pixmap: QPixmap | None, message: str = "") -> None:
        self.pixmap = pixmap
        if message:
            self.message = message
        self.update()

    def set_hover(self, on: bool) -> None:
        self.hover = on
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = self.rect().adjusted(6, 6, -6, -6)
        if self.pixmap and not self.pixmap.isNull():
            scaled = self.pixmap.size().scaled(r.size(), Qt.AspectRatioMode.KeepAspectRatio)
            x = r.x() + (r.width() - scaled.width()) // 2
            y = r.y() + (r.height() - scaled.height()) // 2
            p.drawPixmap(x, y, scaled.width(), scaled.height(), self.pixmap)
        else:
            p.setPen(self.palette().color(self.foregroundRole()))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.message)
        if self.hover or not self.pixmap:
            pen = QPen(QColor("#3B82F6") if self.hover else QColor("#9CA3AF"), 2, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawRoundedRect(r, 8, 8)


def _to_pixmap(img) -> QPixmap:
    img = img.convert("RGBA") if img.mode == "RGBA" else img.convert("RGB")
    fmt = QImage.Format.Format_RGBA8888 if img.mode == "RGBA" else QImage.Format.Format_RGB888
    data = img.tobytes()
    qimg = QImage(data, img.width, img.height, img.width * len(img.getbands()), fmt)
    return QPixmap.fromImage(qimg.copy())


# ------------------------------------------------------------------ バックグラウンド処理

class _PreviewSignals(QObject):
    done = Signal(int, object, str)  # 依頼番号, PIL Image or None, エラーメッセージ


class PreviewTask(QRunnable):
    def __init__(self, seq: int, path: Path, style: Style):
        super().__init__()
        self.seq, self.path, self.style = seq, path, style
        self.signals = _PreviewSignals()

    def run(self) -> None:
        try:
            img, _ = render_preview(self.path, self.style)
            self.signals.done.emit(self.seq, img, "")
        except Exception as e:  # noqa: BLE001  プレビューの失敗は表示するだけ
            self.signals.done.emit(self.seq, None, str(e))


class ExportWorker(QThread):
    progress = Signal(int, int, str)          # 完了数, 総数, ファイル名
    finished_all = Signal(list, list)         # 成功した出力パス, (入力パス, エラー) の一覧

    def __init__(self, files: list[Path], style: Style, opts: OutputOptions):
        super().__init__()
        self.files, self.style, self.opts = files, style, opts

    def run(self) -> None:
        used: set[Path] = set()
        ok, errors = [], []
        for i, path in enumerate(self.files):
            self.progress.emit(i, len(self.files), path.name)
            try:
                ok.append(process_file(path, self.style, self.opts, used).dst)
            except (UnsupportedImage, OSError, ValueError, RuntimeError) as e:
                errors.append((path, str(e)))
        self.progress.emit(len(self.files), len(self.files), "")
        self.finished_all.emit(ok, errors)


# ------------------------------------------------------------------ メインウィンドウ

class MainWindow(QMainWindow):
    def __init__(self, initial: list[Path] | None = None):
        super().__init__()
        self.setWindowTitle("EXIF Renderer")
        self.resize(1180, 760)
        self.setAcceptDrops(True)

        self.qsettings = QSettings("EXIF-Renderer", "EXIF-Renderer")
        self.s = Settings.load(self.qsettings)
        self.pool = QThreadPool.globalInstance()
        self.preview_seq = 0
        self._preview_tasks: dict[int, PreviewTask] = {}  # 実行中タスクの参照を保持
        self.worker: ExportWorker | None = None
        self.preview_timer = QTimer(self, singleShot=True, interval=120)
        self.preview_timer.timeout.connect(self._start_preview)

        # ---- 左: プレビュー + ファイル一覧
        self.preview = Preview()
        self.file_list = QListWidget()
        self.file_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.file_list.setMaximumHeight(170)
        self.file_list.currentRowChanged.connect(self._on_current_changed)

        add_files = QPushButton("ファイルを追加…")
        add_files.clicked.connect(self._choose_files)
        add_dir = QPushButton("フォルダを追加…")
        add_dir.clicked.connect(self._choose_dir)
        remove = QPushButton("選択を削除")
        remove.clicked.connect(self._remove_selected)
        clear = QPushButton("すべて削除")
        clear.clicked.connect(self._clear)
        row = QHBoxLayout()
        for b in (add_files, add_dir, remove, clear):
            row.addWidget(b)
        row.addStretch(1)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.addWidget(self.preview, 1)
        ll.addLayout(row)
        ll.addWidget(self.file_list)

        # ---- 右: 設定
        self.seg_mode = Segmented([("overlay", "写真に重ねる"), ("frame", "白枠")])
        self.seg_pos = Segmented(POSITION_LABELS, columns=3)
        self.seg_color = Segmented([("white", "白"), ("black", "黒")])
        self.seg_size = Segmented([("small", "小"), ("medium", "中"), ("large", "大")])
        self.seg_shadow = Segmented([("on", "あり"), ("off", "なし")])
        self.seg_format = Segmented([("keep", "元と同じ"), ("png", "PNG"), ("tiff", "TIFF")])
        self.seg_quality = Segmented([("max", "最高画質"), ("keep", "元に合わせる")])

        self.seg_mode.changed.connect(self._on_mode)
        self.seg_pos.changed.connect(self._on_pos)
        self.seg_color.changed.connect(self._on_color)
        self.seg_size.changed.connect(lambda v: self._set("size", v))
        self.seg_shadow.changed.connect(lambda v: self._set("shadow", v == "on"))
        self.seg_format.changed.connect(lambda v: self._set("format", v, preview=False))
        self.seg_quality.changed.connect(lambda v: self._set("jpeg_quality", v, preview=False))

        self.out_label = QLabel()
        self.out_label.setWordWrap(True)
        out_change = QPushButton("変更…")
        out_change.clicked.connect(self._choose_output)
        out_reset = QPushButton("既定に戻す")
        out_reset.clicked.connect(lambda: self._set_output(""))
        out_row = QHBoxLayout()
        out_row.addWidget(out_change)
        out_row.addWidget(out_reset)

        self.export_btn = QPushButton("書き出し")
        self.export_btn.setMinimumHeight(44)
        self.export_btn.setStyleSheet("font-weight: bold; font-size: 15px;")
        self.export_btn.clicked.connect(lambda: self._export(self.files()))
        self.export_one_btn = QPushButton("選択中の 1 枚を書き出し")
        self.export_one_btn.setMinimumHeight(32)
        self.export_one_btn.clicked.connect(lambda: self._export(self._current_file()))
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.status = QLabel()
        self.status.setWordWrap(True)

        settings_panel = QWidget()
        rl = QVBoxLayout(settings_panel)
        rl.setContentsMargins(0, 0, 8, 0)

        def section(title: str, widget: QWidget, note: QLabel | None = None):
            lbl = QLabel(title)
            lbl.setStyleSheet("font-weight: bold; margin-top: 6px;")
            rl.addWidget(lbl)
            rl.addWidget(widget)
            if note:
                rl.addWidget(note)

        section("スタイル", self.seg_mode)
        self.pos_note = QLabel("白枠では左・中央・右のみ選べます")
        self.pos_note.setStyleSheet("color: gray; font-size: 11px;")
        section("位置", self.seg_pos, self.pos_note)
        self.color_note = QLabel("白枠では黒で固定です")
        self.color_note.setStyleSheet("color: gray; font-size: 11px;")
        section("文字色", self.seg_color, self.color_note)
        section("文字サイズ", self.seg_size)
        section("影", self.seg_shadow)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        rl.addWidget(line)
        section("出力形式", self.seg_format)
        self.format_note = QLabel()
        self.format_note.setWordWrap(True)
        self.format_note.setStyleSheet("color: gray; font-size: 11px;")
        rl.addWidget(self.format_note)
        section("JPEG の画質", self.seg_quality)
        out_title = QLabel("出力先")
        out_title.setStyleSheet("font-weight: bold; margin-top: 6px;")
        rl.addWidget(out_title)
        rl.addWidget(self.out_label)
        rl.addLayout(out_row)
        rl.addStretch(1)

        # 設定部分は縦に収まらないときスクロールし、書き出しボタンは常に下に表示する
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(settings_panel)

        right = QWidget()
        right.setMinimumWidth(310)
        right.setMaximumWidth(400)
        outer = QVBoxLayout(right)
        outer.addWidget(scroll, 1)
        outer.addWidget(self.progress)
        outer.addWidget(self.status)
        outer.addWidget(self.export_one_btn)
        outer.addWidget(self.export_btn)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setChildrenCollapsible(False)
        self.setCentralWidget(splitter)

        self._sync_controls()
        if initial:
            self.add_paths(initial)

    # ---- 設定の反映
    def _sync_controls(self) -> None:
        s = self.s
        frame = s.mode == "frame"
        self.seg_mode.set_value(s.mode)
        self.seg_pos.set_enabled_keys(
            [p for p, _ in POSITION_LABELS if not frame or p.startswith("bottom")])
        self.pos_note.setVisible(frame)
        self.seg_pos.set_value(s.position)
        self.seg_color.set_value(s.color)
        self.seg_color.set_enabled_keys(["black"] if frame else list(COLORS))
        self.color_note.setVisible(frame)
        self.seg_size.set_value(s.size)
        self.seg_shadow.set_value("on" if s.shadow else "off")
        self.seg_shadow.setEnabled(not frame)
        self.seg_format.set_value(s.format)
        self.seg_quality.set_value(s.jpeg_quality)
        self.seg_quality.setEnabled(s.format == "keep")
        self.format_note.setText(
            "PNG / TIFF は可逆形式で、文字以外の部分は元と完全に同じ画素になります。"
            if s.format != "keep" else
            "JPEG は保存し直す際にごくわずかな誤差が出ます。完全に同一の画素が必要なら PNG / TIFF を選んでください。"
        )
        self.out_label.setText(s.output_dir or f"入力ファイルと同じ場所の {DEFAULT_OUT_DIRNAME} フォルダ")
        self._update_export_label()

    def _set(self, key: str, value, preview: bool = True) -> None:
        setattr(self.s, key, value)
        self.s.save(self.qsettings)
        self._sync_controls()
        if preview:
            self._schedule_preview()

    def _on_mode(self, mode: str) -> None:
        self._set("mode", mode)

    def _on_pos(self, pos: str) -> None:
        self._set("pos_frame" if self.s.mode == "frame" else "pos_overlay", pos)

    def _on_color(self, color: str) -> None:
        if self.s.mode != "frame":
            self._set("color_overlay", color)

    def _set_output(self, path: str) -> None:
        self._set("output_dir", path, preview=False)

    def _choose_output(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "出力先フォルダを選択", self.s.output_dir or "")
        if d:
            self._set_output(d)

    # ---- ファイル一覧
    def files(self) -> list[Path]:
        return [Path(self.file_list.item(i).data(Qt.ItemDataRole.UserRole))
                for i in range(self.file_list.count())]

    def add_paths(self, paths: list[Path]) -> None:
        files, _ = collect_inputs(paths)
        files = [f for f in files if f.suffix.lower() in SUPPORTED_EXTS]
        existing = {p.resolve() for p in self.files()}
        added = 0
        for f in files:
            if f.resolve() in existing:
                continue
            item = QListWidgetItem(f.name)
            item.setData(Qt.ItemDataRole.UserRole, str(f))
            item.setToolTip(str(f))
            self.file_list.addItem(item)
            existing.add(f.resolve())
            added += 1
        if added and self.file_list.currentRow() < 0:
            self.file_list.setCurrentRow(0)
        self.status.setText("対応する画像がありませんでした" if paths and not files else "")
        self._update_export_label()
        self._schedule_preview()

    def _choose_files(self) -> None:
        exts = " ".join(f"*{e}" for e in sorted(SUPPORTED_EXTS))
        names, _ = QFileDialog.getOpenFileNames(self, "写真を選択", "", f"画像 ({exts})")
        self.add_paths([Path(n) for n in names])

    def _choose_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "フォルダを選択")
        if d:
            self.add_paths([Path(d)])

    def _remove_selected(self) -> None:
        for item in self.file_list.selectedItems():
            self.file_list.takeItem(self.file_list.row(item))
        self._update_export_label()
        self._schedule_preview()

    def _clear(self) -> None:
        self.file_list.clear()
        self._update_export_label()
        self._schedule_preview()

    def _current_file(self) -> list[Path]:
        item = self.file_list.currentItem()
        return [Path(item.data(Qt.ItemDataRole.UserRole))] if item else []

    def _on_current_changed(self, _row: int) -> None:
        self._update_export_label()
        self._schedule_preview()

    def _update_export_label(self) -> None:
        n = self.file_list.count()
        idle = self.worker is None
        self.export_btn.setText(f"すべて書き出し({n} 枚)" if n else "すべて書き出し")
        self.export_btn.setEnabled(n > 0 and idle)
        self.export_one_btn.setEnabled(self.file_list.currentItem() is not None and idle)

    # ---- ドラッグ&ドロップ
    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.preview.set_hover(True)

    def dragLeaveEvent(self, _e) -> None:
        self.preview.set_hover(False)

    def dropEvent(self, e) -> None:
        self.preview.set_hover(False)
        paths = [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.add_paths(paths)
            e.acceptProposedAction()

    # ---- プレビュー
    def _schedule_preview(self) -> None:
        self.preview_timer.start()

    def _start_preview(self) -> None:
        item = self.file_list.currentItem()
        self.preview_seq += 1
        if item is None:
            self.preview.set_image(None, "ここに写真またはフォルダをドラッグ&ドロップ\n(JPEG / PNG / TIFF)")
            return
        task = PreviewTask(self.preview_seq, Path(item.data(Qt.ItemDataRole.UserRole)), self.s.style())
        task.signals.done.connect(self._preview_done)
        self._preview_tasks[self.preview_seq] = task
        self.pool.start(task)

    def _preview_done(self, seq: int, img, error: str) -> None:
        self._preview_tasks.pop(seq, None)
        if seq != self.preview_seq:
            return  # 古い依頼の結果は捨てる
        if img is None:
            self.preview.set_image(None, f"プレビューできません\n{error}")
        else:
            self.preview.set_image(_to_pixmap(img))

    # ---- 書き出し
    def _export(self, files: list[Path]) -> None:
        if not files or self.worker is not None:
            return
        self.worker = ExportWorker(files, self.s.style(), self.s.output_options())
        self.worker.progress.connect(self._on_progress)
        self.worker.finished_all.connect(self._on_finished)
        self.progress.setRange(0, len(files))
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self._update_export_label()
        self.worker.start()

    def _on_progress(self, done: int, total: int, name: str) -> None:
        self.progress.setValue(done)
        self.status.setText(f"処理中: {name}({done + 1}/{total})" if name else "完了")

    def _on_finished(self, ok: list[Path], errors: list) -> None:
        self.worker.wait()
        self.worker = None
        self.progress.setVisible(False)
        self._update_export_label()
        self.status.setText(f"{len(ok)} 枚を書き出しました" + (f"、{len(errors)} 枚失敗" if errors else ""))

        box = QMessageBox(self)
        box.setWindowTitle("書き出し完了")
        text = f"{len(ok)} 枚を書き出しました。"
        if errors:
            box.setIcon(QMessageBox.Icon.Warning)
            text += f"\n{len(errors)} 枚は失敗しました。"
            box.setDetailedText("\n".join(f"{p.name}: {msg}" for p, msg in errors))
        box.setText(text)
        open_btn = box.addButton("出力先を開く", QMessageBox.ButtonRole.ActionRole) if ok else None
        box.addButton(QMessageBox.StandardButton.Ok)
        box.exec()
        if open_btn is not None and box.clickedButton() is open_btn:
            for folder in sorted({p.parent for p in ok}):
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def closeEvent(self, e) -> None:
        if self.worker is not None:
            QMessageBox.information(self, "処理中", "書き出しが終わるまでお待ちください。")
            e.ignore()
            return
        self.s.save(self.qsettings)
        super().closeEvent(e)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("EXIF Renderer")
    # アイコンやショートカットにファイルをドロップして起動した場合も受け付ける
    initial = [Path(a) for a in sys.argv[1:] if Path(a).exists()]
    win = MainWindow(initial)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
