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
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.capcut_packager import _index_audio_directory
from core.crash_guard import safe_open_path
from core.timestamp_engine import TimestampSegment, ValidationResult
from core.video_cutter import (
    compute_autofit_take_skip,
    cut_segment,
    detect_encoder_profile,
    find_ffmpeg,
    find_ffprobe,
    get_recommended_workers,
)
from ui.motion import (
    PALETTE,
    AnimatedButton,
    AnimatedProgressBar,
    ErrorDetailDialog,
    monospace_font,
)


class EncoderProbeWorker(QObject):
    """Run hardware GPU/iGPU/CPU FFmpeg benchmark asynchronously off the GUI thread."""

    completed = Signal(dict)

    def __init__(self, force_refresh: bool = False):
        super().__init__()
        self.force_refresh = force_refresh

    def run(self):
        try:
            profile = detect_encoder_profile(force_refresh=self.force_refresh)
        except Exception as exc:
            profile = {
                "selected": "libx264",
                "selected_gpu": "CPU",
                "selected_tier": "CPU",
                "reason": f"Fallback CPU ({exc})",
                "available": ["libx264"],
                "benchmarks": {},
                "gpus": [],
                "recommended_workers": 2,
            }
        self.completed.emit(profile)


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
        auto_fit_vo: bool,
        audio_dir: str,
        vo_speed: float,
        hwaccel_decode: bool,
        run_all: bool,
        single_segment: TimestampSegment | None = None,
        pause_event: threading.Event | None = None,
        stop_event: threading.Event | None = None,
        overwrite: bool = False,
        video_filters: dict | None = None,
        auto_reencode_short_full: bool = True,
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
        self.auto_fit_vo = bool(auto_fit_vo)
        self.audio_dir = str(audio_dir or "")
        self.vo_speed = float(vo_speed or 1.0)
        self.hwaccel_decode = bool(hwaccel_decode)
        self.run_all = run_all
        self.single_segment = single_segment
        self.pause_event = pause_event or threading.Event()
        self.stop_event = stop_event or threading.Event()
        self.overwrite = bool(overwrite)
        self.video_filters = dict(video_filters or {})
        self.auto_reencode_short_full = bool(auto_reencode_short_full)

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
        if not self.overwrite and seg.status == "SELESAI" and os.path.exists(expected):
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
                auto_fit_vo=self.auto_fit_vo,
                audio_dir=self.audio_dir,
                vo_speed=self.vo_speed,
                hwaccel_decode=self.hwaccel_decode,
                video_filters=self.video_filters,
                auto_reencode_short_full=self.auto_reencode_short_full,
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
                    if not self.overwrite and seg.status == "SELESAI" and os.path.exists(expected):
                        continue
                    self._process_one(seg)
            elif self.single_segment is not None:
                self._process_one(self.single_segment)
        except Exception as exc:
            self.fatal.emit(str(exc))
        finally:
            self.finished.emit()


class VideoTab(QWidget):
    """Tab 2: JIMAT 310 - High-speed parallel dual-mode video cutting with auto GPU/iGPU/CPU detection."""

    back_to_timestamp_requested = Signal()
    videos_updated = Signal()
    cutting_params_changed = Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.segments: list[TimestampSegment] = []
        self.validation = ValidationResult(False, [], [], "Belum divalidasi.")
        self.video_path: str = ""
        self.output_dir: str = ""
        self.audio_dir: str = ""
        self.vo_speed: float = 1.0
        self.paused = False
        self.worker_thread: QThread | None = None
        self.worker: VideoCutWorker | None = None
        self._probe_thread: QThread | None = None
        self._probe_worker: EncoderProbeWorker | None = None
        self.encoder_profile: dict | None = None
        self._user_edited_workers = False
        self.pause_event = threading.Event()
        self.stop_event = threading.Event()
        self._row_by_stem: dict[str, int] = {}
        self._visible_segments: list[TimestampSegment] = []
        self._run_started_at: float | None = None
        self._run_done_count = 0
        self._run_target_count = 0
        self._active_clip_pct = 0
        self._build_ui()
        self.start_encoder_probe()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        # Validation Gate Banner
        self.gate_banner = QFrame()
        self.gate_banner.setObjectName("GateBanner")
        gbl = QHBoxLayout(self.gate_banner)
        gbl.setContentsMargins(12, 8, 12, 8)
        self.gate_label = QLabel("Menunggu validasi timestamp...")
        self.gate_label.setStyleSheet("font-weight:700;")
        gbl.addWidget(self.gate_label, 1)
        self.back_btn = AnimatedButton("Kembali Perbaiki Timestamp", icon_name="arrow_left", variant="secondary")
        self.back_btn.clicked.connect(self.back_to_timestamp_requested.emit)
        gbl.addWidget(self.back_btn)
        root.addWidget(self.gate_banner)

        # Settings Panel
        settings = QFrame()
        settings.setObjectName("Panel")
        sl = QVBoxLayout(settings)
        sl.setContentsMargins(12, 10, 12, 10)
        sl.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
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
        self.workers_spin.blockSignals(True)
        self.workers_spin.setValue(2)
        self.workers_spin.blockSignals(False)
        self.workers_spin.valueChanged.connect(self._on_workers_manual_change)
        self.workers_spin.setToolTip("Jumlah chunk paralel per klip (otomatis disesuaikan dengan GPU/CPU).")
        row1.addWidget(self.workers_spin)

        row1.addWidget(QLabel("Encoder:"))
        self.encoder_combo = QComboBox()
        for lbl, val in [
            ("Auto (GPU/iGPU/CPU)", "auto"),
            ("NVIDIA NVENC", "h264_nvenc"),
            ("AMD AMF (GPU/iGPU)", "h264_amf"),
            ("Intel QSV (Arc/iGPU)", "h264_qsv"),
            ("CPU (libx264)", "libx264"),
        ]:
            self.encoder_combo.addItem(lbl, val)
        self.encoder_combo.currentIndexChanged.connect(self._on_encoder_changed)
        row1.addWidget(self.encoder_combo)

        row1.addStretch()
        self.ffmpeg_badge = QLabel("Mendeteksi GPU & FFmpeg...")
        self.ffmpeg_badge.setStyleSheet(f"color:{PALETTE['text_muted']}; font-weight:600;")
        row1.addWidget(self.ffmpeg_badge)
        sl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(14)
        self.fast_copy_full = QCheckBox("Mode cepat (-c copy) untuk klip UTUH visual/dialog")
        self.fast_copy_full.setChecked(True)
        row2.addWidget(self.fast_copy_full)

        self.mute_310 = QCheckBox("Mute audio asli pada klip mode 3/10")
        self.mute_310.setChecked(False)
        row2.addWidget(self.mute_310)

        self.auto_fit_vo = QCheckBox("Auto-Fit 3/10 >= durasi VO")
        self.auto_fit_vo.setChecked(True)
        self.auto_fit_vo.setToolTip(
            "Kecilkan jeda skip secara otomatis pada Part 3/10 yang durasi videonya lebih pendek dari narasi VO."
        )
        self.auto_fit_vo.toggled.connect(lambda _v: self.refresh_table())
        row2.addWidget(self.auto_fit_vo)

        self.hwaccel_decode_chk = QCheckBox("HW Decode GPU")
        self.hwaccel_decode_chk.setChecked(True)
        self.hwaccel_decode_chk.setToolTip("Gunakan decode hardware GPU (-hwaccel d3d11va / cuda) dengan fallback CPU otomatis.")
        row2.addWidget(self.hwaccel_decode_chk)

        self.overwrite_chk = QCheckBox("Timpa klip lama (Overwrite)")
        self.overwrite_chk.setChecked(False)
        self.overwrite_chk.setToolTip(
            "Potong ulang dan timpa file klip .mp4 yang sudah ada (berguna setelah mengubah Take/Skip, Auto-Fit, atau CRF)."
        )
        row2.addWidget(self.overwrite_chk)
        row2.addStretch()
        sl.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(12)
        self.mirror_chk = QCheckBox("Mirror (Flip H)")
        self.mirror_chk.setChecked(False)
        self.mirror_chk.setToolTip("Balik gambar secara horizontal (hflip).")
        row3.addWidget(self.mirror_chk)

        row3.addWidget(QLabel("Zoom:"))
        self.zoom_spin = QSpinBox()
        self.zoom_spin.setRange(100, 115)
        self.zoom_spin.setSuffix("%")
        self.zoom_spin.setValue(100)
        self.zoom_spin.setToolTip("100% = nonaktif; 103-105% zoom tipis anti-copyright")
        row3.addWidget(self.zoom_spin)

        self.auto_crop_chk = QCheckBox("Auto-Crop Bar Hitam")
        self.auto_crop_chk.setChecked(False)
        self.auto_crop_chk.setToolTip("Deteksi dan potong bar hitam otomatis (cropdetect).")
        row3.addWidget(self.auto_crop_chk)

        self.vertical_916_chk = QCheckBox("9:16 Shorts/Reels")
        self.vertical_916_chk.setChecked(False)
        self.vertical_916_chk.setToolTip("Konversi rasio klip ke 9:16 (1080x1920) dengan latar blur.")
        row3.addWidget(self.vertical_916_chk)

        self.reencode_short_full_chk = QCheckBox("Presisi UTUH <5s")
        self.reencode_short_full_chk.setChecked(True)
        self.reencode_short_full_chk.setToolTip(
            "Otomatis re-encode klip UTUH berdurasi <5 detik agar potongan tetap presisi frame."
        )
        row3.addWidget(self.reencode_short_full_chk)
        row3.addStretch()
        sl.addLayout(row3)
        root.addWidget(settings)

        # Overview & Action Bar
        overview = QFrame()
        overview.setObjectName("Panel")
        ol = QVBoxLayout(overview)
        ol.setContentsMargins(12, 10, 12, 10)
        ol.setSpacing(8)

        top = QHBoxLayout()
        self.overall_label = QLabel("0 / 0 KLIP SELESAI")
        self.overall_label.setObjectName("Overview")
        top.addWidget(self.overall_label)
        top.addStretch()
        self.eta_label = QLabel("")
        self.eta_label.setStyleSheet(f"color:{PALETTE['text_muted']};")
        self.eta_label.setFont(monospace_font(9))
        top.addWidget(self.eta_label)
        self.stats_label = QLabel("SELESAI 0  |  PROSES 0  |  MENUNGGU 0  |  GAGAL 0")
        self.stats_label.setStyleSheet(f"color:{PALETTE['text_muted']};")
        top.addWidget(self.stats_label)
        ol.addLayout(top)

        self.overall_bar = AnimatedProgressBar()
        ol.addWidget(self.overall_bar)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.cut_all_btn = AnimatedButton("Potong Semua Klip", icon_name="play", variant="primary")
        self.cut_all_btn.clicked.connect(self.cut_all)
        btns.addWidget(self.cut_all_btn)

        self.pause_btn = AnimatedButton("Pause", icon_name="pause", variant="secondary")
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self.toggle_pause)
        btns.addWidget(self.pause_btn)

        self.stop_btn = AnimatedButton("Stop", icon_name="stop", variant="danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_cutting)
        btns.addWidget(self.stop_btn)

        self.retry_btn = AnimatedButton("Retry Gagal", icon_name="retry", variant="ghost")
        self.retry_btn.clicked.connect(self.retry_failed)
        btns.addWidget(self.retry_btn)

        btns.addStretch()
        self.open_folder_btn = AnimatedButton("Buka Folder Video", icon_name="folder", variant="secondary")
        self.open_folder_btn.clicked.connect(self.open_output_folder)
        btns.addWidget(self.open_folder_btn)
        ol.addLayout(btns)
        root.addWidget(overview)

        # Queue Table
        queue_panel = QFrame()
        queue_panel.setObjectName("Panel")
        ql = QVBoxLayout(queue_panel)
        ql.setContentsMargins(12, 10, 12, 10)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "File Klip", "Mode", "Rentang Timestamp", "Est. Durasi", "Status", "Catatan / Output", "Aksi"
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.Stretch)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)
        ql.addWidget(self.table, 1)
        root.addWidget(queue_panel, 1)

    def start_encoder_probe(self, force_refresh: bool = False):
        if not find_ffmpeg():
            self.ffmpeg_badge.setText("ffmpeg belum terpasang")
            self.ffmpeg_badge.setStyleSheet(f"color:{PALETTE['danger']}; font-weight:700;")
            return
        if self._probe_thread is not None and self._probe_thread.isRunning():
            return
        self.ffmpeg_badge.setText("Mendeteksi encoder GPU/iGPU/CPU...")
        self.ffmpeg_badge.setStyleSheet(f"color:{PALETTE['text_muted']}; font-weight:600;")

        self._probe_thread = QThread()
        self._probe_worker = EncoderProbeWorker(force_refresh=force_refresh)
        self._probe_worker.moveToThread(self._probe_thread)
        self._probe_thread.started.connect(self._probe_worker.run)
        self._probe_worker.completed.connect(self._on_encoder_probe_finished)
        self._probe_worker.completed.connect(self._probe_thread.quit)
        self._probe_thread.finished.connect(self._cleanup_probe_thread)
        self._probe_thread.start()

    def _on_encoder_probe_finished(self, profile: dict):
        self.encoder_profile = profile
        self._apply_encoder_profile(profile)
        self._update_gate_banner()

    def _cleanup_probe_thread(self):
        if self._probe_thread is not None:
            self._probe_thread.deleteLater()
        if self._probe_worker is not None:
            self._probe_worker.deleteLater()
        self._probe_thread = None
        self._probe_worker = None

    def shutdown_background_tasks(self) -> list[QThread]:
        self.stop_event.set()
        self.pause_event.clear()
        dangling: list[QThread] = []
        if self._probe_thread is not None and self._probe_thread.isRunning():
            self._probe_thread.quit()
            if not self._probe_thread.wait(1500):
                dangling.append(self._probe_thread)
        if self.worker_thread is not None and self.worker_thread.isRunning():
            self.worker_thread.quit()
            if not self.worker_thread.wait(2500):
                dangling.append(self.worker_thread)
        return dangling

    def _apply_encoder_profile(self, profile: dict):
        selected = str(profile.get("selected", "libx264"))
        reason = str(profile.get("reason", selected))
        avail = set(profile.get("available", ["libx264"]))
        benchmarks = profile.get("benchmarks", {})

        # Update combo labels cleanly without changing itemData keys
        base_names = {
            "auto": f"Auto -> {selected}",
            "h264_nvenc": "NVIDIA NVENC",
            "h264_amf": "AMD AMF",
            "h264_qsv": "Intel QSV (Arc/iGPU)",
            "libx264": "CPU (libx264)",
        }
        for i in range(self.encoder_combo.count()):
            key = str(self.encoder_combo.itemData(i))
            if key == "auto":
                fps = benchmarks.get(selected)
                fps_txt = f" (~{fps:.0f} fps)" if fps else ""
                self.encoder_combo.setItemText(i, f"Auto -> {selected}{fps_txt}")
            else:
                lbl = base_names.get(key, key)
                if key in benchmarks:
                    self.encoder_combo.setItemText(i, f"{lbl} (~{benchmarks[key]:.0f} fps)")
                elif key in avail:
                    self.encoder_combo.setItemText(i, lbl)
                else:
                    self.encoder_combo.setItemText(i, f"{lbl} (tidak tersedia)")

        self.encoder_combo.setToolTip(reason)
        if not self._user_edited_workers and str(self.encoder_combo.currentData()) == "auto":
            self.workers_spin.blockSignals(True)
            self.workers_spin.setValue(int(profile.get("recommended_workers", 2)))
            self.workers_spin.blockSignals(False)

        fp = find_ffprobe()
        if fp:
            self.ffmpeg_badge.setText(f"{selected} | {profile.get('selected_tier', 'CPU')}")
            self.ffmpeg_badge.setToolTip(f"ffmpeg & ffprobe aktif\n{reason}")
            self.ffmpeg_badge.setStyleSheet(f"color:{PALETTE['success']}; font-weight:700;")
        else:
            self.ffmpeg_badge.setText(f"{selected} (tanpa ffprobe)")
            self.ffmpeg_badge.setStyleSheet(f"color:{PALETTE['warning']}; font-weight:700;")

    def apply_saved_workers(self, val: int):
        """Apply saved worker count without letting background probe overwrite it."""
        self._user_edited_workers = True
        clamped = max(self.workers_spin.minimum(), min(self.workers_spin.maximum(), int(val)))
        self.workers_spin.blockSignals(True)
        self.workers_spin.setValue(clamped)
        self.workers_spin.blockSignals(False)
        self._update_gate_banner()

    def _on_workers_manual_change(self, _val: int):
        self._user_edited_workers = True
        self._update_gate_banner()

    def _on_encoder_changed(self, _idx: int):
        pref = str(self.encoder_combo.currentData() or "auto")
        if not self._user_edited_workers:
            eff = self._active_encoder_label()
            rec = 2 if eff in ("h264_nvenc", "h264_amf", "h264_qsv") else get_recommended_workers("libx264")
            self.workers_spin.blockSignals(True)
            self.workers_spin.setValue(rec)
            self.workers_spin.blockSignals(False)
        if pref != "auto" and self.encoder_profile:
            avail = set(self.encoder_profile.get("available", ["libx264"]))
            if pref not in avail:
                self.ffmpeg_badge.setToolTip(f"{pref} tidak tersedia di sistem ini; runtime akan fallback ke libx264.")
        self._update_gate_banner()

    def _active_encoder_label(self) -> str:
        pref = str(self.encoder_combo.currentData() or "auto")
        if pref != "auto":
            return pref
        if self.encoder_profile is not None:
            return str(self.encoder_profile.get("selected", "libx264"))
        return "auto"

    def refresh_ffmpeg_status(self) -> bool:
        ff = find_ffmpeg()
        if not ff:
            self.ffmpeg_badge.setText("ffmpeg belum terpasang di PATH")
            self.ffmpeg_badge.setStyleSheet(f"color:{PALETTE['danger']}; font-weight:700;")
            return False
        if self.encoder_profile is None:
            self.encoder_profile = detect_encoder_profile()
        self._apply_encoder_profile(self.encoder_profile)
        return True

    def set_context(
        self,
        segments: list[TimestampSegment],
        validation: ValidationResult,
        video_path: str,
        output_dir: str,
        audio_dir: str = "",
        vo_speed: float = 1.0,
    ):
        self.segments = segments
        self.validation = validation
        self.video_path = video_path
        self.output_dir = output_dir
        if audio_dir:
            self.audio_dir = audio_dir
        self.vo_speed = float(vo_speed or 1.0)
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
                f"QFrame#GateBanner {{ background:{PALETTE['success_bg']}; border:1px solid {PALETTE['success_border']}; border-radius:9px; padding:4px; }}"
            )
            enc_name = self._active_encoder_label()
            self.gate_label.setText(
                f"Gate Timestamp Lolos | {len(enabled)} klip siap dipotong ({enc_name}, {self.workers_spin.value()} workers)"
            )
            self.back_btn.hide()
            if not self._is_running():
                self.cut_all_btn.setEnabled(True)
        else:
            self.gate_banner.setStyleSheet(
                f"QFrame#GateBanner {{ background:{PALETTE['danger_bg']}; border:1px solid {PALETTE['danger_border']}; border-radius:9px; padding:4px; }}"
            )
            self.gate_label.setText(
                "Gate Terkunci: Timestamp belum valid atau kosong. Perbaiki di Tahap 01 terlebih dahulu."
            )
            self.back_btn.show()
            self.cut_all_btn.setEnabled(False)

    def _status_display(self, seg: TimestampSegment, pct: int | None = None) -> tuple[str, str]:
        if seg.status == "PROSES" and pct is not None:
            return (f"PROSES {pct}%", "#7AB6F0")
        status_map = {
            "MENUNGGU": ("MENUNGGU", PALETTE["text_muted"]),
            "PROSES": ("PROSES", "#7AB6F0"),
            "SELESAI": ("SELESAI", PALETTE["success"]),
            "GAGAL": ("GAGAL", PALETTE["danger"]),
            "STOP": ("STOP", PALETTE["warning"]),
        }
        return status_map.get(seg.status, (seg.status, PALETTE["text"]))

    def refresh_table(self):
        enabled = [s for s in self.segments if s.enabled]
        take = float(self.take_spin.value())
        skip = float(self.skip_spin.value())
        use_fit = self.auto_fit_vo.isChecked()
        audio_index = _index_audio_directory(Path(self.audio_dir)) if (use_fit and self.audio_dir) else None
        self._row_by_stem.clear()
        self._visible_segments = list(enabled)
        mono = monospace_font(10)

        self.table.setRowCount(len(enabled))
        for row, seg in enumerate(enabled):
            self._row_by_stem[seg.file_stem] = row

            name_item = QTableWidgetItem(f"{seg.file_stem}.mp4")
            name_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 0, name_item)

            eff_take, eff_skip, fitted = (take, skip, False)
            if seg.cut_mode == "full":
                mode_txt = "UTUH (Visual)"
            else:
                if use_fit:
                    eff_take, eff_skip, fitted = compute_autofit_take_skip(
                        seg,
                        take_sec=take,
                        skip_sec=skip,
                        audio_dir=self.audio_dir,
                        vo_speed=self.vo_speed,
                        audio_index=audio_index,
                    )
                if fitted:
                    mode_txt = f"3/10 ({eff_take:.0f}/{eff_skip:g} Fit)"
                else:
                    mode_txt = f"3/10 ({take:.0f}/{skip:.0f})"
            mode_item = QTableWidgetItem(mode_txt)
            mode_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            if fitted:
                mode_item.setForeground(QColor(PALETTE["warning"]))
            self.table.setItem(row, 1, mode_item)

            ts_item = QTableWidgetItem(f"{seg.start} -> {seg.end}")
            ts_item.setFont(mono)
            ts_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, 2, ts_item)

            est = seg.estimated_clip_seconds(take_sec=eff_take, skip_sec=eff_skip)
            est_item = QTableWidgetItem(f"~{est:.1f}s")
            est_item.setFont(mono)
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
            cut_btn = AnimatedButton("", icon_name="play", variant="secondary", compact=True)
            cut_btn.setToolTip("Potong klip ini")
            cut_btn.clicked.connect(lambda _=False, s=seg: self.cut_one(s))
            al.addWidget(cut_btn)
            open_btn = AnimatedButton("", icon_name="film", variant="ghost", compact=True)
            open_btn.setToolTip("Putar file klip")
            open_btn.clicked.connect(lambda _=False, s=seg: self.open_clip(s))
            al.addWidget(open_btn)
            self.table.setCellWidget(row, 6, act_widget)

            if seg.kind == "visual_gap":
                bg = QColor("#221E1A")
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
        frac = (self._active_clip_pct / 100.0) if (proc > 0 and self._active_clip_pct > 0) else 0.0
        pct = min(100, int(((done + frac) / total) * 100)) if total else 0
        self.overall_label.setText(f"{done} / {total} KLIP SELESAI")
        self.overall_bar.setValue(pct)
        self.stats_label.setText(f"SELESAI {done}  |  PROSES {proc}  |  MENUNGGU {wait}  |  GAGAL {fail}")

        if self._run_started_at and self._is_running():
            elapsed = time.time() - self._run_started_at
            if self._run_done_count > 0:
                avg = elapsed / self._run_done_count
                rem = max(0, self._run_target_count - self._run_done_count) * avg
                self.eta_label.setText(f"Elapsed: {elapsed:.0f}s | ETA: ~{rem:.0f}s  ")
            else:
                self.eta_label.setText(f"Elapsed: {elapsed:.0f}s  ")
        elif not self._is_running():
            self.eta_label.setText("")

    def _is_running(self) -> bool:
        return self.worker_thread is not None and self.worker_thread.isRunning()

    def _validate_before_run(self) -> bool:
        if not self.validation.is_valid:
            QMessageBox.warning(self, "Timestamp Belum Valid", "Perbaiki timestamp di Tahap 01 terlebih dahulu.")
            return False
        if not self.video_path or not os.path.isfile(self.video_path):
            QMessageBox.critical(self, "Video Tidak Ditemukan", "Pilih video MP4 yang valid dari folder 01_INPUT\\video.")
            return False
        if not self.refresh_ffmpeg_status() or not find_ffmpeg():
            QMessageBox.critical(
                self,
                "ffmpeg Tidak Ditemukan",
                "ffmpeg belum ditemukan. Jalankan Setup.bat untuk memasang FFmpeg otomatis.",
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
        enabled = [s for s in self.segments if s.enabled]
        if not enabled:
            QMessageBox.warning(self, "Tidak Ada Klip", "Belum ada segmen aktif untuk dipotong.")
            return
        overwrite = self.overwrite_chk.isChecked()
        if overwrite:
            self._run_target_count = len(enabled)
        else:
            pending = [s for s in enabled if s.status != "SELESAI"]
            self._run_target_count = len(pending)
        self._start_worker(run_all=True, overwrite=overwrite)

    def _start_worker(self, run_all: bool, single_segment: TimestampSegment | None = None, overwrite: bool = False):
        self.paused = False
        self.pause_event.clear()
        self.stop_event.clear()
        self._run_started_at = time.time()
        self._run_done_count = 0
        self._active_clip_pct = 0
        if not run_all:
            self._run_target_count = 1

        thread = QThread()
        video_filters = {
            "mirror": self.mirror_chk.isChecked(),
            "zoom_pct": int(self.zoom_spin.value()),
            "auto_crop_bars": self.auto_crop_chk.isChecked(),
            "vertical_916": self.vertical_916_chk.isChecked(),
        }
        worker = VideoCutWorker(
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
            auto_fit_vo=self.auto_fit_vo.isChecked(),
            audio_dir=self.audio_dir,
            vo_speed=self.vo_speed,
            hwaccel_decode=self.hwaccel_decode_chk.isChecked(),
            run_all=run_all,
            single_segment=single_segment,
            pause_event=self.pause_event,
            stop_event=self.stop_event,
            overwrite=overwrite,
            video_filters=video_filters,
            auto_reencode_short_full=self.reencode_short_full_chk.isChecked(),
        )
        self.worker_thread = thread
        self.worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.clip_updated.connect(self._on_clip_updated)
        worker.clip_progress.connect(self._on_clip_progress)
        worker.fatal.connect(self._on_fatal)
        worker.finished.connect(self._on_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(lambda t=thread, w=worker: self._cleanup_worker(t, w))
        self._set_running_ui(True)
        thread.start()

    def _set_running_ui(self, running: bool):
        self.cut_all_btn.setEnabled((not running) and self.validation.is_valid)
        self.pause_btn.setEnabled(running)
        self.stop_btn.setEnabled(running)
        self.pause_btn.setText("Pause")

    def _on_clip_progress(self, seg: TimestampSegment, pct: int):
        self._active_clip_pct = int(pct)
        self._update_single_row(seg, pct=pct)

    def _on_clip_updated(self, seg: TimestampSegment):
        if seg.status == "PROSES":
            self._active_clip_pct = 1
        elif seg.status in ("SELESAI", "GAGAL", "STOP"):
            self._active_clip_pct = 0
            if seg.status in ("SELESAI", "GAGAL"):
                self._run_done_count += 1
        self._update_single_row(seg)
        self.videos_updated.emit()

    def _on_fatal(self, message: str):
        QMessageBox.critical(self, "Potong Video Gagal", message)

    def _on_finished(self):
        self.paused = False
        self._active_clip_pct = 0
        self._set_running_ui(False)
        self._update_overview()
        self.videos_updated.emit()

    def _cleanup_worker(self, thread: QThread | None = None, worker: VideoCutWorker | None = None):
        t = thread or self.worker_thread
        w = worker or self.worker
        if t is not None:
            t.deleteLater()
        if w is not None:
            w.deleteLater()
        if thread is None or self.worker_thread is thread:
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
            self.pause_btn.setText("Resume")
        else:
            self.pause_event.clear()
            self.pause_btn.setText("Pause")

    def stop_cutting(self):
        if not self._is_running():
            return
        self.stop_event.set()
        self.pause_event.clear()
        self.paused = False
        self.pause_btn.setText("Pause")

    def retry_failed(self):
        for s in self.segments:
            if s.status in ("GAGAL", "STOP"):
                s.status = "MENUNGGU"
                s.error = ""
        self.refresh_table()

    def _on_row_double_clicked(self, row: int, _col: int):
        if not (0 <= row < len(self._visible_segments)):
            return
        seg = self._visible_segments[row]
        if seg.status == "GAGAL" and seg.error:
            dlg = ErrorDetailDialog(
                f"{seg.file_stem}.mp4 ({seg.start} -> {seg.end})",
                seg.error,
                parent=self,
            )
            dlg.exec()
            return
        out_path = seg.output_video or os.path.join(self.output_dir, f"{seg.file_stem}.mp4")
        if os.path.isfile(out_path):
            safe_open_path(out_path, self)
        else:
            info = (
                f"File      : {seg.file_stem}.mp4\n"
                f"Mode      : {seg.cut_mode}\n"
                f"Timestamp : {seg.start} -> {seg.end}\n"
                f"Catatan   : {seg.editor_note or '-'}\n"
                f"Status    : {seg.status}"
            )
            ErrorDetailDialog(f"Info Klip | {seg.file_stem}", info, parent=self).exec()

    def open_clip(self, seg: TimestampSegment):
        path = seg.output_video or os.path.join(self.output_dir, f"{seg.file_stem}.mp4")
        if os.path.isfile(path):
            safe_open_path(path, self)
        else:
            QMessageBox.information(self, "Belum Ada Klip", f"{seg.file_stem}.mp4 belum dibuat.")

    def open_output_folder(self):
        if not self.output_dir:
            return
        os.makedirs(self.output_dir, exist_ok=True)
        safe_open_path(self.output_dir, self)
