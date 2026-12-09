import os
from pathlib import Path
import threading
import time

from PySide6.QtCore import Qt, QObject, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.timestamp_engine import TimestampSegment, ValidationResult
from core.video_cutter import (
    cut_segment,
    detect_available_encoders,
    find_ffmpeg,
    find_ffprobe,
    get_recommended_workers,
    resolve_video_encoder,
)


class VideoCutWorker(QObject):
    """Run parallel ffmpeg video cutting off the Qt GUI thread."""

    clip_updated = Signal(object)
    clip_progress = Signal(object, int)
    finished = Signal()
    fatal = Signal(str)

    def __init__(
        self,
        segments: list[TimestampSegment],
        video_path: str,
        output_dir: str,
        take_sec: float,
        skip_sec: float,
        crf: int,
        preset: str,
        mute_310_audio: bool,
        fast_copy_full: bool,
        workers: int,
        encoder: str,
        run_all: bool,
        single_segment: TimestampSegment | None = None,
        pause_event: threading.Event | None = None,
        stop_event: threading.Event | None = None,
    ):
        super().__init__()
        self.segments = segments
        self.video_path = video_path
        self.output_dir = output_dir
        self.take_sec = float(take_sec)
        self.skip_sec = float(skip_sec)
        self.crf = int(crf)
        self.preset = str(preset)
        self.mute_310_audio = bool(mute_310_audio)
        self.fast_copy_full = bool(fast_copy_full)
        self.workers = int(workers)
        self.encoder = str(encoder or "auto")
        self.run_all = run_all
        self.single_segment = single_segment
        self.pause_event = pause_event or threading.Event()
        self.stop_event = stop_event or threading.Event()

    def _wait_if_paused(self):
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.08)

    def _process_one(self, seg: TimestampSegment):
        if self.stop_event.is_set():
            return
        self._wait_if_paused()
        if self.stop_event.is_set():
            return
        expected = os.path.join(self.output_dir, f"{seg.file_stem}.mp4")
        if seg.status == "SELESAI" and os.path.exists(expected):
            seg.output_video = expected
            self.clip_updated.emit(seg)
            return

        seg.status = "PROSES"
        seg.error = ""
        self.clip_updated.emit(seg)
        try:
            out_path = cut_segment(
                segment=seg,
                video_path=self.video_path,
                output_dir=self.output_dir,
                take_sec=self.take_sec,
                skip_sec=self.skip_sec,
                crf=self.crf,
                preset=self.preset,
                mute_310_audio=self.mute_310_audio,
                fast_copy_full=self.fast_copy_full,
                workers=self.workers,
                encoder=self.encoder,
                pause_event=self.pause_event,
                stop_event=self.stop_event,
                progress_cb=lambda pct, s=seg: self.clip_progress.emit(s, pct),
            )
            seg.output_video = str(out_path)
            seg.status = "SELESAI"
        except InterruptedError:
            seg.status = "STOP"
        except Exception as exc:
            seg.status = "GAGAL"
            seg.error = str(exc)
        self.clip_updated.emit(seg)

    def run(self):
        try:
            os.makedirs(self.output_dir, exist_ok=True)
            if self.run_all:
                for seg in self.segments:
                    if not seg.enabled:
                        continue
                    if self.stop_event.is_set():
                        break
                    self._wait_if_paused()
                    if self.stop_event.is_set():
                        break
                    expected = os.path.join(self.output_dir, f"{seg.file_stem}.mp4")
                    if seg.status == "SELESAI" and os.path.exists(expected):
                        continue
                    self._process_one(seg)
            elif self.single_segment is not None:
                self._process_one(self.single_segment)
        except Exception as exc:
            self.fatal.emit(str(exc))
        finally:
            self.finished.emit()


class VideoTab(QWidget):
    """Tab 2: JIMAT 310 — High-speed parallel dual-mode video cutting."""

    back_to_timestamp_requested = Signal()
    videos_updated = Signal()
    cutting_params_changed = Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.segments: list[TimestampSegment] = []
        self.validation = ValidationResult(False, [], [], "Belum divalidasi.")
        self.video_path: str = ""
        self.output_dir: str = ""
        self.paused = False
        self.worker_thread: QThread | None = None
        self.worker: VideoCutWorker | None = None
        self.pause_event = threading.Event()
        self.stop_event = threading.Event()
        self._row_by_stem: dict[str, int] = {}
        self._run_started_at: float | None = None
        self._run_done_count = 0
        self._run_target_count = 0
        self._build_ui()
        self.refresh_ffmpeg_status()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        # Validation Gate Banner
        self.gate_banner = QFrame()
        self.gate_banner.setObjectName("GateBanner")
        gbl = QHBoxLayout(self.gate_banner)
        self.gate_label = QLabel("⏳ Menunggu validasi timestamp...")
        self.gate_label.setStyleSheet("font-weight:800;")
        gbl.addWidget(self.gate_label, 1)
        self.back_btn = QPushButton("↩ Kembali Perbaiki Timestamp")
        self.back_btn.clicked.connect(self.back_to_timestamp_requested.emit)
        gbl.addWidget(self.back_btn)
        root.addWidget(self.gate_banner)

        # Settings panel
        settings = QFrame()
        settings.setObjectName("Panel")
        sl = QVBoxLayout(settings)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Take (s):"))
        self.take_spin = QSpinBox()
        self.take_spin.setRange(1, 60)
        self.take_spin.setValue(3)
        self.take_spin.valueChanged.connect(self._on_params_changed)
        row1.addWidget(self.take_spin)

        row1.addWidget(QLabel("Skip (s):"))
        self.skip_spin = QSpinBox()
        self.skip_spin.setRange(0, 120)
        self.skip_spin.setValue(10)
        self.skip_spin.valueChanged.connect(self._on_params_changed)
        row1.addWidget(self.skip_spin)

        row1.addWidget(QLabel("CRF:"))
        self.crf_spin = QSpinBox()
        self.crf_spin.setRange(14, 32)
        self.crf_spin.setValue(23)
        row1.addWidget(self.crf_spin)

        row1.addWidget(QLabel("Preset:"))
        self.preset_combo = QComboBox()
        for p in ("ultrafast", "veryfast", "fast", "medium"):
            self.preset_combo.addItem(p, p)
        self.preset_combo.setCurrentText("fast")
        row1.addWidget(self.preset_combo)

        row1.addWidget(QLabel("Workers:"))
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 8)
        self.workers_spin.setValue(get_recommended_workers())
        self.workers_spin.setToolTip("Jumlah chunk paralel per klip (rekomendasi otomatis sesuai CPU).")
        row1.addWidget(self.workers_spin)

        row1.addWidget(QLabel("Encoder:"))
        self.encoder_combo = QComboBox()
        for lbl, val in [
            ("Auto (GPU/CPU)", "auto"),
            ("CPU (libx264)", "libx264"),
            ("NVIDIA NVENC", "h264_nvenc"),
            ("Intel QSV", "h264_qsv"),
            ("AMD AMF", "h264_amf"),
        ]:
            self.encoder_combo.addItem(lbl, val)
        row1.addWidget(self.encoder_combo)

        row1.addStretch()
        self.ffmpeg_badge = QLabel("ffmpeg: mengecek...")
        row1.addWidget(self.ffmpeg_badge)
        sl.addLayout(row1)

        row2 = QHBoxLayout()
        self.fast_copy_full = QCheckBox("Mode cepat (-c copy) untuk klip UTUH visual/dialog")
        self.fast_copy_full.setChecked(True)
        row2.addWidget(self.fast_copy_full)

        self.mute_310 = QCheckBox("Mute audio asli pada klip mode 3/10")
        self.mute_310.setChecked(False)
        row2.addWidget(self.mute_310)
        row2.addStretch()
        sl.addLayout(row2)
        root.addWidget(settings)

        # Overview & action bar
        overview = QFrame()
        overview.setObjectName("Panel")
        ol = QVBoxLayout(overview)
        top = QHBoxLayout()
        self.overall_label = QLabel("0 / 0 KLIP SELESAI")
        self.overall_label.setObjectName("Overview")
        top.addWidget(self.overall_label)
        top.addStretch()
        self.eta_label = QLabel("")
        self.eta_label.setStyleSheet("color:#8f9aa6;")
        top.addWidget(self.eta_label)
        self.stats_label = QLabel("SELESAI 0   •   PROSES 0   •   MENUNGGU 0   •   GAGAL 0")
        top.addWidget(self.stats_label)
        ol.addLayout(top)

        self.overall_bar = QProgressBar()
        self.overall_bar.setValue(0)
        ol.addWidget(self.overall_bar)

        btns = QHBoxLayout()
        self.cut_all_btn = QPushButton("▶ POTONG SEMUA KLIP")
        self.cut_all_btn.clicked.connect(self.cut_all)
        btns.addWidget(self.cut_all_btn)

        self.pause_btn = QPushButton("⏸ PAUSE")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self.toggle_pause)
        btns.addWidget(self.pause_btn)

        self.stop_btn = QPushButton("■ STOP")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_cutting)
        btns.addWidget(self.stop_btn)

        self.retry_btn = QPushButton("↻ RETRY FAILED")
        self.retry_btn.clicked.connect(self.retry_failed)
        btns.addWidget(self.retry_btn)

        btns.addStretch()
        self.open_folder_btn = QPushButton("📁 BUKA FOLDER VIDEO")
        self.open_folder_btn.clicked.connect(self.open_output_folder)
        btns.addWidget(self.open_folder_btn)
        ol.addLayout(btns)
        root.addWidget(overview)

        # Queue table
        queue_panel = QFrame()
        queue_panel.setObjectName("Panel")
        ql = QVBoxLayout(queue_panel)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "File Klip", "Mode", "Rentang Timestamp", "Est. Durasi", "Status", "Catatan / Output", "Aksi"
        ])
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.Stretch)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        ql.addWidget(self.table, 1)
        root.addWidget(queue_panel, 1)

    def refresh_ffmpeg_status(self) -> bool:
        ff = find_ffmpeg()
        fp = find_ffprobe()
        if ff:
            encs = detect_available_encoders()
            enc_txt = ", ".join(encs)
            if fp:
                self.ffmpeg_badge.setText(f"✓ ffmpeg & ffprobe ({enc_txt})")
                self.ffmpeg_badge.setStyleSheet("color:#6de39e; font-weight:700;")
            else:
                self.ffmpeg_badge.setText(f"⚠ ffmpeg ({enc_txt}), ffprobe tidak ada")
                self.ffmpeg_badge.setStyleSheet("color:#ffd180; font-weight:700;")
            return True
        self.ffmpeg_badge.setText("✕ ffmpeg belum terpasang di PATH")
        self.ffmpeg_badge.setStyleSheet("color:#ff7b89; font-weight:700;")
        return False

    def set_context(
        self,
        segments: list[TimestampSegment],
        validation: ValidationResult,
        video_path: str,
        output_dir: str,
    ):
        self.segments = segments
        self.validation = validation
        self.video_path = video_path
        self.output_dir = output_dir
        self._sync_existing_outputs()
        self._update_gate_banner()
        self.refresh_table()

    def _sync_existing_outputs(self):
        if not self.output_dir:
            return
        for seg in self.segments:
            if not seg.enabled:
                continue
            expected = Path(self.output_dir) / f"{seg.file_stem}.mp4"
            if expected.is_file() and expected.stat().st_size > 0:
                seg.output_video = str(expected)
                if seg.status in ("MENUNGGU", ""):
                    seg.status = "SELESAI"

    def _on_params_changed(self):
        self.cutting_params_changed.emit(float(self.take_spin.value()), float(self.skip_spin.value()))
        self.refresh_table()

    def _update_gate_banner(self):
        enabled = [s for s in self.segments if s.enabled]
        if self.validation.is_valid and enabled:
            self.gate_banner.setStyleSheet(
                "QFrame#GateBanner { background:#132a1d; border:1px solid #2b7a4b; border-radius:10px; padding:6px; }"
            )
            self.gate_label.setText(
                f"✓ Gate Timestamp Lolos — {len(enabled)} klip siap dipotong ({resolve_video_encoder(str(self.encoder_combo.currentData()))}, {self.workers_spin.value()} workers)"
            )
            self.back_btn.hide()
            if not self._is_running():
                self.cut_all_btn.setEnabled(True)
        else:
            self.gate_banner.setStyleSheet(
                "QFrame#GateBanner { background:#2e1619; border:1px solid #a83c47; border-radius:10px; padding:6px; }"
            )
            self.gate_label.setText(
                "🔒 Gate Terkunci: Timestamp belum valid atau kosong. Perbaiki di Tab 1 terlebih dahulu."
            )
            self.back_btn.show()
            self.cut_all_btn.setEnabled(False)

    def _status_display(self, seg: TimestampSegment, pct: int | None = None) -> tuple[str, str]:
        if seg.status == "PROSES" and pct is not None:
            return (f"⚙ {pct}%", "#70b5ff")
        status_map = {
            "MENUNGGU": ("○ MENUNGGU", "#9aa6b2"),
            "PROSES": ("⚙ PROSES", "#70b5ff"),
            "SELESAI": ("✓ SELESAI", "#6de39e"),
            "GAGAL": ("✕ GAGAL", "#ff7b89"),
            "STOP": ("■ STOP", "#ffd180"),
        }
        return status_map.get(seg.status, (seg.status, "#e9eef3"))

    def refresh_table(self):
        enabled = [s for s in self.segments if s.enabled]
        take = float(self.take_spin.value())
        skip = float(self.skip_spin.value())
        self._row_by_stem.clear()

        self.table.setRowCount(len(enabled))
        for row, seg in enumerate(enabled):
            self._row_by_stem[seg.file_stem] = row

            name_item = QTableWidgetItem(f"{seg.file_stem}.mp4")
            name_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 0, name_item)

            mode_txt = "UTUH (Visual)" if seg.cut_mode == "full" else f"3/10 ({take:.0f}/{skip:.0f})"
            mode_item = QTableWidgetItem(mode_txt)
            mode_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 1, mode_item)

            ts_item = QTableWidgetItem(f"{seg.start} → {seg.end}")
            ts_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 2, ts_item)

            est = seg.estimated_clip_seconds(take_sec=take, skip_sec=skip)
            est_item = QTableWidgetItem(f"~{est:.1f}s")
            est_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 3, est_item)

            st_lbl, st_col = self._status_display(seg)
            st_item = QTableWidgetItem(st_lbl)
            st_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            st_item.setForeground(QColor(st_col))
            self.table.setItem(row, 4, st_item)

            detail = seg.error if seg.status == "GAGAL" and seg.error else (seg.output_video or seg.editor_note or "-")
            det_item = QTableWidgetItem(detail)
            det_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 5, det_item)

            act_widget = QWidget()
            al = QHBoxLayout(act_widget)
            al.setContentsMargins(4, 2, 4, 2)
            al.setSpacing(4)
            cut_btn = QPushButton("▶")
            cut_btn.setToolTip("Potong klip ini")
            cut_btn.clicked.connect(lambda _=False, s=seg: self.cut_one(s))
            al.addWidget(cut_btn)
            open_btn = QPushButton("🎬")
            open_btn.setToolTip("Putar file klip")
            open_btn.clicked.connect(lambda _=False, s=seg: self.open_clip(s))
            al.addWidget(open_btn)
            self.table.setCellWidget(row, 6, act_widget)

            if seg.kind == "visual_gap":
                bg = QColor("#18222e")
                for c in range(6):
                    it = self.table.item(row, c)
                    if it:
                        it.setBackground(bg)

        self._update_overview(enabled)

    def _update_single_row(self, seg: TimestampSegment, pct: int | None = None):
        row = self._row_by_stem.get(seg.file_stem)
        if row is None or row >= self.table.rowCount():
            self.refresh_table()
            return
        st_lbl, st_col = self._status_display(seg, pct=pct)
        st_item = self.table.item(row, 4)
        if st_item:
            st_item.setText(st_lbl)
            st_item.setForeground(QColor(st_col))
        det_item = self.table.item(row, 5)
        if det_item:
            detail = seg.error if seg.status == "GAGAL" and seg.error else (seg.output_video or seg.editor_note or "-")
            det_item.setText(detail)
        self._update_overview()

    def _update_overview(self, enabled: list[TimestampSegment] | None = None):
        if enabled is None:
            enabled = [s for s in self.segments if s.enabled]
        total = len(enabled)
        done = sum(s.status == "SELESAI" for s in enabled)
        proc = sum(s.status == "PROSES" for s in enabled)
        wait = sum(s.status == "MENUNGGU" for s in enabled)
        fail = sum(s.status == "GAGAL" for s in enabled)
        pct = int(done / total * 100) if total else 0
        self.overall_label.setText(f"{done} / {total} KLIP SELESAI")
        self.overall_bar.setValue(pct)
        self.stats_label.setText(f"SELESAI {done}   •   PROSES {proc}   •   MENUNGGU {wait}   •   GAGAL {fail}")

        if self._run_started_at and self._is_running() and self._run_done_count > 0:
            elapsed = time.time() - self._run_started_at
            avg = elapsed / self._run_done_count
            rem = max(0, self._run_target_count - self._run_done_count) * avg
            self.eta_label.setText(f"Elapsed: {elapsed:.0f}s • ETA: ~{rem:.0f}s  | ")
        elif not self._is_running():
            self.eta_label.setText("")

    def _is_running(self) -> bool:
        return self.worker_thread is not None and self.worker_thread.isRunning()

    def _validate_before_run(self) -> bool:
        if not self.validation.is_valid:
            QMessageBox.warning(self, "Timestamp Belum Valid", "Perbaiki timestamp di Tab 1 terlebih dahulu.")
            return False
        if not self.video_path or not os.path.isfile(self.video_path):
            QMessageBox.critical(self, "Video Tidak Ditemukan", "Pilih video MP4 yang valid dari folder 01_INPUT\\video.")
            return False
        if not self.refresh_ffmpeg_status() or not find_ffmpeg():
            QMessageBox.critical(
                self,
                "ffmpeg Tidak Ditemukan",
                "ffmpeg belum ditemukan di PATH.\nInstall ffmpeg terlebih dahulu agar bisa memotong video.",
            )
            return False
        return True

    def cut_one(self, seg: TimestampSegment):
        if self._is_running():
            return
        if not self._validate_before_run():
            return
        expected = os.path.join(self.output_dir, f"{seg.file_stem}.mp4")
        if seg.status == "SELESAI" and os.path.exists(expected):
            reply = QMessageBox.question(
                self, "Potong Ulang?", f"{seg.file_stem}.mp4 sudah ada. Potong ulang?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
            seg.status = "MENUNGGU"
        self._start_worker(run_all=False, single_segment=seg)

    def cut_all(self):
        if self._is_running():
            return
        if not self._validate_before_run():
            return
        pending = [s for s in self.segments if s.enabled and s.status != "SELESAI"]
        if not [s for s in self.segments if s.enabled]:
            QMessageBox.warning(self, "Tidak Ada Klip", "Belum ada segmen aktif untuk dipotong.")
            return
        self._run_target_count = len(pending)
        self._start_worker(run_all=True)

    def _start_worker(self, run_all: bool, single_segment: TimestampSegment | None = None):
        self.paused = False
        self.pause_event.clear()
        self.stop_event.clear()
        self._run_started_at = time.time()
        self._run_done_count = 0
        if not run_all:
            self._run_target_count = 1

        self.worker_thread = QThread()
        self.worker = VideoCutWorker(
            segments=self.segments,
            video_path=self.video_path,
            output_dir=self.output_dir,
            take_sec=float(self.take_spin.value()),
            skip_sec=float(self.skip_spin.value()),
            crf=int(self.crf_spin.value()),
            preset=str(self.preset_combo.currentData() or "fast"),
            mute_310_audio=self.mute_310.isChecked(),
            fast_copy_full=self.fast_copy_full.isChecked(),
            workers=int(self.workers_spin.value()),
            encoder=str(self.encoder_combo.currentData() or "auto"),
            run_all=run_all,
            single_segment=single_segment,
            pause_event=self.pause_event,
            stop_event=self.stop_event,
        )
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.run)
        self.worker.clip_updated.connect(self._on_clip_updated)
        self.worker.clip_progress.connect(self._on_clip_progress)
        self.worker.fatal.connect(self._on_fatal)
        self.worker.finished.connect(self._on_finished)
        self.worker.finished.connect(self.worker_thread.quit)
        self.worker_thread.finished.connect(self._cleanup_worker)
        self._set_running_ui(True)
        self.worker_thread.start()

    def _set_running_ui(self, running: bool):
        self.cut_all_btn.setEnabled((not running) and self.validation.is_valid)
        self.pause_btn.setEnabled(running)
        self.stop_btn.setEnabled(running)
        self.pause_btn.setText("⏸ PAUSE")

    def _on_clip_progress(self, seg: TimestampSegment, pct: int):
        self._update_single_row(seg, pct=pct)

    def _on_clip_updated(self, seg: TimestampSegment):
        if seg.status in ("SELESAI", "GAGAL"):
            self._run_done_count += 1
        self._update_single_row(seg)
        self.videos_updated.emit()

    def _on_fatal(self, message: str):
        QMessageBox.critical(self, "Potong Video Gagal", message)

    def _on_finished(self):
        self.paused = False
        self._set_running_ui(False)
        self._update_overview()
        self.videos_updated.emit()

    def _cleanup_worker(self):
        if self.worker_thread is not None:
            self.worker_thread.deleteLater()
        if self.worker is not None:
            self.worker.deleteLater()
        self.worker_thread = None
        self.worker = None
        self.pause_event.clear()
        self.stop_event.clear()

    def toggle_pause(self):
        if not self._is_running():
            return
        self.paused = not self.paused
        if self.paused:
            self.pause_event.set()
            self.pause_btn.setText("▶ RESUME")
        else:
            self.pause_event.clear()
            self.pause_btn.setText("⏸ PAUSE")

    def stop_cutting(self):
        if not self._is_running():
            return
        self.stop_event.set()
        self.pause_event.clear()
        self.paused = False
        self.pause_btn.setText("⏸ PAUSE")

    def retry_failed(self):
        for s in self.segments:
            if s.status in ("GAGAL", "STOP"):
                s.status = "MENUNGGU"
                s.error = ""
        self.refresh_table()

    def open_clip(self, seg: TimestampSegment):
        path = seg.output_video or os.path.join(self.output_dir, f"{seg.file_stem}.mp4")
        if os.path.exists(path):
            os.startfile(path)
        else:
            QMessageBox.information(self, "Belum Ada Klip", f"{seg.file_stem}.mp4 belum dibuat.")

    def open_output_folder(self):
        if not self.output_dir:
            return
        os.makedirs(self.output_dir, exist_ok=True)
        os.startfile(self.output_dir)
