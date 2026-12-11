import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.crash_guard import log_exception, write_text_atomic
from core.document_reader import FILE_DIALOG_FILTER, read_document
from core.video_cutter import extract_frame_thumbnail
from core.timestamp_engine import (
    TimestampSegment,
    ValidationResult,
    auto_fix_segments,
    export_segments_csv,
    export_segments_srt,
    extract_timestamps_auto,
    format_manifest_txt,
    format_seconds,
    parse_manifest_txt,
    validate_segments,
)
from ui.motion import PALETTE, AnimatedButton, monospace_font


class ClaudeImportDialog(QDialog):
    """Dialog to paste or load timestamp output from Claude / GPT or any supported file."""

    def __init__(self, default_dir="", parent=None):
        super().__init__(parent)
        self.default_dir = default_dir
        self.detected_format = ""
        self.setWindowTitle("Import / Paste Timestamp (Claude, ChatGPT, Gemini, Semua Format)")
        self.resize(800, 540)

        layout = QVBoxLayout(self)
        hint = QLabel(
            "Paste hasil timestamp dari AI atau muat file apa saja (.docx, .doc, .odt, .xlsx, .csv, .pdf, "
            ".srt, .vtt, .ass, .lrc, .json, .yaml, .html, .xml, .txt, .md)."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{PALETTE['text_muted']};")
        layout.addWidget(hint)

        top = QHBoxLayout()
        load_btn = AnimatedButton("Muat dari File", icon_name="open", variant="secondary")
        load_btn.clicked.connect(self._load_file)
        top.addWidget(load_btn)
        self.file_badge = QLabel("")
        self.file_badge.setStyleSheet(f"color:{PALETTE['text_muted']};")
        top.addWidget(self.file_badge)
        top.addStretch()
        layout.addLayout(top)

        self.editor = QTextEdit()
        self.editor.setPlaceholderText("Paste daftar timestamp Claude/GPT/Gemini atau isi file di sini...")
        layout.addWidget(self.editor, 1)

        self.merge_existing = QCheckBox(
            "Pertahankan teks narasi & catatan editor yang sudah ada (cocokkan nomor Part)"
        )
        self.merge_existing.setChecked(True)
        layout.addWidget(self.merge_existing)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Import Timestamp")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _load_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Pilih File Timestamp / Dokumen", self.default_dir, FILE_DIALOG_FILTER
        )
        if path:
            try:
                text, fmt = read_document(path)
                self.detected_format = fmt
                self.file_badge.setText(f"{Path(path).name} ({fmt})")
                self.editor.setPlainText(text)
            except Exception as exc:
                QMessageBox.warning(self, "Gagal Membaca File", f"Tidak bisa membaca {path}:\n{exc}")


class BulkTimestampEditDialog(QDialog):
    """Bulk plain-text editor for fast timestamp repair."""

    def __init__(self, initial_text: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Perbaiki Timestamp Massal (Mode Teks)")
        self.resize(820, 520)

        layout = QVBoxLayout(self)
        hint = QLabel(
            "Edit langsung format: FILE_STEM | MODE (310 atau full) | HH:MM:SS - HH:MM:SS | CATATAN\n"
            "Tips: Baris diawali # diabaikan. Klik Simpan untuk mem-parse dan memvalidasi ulang."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{PALETTE['text_muted']};")
        layout.addWidget(hint)

        self.editor = QTextEdit()
        self.editor.setFont(monospace_font(10))
        self.editor.setPlainText(initial_text)
        layout.addWidget(self.editor, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class ThumbnailWorker(QObject):
    """Extract start/end preview frame thumbnails off the GUI thread."""

    completed = Signal(int, str, str, str)
    finished = Signal()

    def __init__(
        self,
        request_id: int,
        video_path: str,
        start_sec: float,
        end_sec: float,
        cache_dir: Path,
        stop_event: threading.Event | None = None,
    ):
        super().__init__()
        self.request_id = int(request_id)
        self.video_path = str(video_path or "")
        self.start_sec = float(start_sec)
        self.end_sec = float(end_sec)
        self.cache_dir = Path(cache_dir)
        self.stop_event = stop_event or threading.Event()

    def run(self):
        try:
            if self.stop_event.is_set():
                return
            if not self.video_path or not os.path.isfile(self.video_path):
                self.completed.emit(self.request_id, "", "", "Pilih video input untuk preview frame.")
                return
            vid_hash = hashlib.sha1(self.video_path.encode("utf-8", errors="ignore")).hexdigest()[:12]
            start_jpg = self.cache_dir / f"{vid_hash}_s_{round(self.start_sec, 1):.1f}_320.jpg"
            end_jpg = self.cache_dir / f"{vid_hash}_e_{round(self.end_sec, 1):.1f}_320.jpg"
            s_out = extract_frame_thumbnail(
                self.video_path, self.start_sec, start_jpg, width=320, stop_event=self.stop_event
            )
            if self.stop_event.is_set():
                return
            e_out = extract_frame_thumbnail(
                self.video_path, self.end_sec, end_jpg, width=320, stop_event=self.stop_event
            )
            if self.stop_event.is_set():
                return
            self.completed.emit(
                self.request_id,
                str(s_out) if s_out else "",
                str(e_out) if e_out else "",
                "",
            )
        except InterruptedError:
            pass
        except Exception as exc:
            self.completed.emit(self.request_id, "", "", str(exc))
        finally:
            self.finished.emit()


class TimestampTab(QWidget):
    """Tab 1: JIMAT TIMESTAMP - Universal Extraction, Validation, and Repair."""

    segments_changed = Signal(object, object)  # list[TimestampSegment], ValidationResult
    proceed_to_jimat310_requested = Signal()
    save_manifest_requested = Signal()
    script_text_changed = Signal(str)
    file_dropped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.segments: list[TimestampSegment] = []
        self.outro_text: str = ""
        self.detected_format: str = "-"
        self.video_duration_sec: float | None = None
        self.video_path: str = ""
        self.take_sec: float = 3.0
        self.skip_sec: float = 10.0
        self.default_assets_dir: str = ""
        self.validation = ValidationResult(False, [], [], "Belum diekstrak.")
        self._updating_table = False
        self._undo_stack: list[list[dict]] = []
        self._thumb_thread: QThread | None = None
        self._thumb_worker: ThumbnailWorker | None = None
        self._thumb_stop_event: threading.Event | None = None
        self._retired_thumb_threads: list[tuple[QThread, ThumbnailWorker]] = []
        self._thumb_request_id: int = 0
        self._thumb_cache_dir = Path(tempfile.gettempdir()) / "jimat_thumb_cache"
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(200)
        self._preview_timer.timeout.connect(self.preview_selected_segment)
        self.setAcceptDrops(True)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        # Toolbar
        toolbar = QFrame()
        toolbar.setObjectName("Panel")
        tl = QVBoxLayout(toolbar)
        tl.setContentsMargins(12, 10, 12, 10)
        row1 = QHBoxLayout()
        row1.setSpacing(6)

        self.extract_btn = AnimatedButton("Ekstrak Otomatis", icon_name="extract", variant="secondary")
        self.extract_btn.clicked.connect(self.extract_from_current_script)
        row1.addWidget(self.extract_btn)

        self.import_btn = AnimatedButton("Import / Paste AI", icon_name="import", variant="secondary")
        self.import_btn.clicked.connect(self.import_claude_gpt)
        row1.addWidget(self.import_btn)

        self.include_gaps_chk = QCheckBox('Sertakan klip "Keluarin visual/dialognya" (UTUH)')
        self.include_gaps_chk.setChecked(True)
        self.include_gaps_chk.toggled.connect(self._on_include_gaps_toggled)
        row1.addWidget(self.include_gaps_chk)
        row1.addStretch()

        self.undo_btn = AnimatedButton("Undo", icon_name="undo", variant="ghost")
        self.undo_btn.setEnabled(False)
        self.undo_btn.clicked.connect(self.undo_last)
        row1.addWidget(self.undo_btn)

        self.autofix_btn = AnimatedButton("Auto-Perbaiki", icon_name="fix", variant="secondary")
        self.autofix_btn.clicked.connect(self.run_auto_fix)
        row1.addWidget(self.autofix_btn)

        self.bulk_edit_btn = AnimatedButton("Perbaiki Massal", icon_name="edit", variant="ghost")
        self.bulk_edit_btn.clicked.connect(self.open_bulk_editor)
        row1.addWidget(self.bulk_edit_btn)

        self.validate_btn = AnimatedButton("Validasi", icon_name="check", variant="secondary")
        self.validate_btn.clicked.connect(self.revalidate)
        row1.addWidget(self.validate_btn)

        self.export_btn = AnimatedButton("Export", icon_name="export", variant="ghost")
        self.export_btn.clicked.connect(self.export_timestamps)
        row1.addWidget(self.export_btn)

        self.save_btn = AnimatedButton("Simpan", icon_name="save", variant="ghost")
        self.save_btn.clicked.connect(self.save_manifest_requested.emit)
        row1.addWidget(self.save_btn)

        tl.addLayout(row1)
        root.addWidget(toolbar)

        # Validation Gate Banner
        self.banner = QFrame()
        self.banner.setObjectName("ValidationBanner")
        bl = QVBoxLayout(self.banner)
        bl.setContentsMargins(12, 10, 12, 10)
        bl.setSpacing(6)
        btop = QHBoxLayout()
        self.banner_title = QLabel("Menunggu ekstraksi timestamp")
        self.banner_title.setStyleSheet("font-size:14px; font-weight:700;")
        btop.addWidget(self.banner_title, 1)

        self.format_badge = QLabel("Format: -")
        self.format_badge.setStyleSheet(
            f"background:{PALETTE['surface']}; border:1px solid {PALETTE['border']}; "
            f"border-radius:6px; padding:4px 9px; color:{PALETTE['text_muted']};"
        )
        btop.addWidget(self.format_badge)

        self.proceed_btn = AnimatedButton("Lanjut ke JIMAT 310", icon_name="arrow_right", variant="primary")
        self.proceed_btn.clicked.connect(self.proceed_to_jimat310_requested.emit)
        btop.addWidget(self.proceed_btn)
        bl.addLayout(btop)

        self.issue_list = QListWidget()
        self.issue_list.setMaximumHeight(95)
        self.issue_list.itemClicked.connect(self._on_issue_clicked)
        self.issue_list.hide()
        bl.addWidget(self.issue_list)
        root.addWidget(self.banner)

        # Splitter: Editable Timestamp Table + Raw Script Viewer/Editor
        splitter = QSplitter(Qt.Vertical)

        table_panel = QFrame()
        table_panel.setObjectName("Panel")
        tpl = QVBoxLayout(table_panel)
        tpl.setContentsMargins(12, 10, 12, 10)
        t_head = QHBoxLayout()
        t_lbl = QLabel("DAFTAR SEGMEN (Drag & drop file ke jendela ini, atau edit sel langsung)")
        t_lbl.setStyleSheet("font-weight:700;")
        t_head.addWidget(t_lbl)
        t_head.addStretch()

        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText("Cari Part, Timestamp, atau Catatan...")
        self.filter_input.setMaximumWidth(260)
        self.filter_input.textChanged.connect(self._apply_filter)
        t_head.addWidget(self.filter_input)

        add_btn = AnimatedButton("Tambah", icon_name="plus", variant="ghost", compact=True)
        add_btn.clicked.connect(self.add_row)
        t_head.addWidget(add_btn)
        del_btn = AnimatedButton("Hapus", icon_name="trash", variant="danger", compact=True)
        del_btn.clicked.connect(self.delete_selected_row)
        t_head.addWidget(del_btn)
        tpl.addLayout(t_head)

        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels([
            "Aktif", "Part / File", "Tipe", "Start", "End",
            "Durasi", "Mode", "Est. Klip", "Catatan Editor", "Status",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setAlternatingRowColors(True)
        hdr = self.table.horizontalHeader()
        hdr.setMinimumSectionSize(44)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.Interactive)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(8, QHeaderView.Stretch)
        hdr.setSectionResizeMode(9, QHeaderView.ResizeToContents)
        self.table.setColumnWidth(6, 112)
        self.table.itemChanged.connect(self._on_table_item_changed)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        tpl.addWidget(self.table, 1)
        splitter.addWidget(table_panel)

        lower_splitter = QSplitter(Qt.Horizontal)

        script_panel = QFrame()
        script_panel.setObjectName("Panel")
        spl = QVBoxLayout(script_panel)
        spl.setContentsMargins(12, 10, 12, 10)
        s_head = QHBoxLayout()
        s_title = QLabel("SKRIP / DATA SUMBER (Auto-load dari 01_INPUT\\skrip, drag-drop, atau paste di sini)")
        s_title.setStyleSheet("font-weight:700;")
        s_head.addWidget(s_title)
        s_head.addStretch()
        self.script_stats = QLabel("0 karakter")
        self.script_stats.setStyleSheet(f"color:{PALETTE['text_muted']};")
        s_head.addWidget(self.script_stats)
        spl.addLayout(s_head)

        self.raw_script_edit = QTextEdit()
        self.raw_script_edit.setPlaceholderText(
            "Skrip/timestamp dari 01_INPUT\\skrip (Word, PDF, Excel, CSV, SRT, JSON, YAML, TXT, dll.) otomatis dimuat di sini, "
            "atau paste output Claude/ChatGPT/Gemini apa pun lalu klik Ekstrak Otomatis."
        )
        self.raw_script_edit.textChanged.connect(self._on_raw_script_edited)
        spl.addWidget(self.raw_script_edit, 1)
        lower_splitter.addWidget(script_panel)

        preview_panel = QFrame()
        preview_panel.setObjectName("Panel")
        pvl = QVBoxLayout(preview_panel)
        pvl.setContentsMargins(12, 10, 12, 10)
        pvl.setSpacing(6)

        pv_head = QHBoxLayout()
        pv_title = QLabel("PREVIEW ADEGAN")
        pv_title.setStyleSheet("font-weight:700;")
        pv_head.addWidget(pv_title)
        pv_head.addStretch()
        self.preview_info_label = QLabel("Pilih baris segmen untuk preview")
        self.preview_info_label.setStyleSheet(f"color:{PALETTE['text_muted']}; font-size:11px;")
        pv_head.addWidget(self.preview_info_label)
        self.preview_btn = AnimatedButton("Preview Adegan", icon_name="film", variant="secondary", compact=True)
        self.preview_btn.clicked.connect(self.preview_selected_segment)
        pv_head.addWidget(self.preview_btn)
        pvl.addLayout(pv_head)

        self.preview_warning_label = QLabel("")
        self.preview_warning_label.setStyleSheet(f"color:{PALETTE['warning']}; font-size:11px; font-weight:600;")
        self.preview_warning_label.hide()
        pvl.addWidget(self.preview_warning_label)

        thumbs_row = QHBoxLayout()
        thumbs_row.setSpacing(10)
        thumb_style = (
            f"background:#11141A; border:1px solid {PALETTE['border']}; "
            f"border-radius:6px; color:{PALETTE['text_muted']};"
        )

        start_box = QVBoxLayout()
        start_box.setSpacing(4)
        self.thumb_start_title = QLabel("Start (--:--:--)")
        self.thumb_start_title.setFont(monospace_font(9))
        self.thumb_start_title.setStyleSheet(f"color:{PALETTE['text_muted']};")
        start_box.addWidget(self.thumb_start_title)
        self.thumb_start_label = QLabel("Belum ada preview")
        self.thumb_start_label.setFixedSize(240, 135)
        self.thumb_start_label.setAlignment(Qt.AlignCenter)
        self.thumb_start_label.setStyleSheet(thumb_style)
        start_box.addWidget(self.thumb_start_label)
        thumbs_row.addLayout(start_box)

        end_box = QVBoxLayout()
        end_box.setSpacing(4)
        self.thumb_end_title = QLabel("End (--:--:--)")
        self.thumb_end_title.setFont(monospace_font(9))
        self.thumb_end_title.setStyleSheet(f"color:{PALETTE['text_muted']};")
        end_box.addWidget(self.thumb_end_title)
        self.thumb_end_label = QLabel("Belum ada preview")
        self.thumb_end_label.setFixedSize(240, 135)
        self.thumb_end_label.setAlignment(Qt.AlignCenter)
        self.thumb_end_label.setStyleSheet(thumb_style)
        end_box.addWidget(self.thumb_end_label)
        thumbs_row.addLayout(end_box)
        thumbs_row.addStretch()
        pvl.addLayout(thumbs_row)
        pvl.addStretch()
        lower_splitter.addWidget(preview_panel)
        lower_splitter.setStretchFactor(0, 3)
        lower_splitter.setStretchFactor(1, 2)

        splitter.addWidget(lower_splitter)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if urls:
            local_path = urls[0].toLocalFile()
            if local_path:
                self.file_dropped.emit(local_path)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _push_undo(self):
        snapshot = [s.to_dict() for s in self.segments]
        self._undo_stack.append(snapshot)
        if len(self._undo_stack) > 30:
            self._undo_stack.pop(0)
        self.undo_btn.setEnabled(True)

    def undo_last(self):
        if not self._undo_stack:
            return
        snap = self._undo_stack.pop()
        self.segments = [TimestampSegment.from_dict(d) for d in snap]
        self.undo_btn.setEnabled(len(self._undo_stack) > 0)
        self.revalidate()

    def set_video_context(self, duration_sec: float | None, take_sec: float = 3.0, skip_sec: float = 10.0):
        self.video_duration_sec = duration_sec
        self.take_sec = float(take_sec)
        self.skip_sec = float(skip_sec)
        self.revalidate()

    def set_video_path(self, path: str):
        self.video_path = str(path or "")
        self._thumb_request_id += 1
        row = self.table.currentRow()
        if 0 <= row < len(self.segments):
            self._start_preview_for_segment(self.segments[row])
        else:
            self.thumb_start_label.setPixmap(QPixmap())
            self.thumb_start_label.setText("Belum ada preview")
            self.thumb_end_label.setPixmap(QPixmap())
            self.thumb_end_label.setText("Belum ada preview")
            self.preview_warning_label.hide()

    def shutdown_background_tasks(self) -> list[QThread]:
        self._preview_timer.stop()
        self._thumb_request_id += 1
        if self._thumb_stop_event is not None:
            self._thumb_stop_event.set()
        dangling: list[QThread] = []
        if self._thumb_thread is not None:
            if self._thumb_thread.isRunning():
                self._thumb_thread.quit()
                if not self._thumb_thread.wait(1500):
                    dangling.append(self._thumb_thread)
            self._thumb_thread = None
            self._thumb_worker = None
        for thread, _worker in list(self._retired_thumb_threads):
            if thread.isRunning():
                thread.quit()
                if not thread.wait(1500):
                    dangling.append(thread)
        self._retired_thumb_threads.clear()
        return dangling

    def _update_preview_warning(self, seg: TimestampSegment | None):
        if seg is not None and seg.cut_mode == "full" and 0.0 < seg.duration_seconds < 5.0:
            self.preview_warning_label.setText("Durasi <5s: otomatis re-encode presisi frame di JIMAT 310")
            self.preview_warning_label.show()
        else:
            self.preview_warning_label.hide()

    def _on_table_selection_changed(self):
        if self._updating_table:
            return
        row = self.table.currentRow()
        seg = self.segments[row] if 0 <= row < len(self.segments) else None
        self._update_preview_warning(seg)
        self._preview_timer.start()

    def preview_selected_segment(self):
        row = self.table.currentRow()
        if not (0 <= row < len(self.segments)):
            self._update_preview_warning(None)
            self.preview_info_label.setText("Pilih baris segmen untuk preview")
            return
        self._start_preview_for_segment(self.segments[row])

    def _start_preview_for_segment(self, seg: TimestampSegment):
        self._update_preview_warning(seg)
        self.thumb_start_title.setText(f"Start ({seg.start})")
        self.thumb_end_title.setText(f"End ({seg.end})")

        s_sec = seg.start_seconds
        e_sec = seg.end_seconds
        if s_sec is None or e_sec is None or e_sec <= s_sec:
            self.preview_info_label.setText(f"{seg.file_stem}: timestamp tidak valid")
            return
        if not self.video_path or not os.path.isfile(self.video_path):
            self.preview_info_label.setText("Pilih video input untuk preview frame")
            self.thumb_start_label.setPixmap(QPixmap())
            self.thumb_start_label.setText("Video belum dipilih")
            self.thumb_end_label.setPixmap(QPixmap())
            self.thumb_end_label.setText("Video belum dipilih")
            return

        self._thumb_request_id += 1
        req_id = self._thumb_request_id
        self.preview_info_label.setText(f"Memuat preview {seg.file_stem}...")

        if self._thumb_stop_event is not None:
            self._thumb_stop_event.set()
        if self._thumb_thread is not None:
            old_thread = self._thumb_thread
            old_worker = self._thumb_worker
            if old_thread.isRunning():
                entry = (old_thread, old_worker)
                self._retired_thumb_threads.append(entry)
                old_thread.finished.connect(lambda e=entry: self._on_retired_thread_finished(e))
                old_thread.quit()
            else:
                old_thread.deleteLater()
                if old_worker is not None:
                    old_worker.deleteLater()
            self._thumb_thread = None
            self._thumb_worker = None

        stop_ev = threading.Event()
        self._thumb_stop_event = stop_ev
        thread = QThread()
        worker = ThumbnailWorker(
            request_id=req_id,
            video_path=self.video_path,
            start_sec=s_sec,
            end_sec=e_sec,
            cache_dir=self._thumb_cache_dir,
            stop_event=stop_ev,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._on_thumbnail_ready)
        worker.finished.connect(thread.quit)
        thread.finished.connect(lambda t=thread, w=worker: self._cleanup_thumb_thread(t, w))
        self._thumb_thread = thread
        self._thumb_worker = worker
        thread.start()

    def _on_retired_thread_finished(self, entry: tuple[QThread, ThumbnailWorker | None]):
        if entry in self._retired_thumb_threads:
            self._retired_thumb_threads.remove(entry)
        thread, worker = entry
        thread.deleteLater()
        if worker is not None:
            worker.deleteLater()

    def _cleanup_thumb_thread(self, thread: QThread, worker: ThumbnailWorker):
        if self._thumb_thread is thread:
            self._thumb_thread = None
            self._thumb_worker = None
            thread.deleteLater()
            worker.deleteLater()

    def _on_thumbnail_ready(self, request_id: int, start_jpg: str, end_jpg: str, note: str):
        if request_id != self._thumb_request_id:
            return
        self._set_thumb_pixmap(self.thumb_start_label, start_jpg, "Gagal memuat Start")
        self._set_thumb_pixmap(self.thumb_end_label, end_jpg, "Gagal memuat End")
        if note:
            self.preview_info_label.setText(note)
        else:
            row = self.table.currentRow()
            stem = self.segments[row].file_stem if 0 <= row < len(self.segments) else ""
            self.preview_info_label.setText(f"Preview {stem}" if stem else "Preview siap")

    def _set_thumb_pixmap(self, label: QLabel, jpg_path: str, fallback_text: str):
        if jpg_path and os.path.isfile(jpg_path):
            pix = QPixmap(jpg_path)
            if not pix.isNull():
                label.setPixmap(pix.scaled(label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
                return
        label.setPixmap(QPixmap())
        label.setText(fallback_text)

    def set_script_text(self, text: str, auto_extract: bool = True, source_format: str = ""):
        self.raw_script_edit.blockSignals(True)
        self.raw_script_edit.setPlainText(text or "")
        self.raw_script_edit.blockSignals(False)
        self.script_stats.setText(f"{len(text or ''):,} karakter")
        if source_format:
            self.detected_format = source_format
            self.format_badge.setText(f"Format: {source_format}")
        if auto_extract and str(text or "").strip():
            self.extract_from_current_script(source_format=source_format)

    def get_script_text(self) -> str:
        return self.raw_script_edit.toPlainText()

    def load_segments(
        self,
        segments: list[TimestampSegment],
        outro_text: str = "",
        include_visual_gaps: bool | None = None,
        detected_format: str = "MANIFEST",
    ):
        if include_visual_gaps is not None:
            self.include_gaps_chk.blockSignals(True)
            self.include_gaps_chk.setChecked(bool(include_visual_gaps))
            self.include_gaps_chk.blockSignals(False)
        self.segments = list(segments)
        self.outro_text = outro_text or ""
        self.detected_format = detected_format
        self.format_badge.setText(f"Format: {detected_format}")
        self.revalidate()

    def _on_raw_script_edited(self):
        txt = self.raw_script_edit.toPlainText()
        self.script_stats.setText(f"{len(txt):,} karakter")
        self.script_text_changed.emit(txt)

    def _on_include_gaps_toggled(self, _checked: bool):
        if self.raw_script_edit.toPlainText().strip():
            self.extract_from_current_script()

    def extract_from_current_script(self, _checked=False, source_format: str = ""):
        raw = self.raw_script_edit.toPlainText()
        if not raw.strip():
            QMessageBox.information(
                self, "Skrip Kosong", "Tempel skrip/timestamp terlebih dahulu atau pilih file dari 01_INPUT\\skrip."
            )
            return
        if self.segments:
            self._push_undo()
        ext_res = extract_timestamps_auto(
            raw_text=raw,
            source_format=source_format,
            existing_segments=None,
            include_visual_gaps=self.include_gaps_chk.isChecked(),
        )
        self.segments = ext_res.segments
        self.outro_text = ext_res.outro_text
        self.detected_format = ext_res.detected_format
        self.format_badge.setText(f"Format: {self.detected_format}")
        self.revalidate()

    def import_claude_gpt(self):
        dlg = ClaudeImportDialog(default_dir=self.default_assets_dir, parent=self)
        if dlg.exec():
            raw = dlg.editor.toPlainText().strip()
            if not raw:
                return
            existing = self.segments if dlg.merge_existing.isChecked() else None
            ext_res = extract_timestamps_auto(
                raw_text=raw,
                source_format=dlg.detected_format,
                existing_segments=existing,
                include_visual_gaps=self.include_gaps_chk.isChecked(),
            )
            if not ext_res.segments:
                QMessageBox.warning(
                    self,
                    "Tidak Ada Timestamp",
                    "Tidak ditemukan data timestamp yang dikenali dari teks/file yang dimasukkan.",
                )
                return
            if self.segments:
                self._push_undo()
            self.segments = ext_res.segments
            if ext_res.outro_text:
                self.outro_text = ext_res.outro_text
            self.detected_format = ext_res.detected_format
            self.format_badge.setText(f"Format: {self.detected_format}")
            self.revalidate()

    def run_auto_fix(self):
        if not self.segments:
            return
        self._push_undo()
        self.segments = auto_fix_segments(self.segments, video_duration_sec=self.video_duration_sec)
        self.revalidate()

    def open_bulk_editor(self):
        dlg = BulkTimestampEditDialog(format_manifest_txt(self.segments), parent=self)
        if dlg.exec():
            parsed = parse_manifest_txt(dlg.editor.toPlainText(), existing_segments=self.segments)
            if not parsed:
                QMessageBox.warning(self, "Format Kosong", "Tidak ada baris timestamp valid yang terbaca.")
                return
            self._push_undo()
            self.segments = parsed
            self.revalidate()

    def export_timestamps(self):
        if not self.segments:
            QMessageBox.information(self, "Belum Ada Data", "Ekstrak timestamp terlebih dahulu sebelum export.")
            return
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Timestamp",
            "timestamps_export.srt",
            "SubRip Subtitle (*.srt);;CSV Excel (*.csv);;JSON (*.json);;Manifest Text (*.txt)",
        )
        if not path:
            return
        ext = Path(path).suffix.lower()
        try:
            if ext == ".srt" or ("srt" in selected_filter.lower() and not ext):
                write_text_atomic(path, export_segments_srt(self.segments), encoding="utf-8")
            elif ext == ".csv" or ("csv" in selected_filter.lower() and not ext):
                write_text_atomic(path, export_segments_csv(self.segments), encoding="utf-8-sig")
            elif ext == ".json" or ("json" in selected_filter.lower() and not ext):
                payload = [s.to_dict() for s in self.segments]
                write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            else:
                write_text_atomic(path, format_manifest_txt(self.segments), encoding="utf-8")
            QMessageBox.information(self, "Export Berhasil", f"Timestamp diekspor ke:\n{path}")
        except Exception as exc:
            msg = log_exception("TimestampTab.export_timestamps", exc)
            QMessageBox.critical(self, "Gagal Export", f"Tidak dapat menyimpan file ke {path}:\n{msg}")

    def add_row(self):
        self._push_undo()
        next_num = max((s.part_number for s in self.segments), default=0) + 1
        self.segments.append(
            TimestampSegment(
                part_number=next_num,
                kind="narration",
                cut_mode="310",
                start="00:00:00",
                end="00:00:10",
                enabled=True,
                text="",
                editor_note="",
            )
        )
        self.revalidate()

    def delete_selected_row(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.segments):
            self._push_undo()
            self.segments.pop(row)
            self.revalidate()

    def revalidate(self):
        self.validation = validate_segments(
            self.segments,
            video_duration_sec=self.video_duration_sec,
            take_sec=self.take_sec,
            skip_sec=self.skip_sec,
        )
        self._populate_table()
        self._apply_filter()
        self._update_banner()
        row = self.table.currentRow()
        self._update_preview_warning(self.segments[row] if 0 <= row < len(self.segments) else None)
        self.segments_changed.emit(self.segments, self.validation)

    def _apply_filter(self):
        query = self.filter_input.text().strip().lower() if hasattr(self, "filter_input") else ""
        for row, seg in enumerate(self.segments):
            if not query:
                self.table.setRowHidden(row, False)
                continue
            hay = f"{seg.file_stem} {seg.start} {seg.end} {seg.editor_note} {seg.kind} {seg.cut_mode}".lower()
            self.table.setRowHidden(row, query not in hay)

    def _update_banner(self):
        res = self.validation
        self.issue_list.clear()
        if not self.segments:
            self.banner.setStyleSheet(
                f"QFrame#ValidationBanner {{ background:{PALETTE['surface']}; border:1px solid {PALETTE['border']}; border-radius:9px; padding:4px; }}"
            )
            self.banner_title.setText("BELUM ADA SEGMEN: Klik Ekstrak Otomatis, Import / Paste AI, atau drag & drop file")
            self.proceed_btn.setEnabled(False)
            self.issue_list.hide()
            return

        if res.is_valid:
            self.banner.setStyleSheet(
                f"QFrame#ValidationBanner {{ background:{PALETTE['success_bg']}; border:1px solid {PALETTE['success_border']}; border-radius:9px; padding:4px; }}"
            )
            self.banner_title.setText(f"VALID | {res.summary}")
            self.proceed_btn.setEnabled(True)
        else:
            self.banner.setStyleSheet(
                f"QFrame#ValidationBanner {{ background:{PALETTE['danger_bg']}; border:1px solid {PALETTE['danger_border']}; border-radius:9px; padding:4px; }}"
            )
            self.banner_title.setText(f"TIDAK VALID | {res.summary}")
            self.proceed_btn.setEnabled(False)

        issues = list(res.errors) + list(res.warnings)
        if issues:
            for iss in issues:
                prefix = "[ERROR]" if iss.severity == "error" else "[INFO]"
                item = QListWidgetItem(f"{prefix} {iss.message}")
                item.setData(Qt.UserRole, iss.segment_index)
                item.setForeground(QColor("#F29BA3" if iss.severity == "error" else "#E9BE72"))
                self.issue_list.addItem(item)
            self.issue_list.show()
        else:
            self.issue_list.hide()

    def _on_issue_clicked(self, item: QListWidgetItem):
        idx = item.data(Qt.UserRole)
        if isinstance(idx, int) and 0 <= idx < self.table.rowCount():
            self.table.setRowHidden(idx, False)
            self.table.selectRow(idx)
            self.table.scrollToItem(self.table.item(idx, 3))

    def _populate_table(self):
        self._updating_table = True
        mono = monospace_font(10)
        try:
            err_rows = {e.segment_index for e in self.validation.errors}
            warn_rows = {w.segment_index for w in self.validation.warnings}

            self.table.setRowCount(len(self.segments))
            for row, seg in enumerate(self.segments):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk_item.setCheckState(Qt.Checked if seg.enabled else Qt.Unchecked)
                self.table.setItem(row, 0, chk_item)

                stem_item = QTableWidgetItem(seg.file_stem)
                stem_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 1, stem_item)

                tipe_txt = "Visual/Dialog" if seg.kind == "visual_gap" else "Narasi"
                tipe_item = QTableWidgetItem(tipe_txt)
                tipe_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 2, tipe_item)

                s_item = QTableWidgetItem(seg.start)
                s_item.setFont(mono)
                self.table.setItem(row, 3, s_item)

                e_item = QTableWidgetItem(seg.end)
                e_item.setFont(mono)
                self.table.setItem(row, 4, e_item)

                dur_txt = format_seconds(seg.duration_seconds) if seg.duration_seconds > 0 else "-"
                dur_item = QTableWidgetItem(dur_txt)
                dur_item.setFont(mono)
                dur_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 5, dur_item)

                mode_cb = QComboBox()
                mode_cb.addItem("3/10", "310")
                mode_cb.addItem("UTUH", "full")
                mode_cb.setMinimumWidth(96)
                mode_cb.setStyleSheet("padding: 2px 8px; min-height: 24px;")
                mode_cb.setCurrentIndex(1 if seg.cut_mode == "full" else 0)
                mode_cb.currentIndexChanged.connect(lambda _idx, r=row, cb=mode_cb: self._on_mode_changed(r, cb))
                self.table.setCellWidget(row, 6, mode_cb)

                est = seg.estimated_clip_seconds(take_sec=self.take_sec, skip_sec=self.skip_sec)
                est_item = QTableWidgetItem(f"~{est:.1f}s" if est > 0 else "-")
                est_item.setFont(mono)
                est_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(row, 7, est_item)

                self.table.setItem(row, 8, QTableWidgetItem(seg.editor_note))

                if not seg.enabled:
                    st_txt = "Nonaktif"
                    st_color = QColor(PALETTE["text_dim"])
                elif row in err_rows:
                    st_txt = "ERROR"
                    st_color = QColor(PALETTE["danger"])
                elif row in warn_rows:
                    st_txt = "CEK"
                    st_color = QColor(PALETTE["warning"])
                else:
                    st_txt = "OK"
                    st_color = QColor(PALETTE["success"])
                st_item = QTableWidgetItem(st_txt)
                st_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                st_item.setForeground(st_color)
                self.table.setItem(row, 9, st_item)

                if seg.kind == "visual_gap":
                    bg = QColor("#221E1A")
                    for c in (0, 1, 2, 3, 4, 5, 7, 8, 9):
                        it = self.table.item(row, c)
                        if it:
                            it.setBackground(bg)
            if self.table.columnWidth(6) < 112:
                self.table.setColumnWidth(6, 112)
        finally:
            self._updating_table = False

    def _on_mode_changed(self, row: int, combo: QComboBox):
        if self._updating_table or not (0 <= row < len(self.segments)):
            return
        self._push_undo()
        self.segments[row].cut_mode = combo.currentData()
        self.revalidate()

    def _on_table_item_changed(self, item: QTableWidgetItem):
        if self._updating_table:
            return
        row = item.row()
        col = item.column()
        if not (0 <= row < len(self.segments)):
            return
        self._push_undo()
        seg = self.segments[row]
        if col == 0:
            seg.enabled = item.checkState() == Qt.Checked
        elif col == 3:
            seg.start = item.text().strip()
        elif col == 4:
            seg.end = item.text().strip()
        elif col == 8:
            seg.editor_note = item.text().strip()
        else:
            return
        self.revalidate()
