import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtGui import QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from core.asset_loader import (
    get_default_capcut_root,
    get_input_script_dir,
    get_input_voice_ref_dir,
    get_shared_assets_dir,
    list_audio_reference_files,
    list_script_files,
    list_video_files,
    load_script_with_format,
)
from core.crash_guard import log_exception, write_json_atomic
from core.document_reader import FILE_DIALOG_FILTER
from core.capcut_packager import write_capcut_summary
from core.settings_store import load_settings, save_settings
from core.timestamp_engine import (
    TimestampSegment,
    ValidationResult,
    format_seconds,
    load_manifest,
    save_manifest,
)
from core.video_cutter import probe_video_duration
from ui.motion import (
    PALETTE,
    AnimatedButton,
    AnimatedStageBar,
    build_app_stylesheet,
    fade_in_widget,
)
from ui.widgets.capcut_tab import CapCutTab
from ui.widgets.timestamp_tab import TimestampTab
from ui.widgets.video_tab import VideoTab
from ui.widgets.voice_tab import Part, VoiceTab


_DETACHED_THREADS: list = []


class SkinBackground(QWidget):
    """Non-interactive studio watermark layer behind the workspace."""

    def __init__(self, pixmap=None, opacity=0.10, parent=None):
        super().__init__(parent)
        self.pixmap = pixmap or QPixmap()
        self.opacity = float(opacity)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    def set_pixmap(self, pixmap):
        self.pixmap = pixmap
        self.update()

    def paintEvent(self, event):
        if self.pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setOpacity(self.opacity)
        scaled = self.pixmap.scaled(
            self.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
        )
        x = (self.width() - scaled.width()) // 2
        y = max(0, (self.height() - scaled.height()) // 2)
        painter.drawPixmap(x, y, scaled)
        painter.end()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("JIMAT STUDIO V4.7 | Alur Produksi Recap Video & VO")
        self.resize(1340, 910)

        self.shared_assets_dir = get_shared_assets_dir()
        self.script_path = ""
        self.video_path = ""
        self.video_duration_sec: float | None = None
        self.capcut_project_dir = str(get_default_capcut_root())
        self.decoration_path = ""
        self.current_project_file: str = ""
        self.segments: list[TimestampSegment] = []
        self.validation = ValidationResult(False, [], [], "Belum diekstrak.")
        self._capcut_refresh_timer = QTimer(self)
        self._capcut_refresh_timer.setSingleShot(True)
        self._capcut_refresh_timer.setInterval(200)
        self._capcut_refresh_timer.timeout.connect(self._refresh_capcut_and_stepper)

        self._build_ui()
        self._apply_saved_settings()
        self._setup_shortcuts()
        self._connect_signals()
        self.load_default_assets()

    def _build_ui(self):
        central = QWidget()
        central.setStyleSheet(f"background:{PALETTE['bg']};")
        self.setCentralWidget(central)

        skin_path = APP_ROOT / "resources" / "jimat_hand_seal.png"
        self.skin_background = SkinBackground(
            QPixmap(str(skin_path)) if skin_path.exists() else QPixmap(),
            opacity=0.10,
            parent=central,
        )
        self.skin_background.setGeometry(central.rect())
        self.skin_background.lower()
        central.installEventFilter(self)

        root = QVBoxLayout(central)
        root.setContentsMargins(16, 12, 16, 14)
        root.setSpacing(10)

        # Compact Editorial Studio Header
        header_row = QHBoxLayout()
        header_row.setSpacing(10)
        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        title = QLabel("JIMAT STUDIO")
        title.setObjectName("AppTitle")
        sub = QLabel("Alur Terpadu v4.7: Input Media, Validasi Timestamp, Pemotongan Dual-Mode, Voice Over, dan Paket CapCut")
        sub.setObjectName("Subtitle")
        title_box.addWidget(title)
        title_box.addWidget(sub)
        header_row.addLayout(title_box, 1)

        self.run_pipeline_btn = AnimatedButton("Jalankan Video + VO", icon_name="play", variant="primary")
        self.run_pipeline_btn.setToolTip("Potong semua klip video dan generate semua Voice Over secara bersamaan.")
        self.run_pipeline_btn.clicked.connect(self.run_full_pipeline)
        header_row.addWidget(self.run_pipeline_btn)

        refresh_btn = AnimatedButton("Refresh", icon_name="refresh", variant="ghost")
        refresh_btn.setToolTip("Pindai ulang folder 01_INPUT (F5)")
        refresh_btn.clicked.connect(lambda: self.refresh_assets(auto_load=True))
        header_row.addWidget(refresh_btn)

        pick_script_btn = AnimatedButton("Pilih Skrip", icon_name="open", variant="secondary")
        pick_script_btn.clicked.connect(self.choose_script)
        header_row.addWidget(pick_script_btn)

        save_proj_btn = AnimatedButton("Simpan Project", icon_name="save", variant="secondary")
        save_proj_btn.clicked.connect(lambda: self.save_project(silent=False))
        header_row.addWidget(save_proj_btn)

        load_proj_btn = AnimatedButton("Buka Project", icon_name="folder", variant="ghost")
        load_proj_btn.clicked.connect(self.load_project)
        header_row.addWidget(load_proj_btn)

        out_btn = AnimatedButton("Output CapCut", icon_name="export", variant="ghost")
        out_btn.clicked.connect(self.choose_output_root)
        header_row.addWidget(out_btn)
        root.addLayout(header_row)

        # Input Media Selection Strip
        assets_bar = QFrame()
        assets_bar.setObjectName("Panel")
        abl = QVBoxLayout(assets_bar)
        abl.setContentsMargins(12, 9, 12, 9)
        abl.setSpacing(5)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        v_lbl = QLabel("Video Film:")
        v_lbl.setStyleSheet(f"color:{PALETTE['text_muted']}; font-weight:600;")
        row1.addWidget(v_lbl)
        self.video_combo = QComboBox()
        self.video_combo.setMinimumWidth(220)
        self.video_combo.currentIndexChanged.connect(self._on_video_selected)
        row1.addWidget(self.video_combo, 1)

        s_lbl = QLabel("Naskah Skrip:")
        s_lbl.setStyleSheet(f"color:{PALETTE['text_muted']}; font-weight:600;")
        row1.addWidget(s_lbl)
        self.script_combo = QComboBox()
        self.script_combo.setMinimumWidth(300)
        self.script_combo.currentIndexChanged.connect(self._on_script_selected)
        row1.addWidget(self.script_combo, 2)
        abl.addLayout(row1)

        self.assets_info_label = QLabel("")
        self.assets_info_label.setStyleSheet(f"color:{PALETTE['text_dim']}; font-size:11px;")
        abl.addWidget(self.assets_info_label)
        root.addWidget(assets_bar)

        # Single Unified Animated Pipeline Stage Bar
        self.stage_bar = AnimatedStageBar([
            ("01", "Timestamp & Validasi"),
            ("02", "Potong Video (310)"),
            ("03", "Voice Over (Bunshin)"),
            ("04", "Output CapCut"),
        ])
        self.stage_bar.stage_clicked.connect(self._switch_tab)
        root.addWidget(self.stage_bar)

        # 4-Tab Workspace (native QTabBar hidden so stage_bar owns navigation without duplicate tabs)
        self.tabs = QTabWidget()
        self.tabs.tabBar().hide()
        self.timestamp_tab = TimestampTab()
        self.video_tab = VideoTab()
        self.voice_tab = VoiceTab()
        self.capcut_tab = CapCutTab()

        self.tabs.addTab(self.timestamp_tab, "01 Timestamp")
        self.tabs.addTab(self.video_tab, "02 Potong Video")
        self.tabs.addTab(self.voice_tab, "03 Voice Over")
        self.tabs.addTab(self.capcut_tab, "04 Output CapCut")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)

        self.setStyleSheet(build_app_stylesheet())

    def _switch_tab(self, idx: int):
        if 0 <= idx < self.tabs.count():
            self.tabs.setCurrentIndex(idx)

    def _on_tab_changed(self, idx: int):
        self.stage_bar.set_current_index(idx, animate=True)
        cur = self.tabs.widget(idx)
        if cur is not None:
            fade_in_widget(cur, duration_ms=140)

    def eventFilter(self, obj, event):
        if obj is self.centralWidget() and event.type() == QEvent.Type.Resize:
            self.skin_background.setGeometry(obj.rect())
            self.skin_background.lower()
        return super().eventFilter(obj, event)

    def closeEvent(self, event):
        busy_threads = []
        if self.video_tab._is_running():
            busy_threads.append("Pemotongan Video (JIMAT 310)")
        if self.voice_tab._is_generation_running():
            busy_threads.append("Generate Voice Over (JIMAT BUNSHIN)")
        if self.capcut_tab._rough_thread is not None and self.capcut_tab._rough_thread.isRunning():
            busy_threads.append("Render Rough-Cut (.MP4)")

        if busy_threads and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
            reply = QMessageBox.question(
                self,
                "Proses Masih Berjalan",
                "Masih ada proses yang sedang berjalan:\n- "
                + "\n- ".join(busy_threads)
                + "\n\nHentikan proses dan tutup aplikasi sekarang?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                event.ignore()
                return

        self._capcut_refresh_timer.stop()
        self._save_user_settings()
        dangling = []
        for tab in (self.timestamp_tab, self.video_tab, self.voice_tab, self.capcut_tab):
            if hasattr(tab, "shutdown_background_tasks"):
                res = tab.shutdown_background_tasks()
                if res:
                    dangling.extend(res)
        for t in dangling:
            if t not in _DETACHED_THREADS:
                _DETACHED_THREADS.append(t)
                t.finished.connect(lambda th=t: _DETACHED_THREADS.remove(th) if th in _DETACHED_THREADS else None)
        super().closeEvent(event)

    def _setup_shortcuts(self):
        for idx in range(4):
            sc = QShortcut(QKeySequence(f"Ctrl+{idx + 1}"), self)
            sc.activated.connect(lambda i=idx: self._switch_tab(i))
        sc_save = QShortcut(QKeySequence("Ctrl+S"), self)
        sc_save.activated.connect(self._shortcut_save)
        sc_undo = QShortcut(QKeySequence("Ctrl+Z"), self)
        sc_undo.activated.connect(self._shortcut_undo)
        sc_ref = QShortcut(QKeySequence("F5"), self)
        sc_ref.activated.connect(lambda: self.refresh_assets(auto_load=True))

    def _shortcut_save(self):
        if self.segments:
            self.save_validated_manifest()
        else:
            self.save_project(silent=False)

    def _shortcut_undo(self):
        if self.tabs.currentIndex() == 0 and not self.timestamp_tab.raw_script_edit.hasFocus():
            self.timestamp_tab.undo_last()

    def _apply_video_workers(self, workers_val: int):
        if hasattr(self.video_tab, "apply_saved_workers"):
            self.video_tab.apply_saved_workers(workers_val)
        else:
            self.video_tab._user_edited_workers = True
            self.video_tab.workers_spin.blockSignals(True)
            self.video_tab.workers_spin.setValue(workers_val)
            self.video_tab.workers_spin.blockSignals(False)

    def _restore_video_phase3_settings(self, src: dict):
        if "mirror" in src and hasattr(self.video_tab, "mirror_chk"):
            self.video_tab.mirror_chk.setChecked(bool(src["mirror"]))
        if "zoom_pct" in src and hasattr(self.video_tab, "zoom_spin"):
            self.video_tab.zoom_spin.setValue(int(src["zoom_pct"]))
        if "auto_crop_bars" in src and hasattr(self.video_tab, "auto_crop_chk"):
            self.video_tab.auto_crop_chk.setChecked(bool(src["auto_crop_bars"]))
        if "vertical_916" in src and hasattr(self.video_tab, "vertical_916_chk"):
            self.video_tab.vertical_916_chk.setChecked(bool(src["vertical_916"]))
        if "auto_reencode_short_full" in src and hasattr(self.video_tab, "reencode_short_full_chk"):
            self.video_tab.reencode_short_full_chk.setChecked(bool(src["auto_reencode_short_full"]))

    def _collect_video_phase3_settings(self) -> dict:
        out: dict = {}
        if hasattr(self.video_tab, "mirror_chk"):
            out["mirror"] = self.video_tab.mirror_chk.isChecked()
        if hasattr(self.video_tab, "zoom_spin"):
            out["zoom_pct"] = int(self.video_tab.zoom_spin.value())
        if hasattr(self.video_tab, "auto_crop_chk"):
            out["auto_crop_bars"] = self.video_tab.auto_crop_chk.isChecked()
        if hasattr(self.video_tab, "vertical_916_chk"):
            out["vertical_916"] = self.video_tab.vertical_916_chk.isChecked()
        if hasattr(self.video_tab, "reencode_short_full_chk"):
            out["auto_reencode_short_full"] = self.video_tab.reencode_short_full_chk.isChecked()
        return out

    def _restore_voice_phase2_settings(self, src: dict):
        if "clean_reference" in src and hasattr(self.voice_tab, "clean_reference_chk"):
            self.voice_tab.clean_reference_chk.setChecked(bool(src["clean_reference"]))
        if "normalize_id_text" in src and hasattr(self.voice_tab, "normalize_id_chk"):
            self.voice_tab.normalize_id_chk.setChecked(bool(src["normalize_id_text"]))
        if "cfg_value" in src and hasattr(self.voice_tab, "cfg_spin"):
            self.voice_tab.cfg_spin.setValue(float(src["cfg_value"]))
        if "seed" in src and hasattr(self.voice_tab, "seed_spin"):
            self.voice_tab.seed_spin.setValue(int(src["seed"]))
        if "tts_engine_mode" in src and hasattr(self.voice_tab, "tts_engine_combo"):
            t_idx = self.voice_tab.tts_engine_combo.findData(str(src["tts_engine_mode"]))
            if t_idx >= 0:
                self.voice_tab.tts_engine_combo.setCurrentIndex(t_idx)

    def _collect_voice_phase2_settings(self) -> dict:
        out: dict = {}
        if hasattr(self.voice_tab, "clean_reference_chk"):
            out["clean_reference"] = self.voice_tab.clean_reference_chk.isChecked()
        if hasattr(self.voice_tab, "normalize_id_chk"):
            out["normalize_id_text"] = self.voice_tab.normalize_id_chk.isChecked()
        if hasattr(self.voice_tab, "cfg_spin"):
            out["cfg_value"] = float(self.voice_tab.cfg_spin.value())
        if hasattr(self.voice_tab, "seed_spin"):
            out["seed"] = int(self.voice_tab.seed_spin.value())
        if hasattr(self.voice_tab, "tts_engine_combo"):
            out["tts_engine_mode"] = str(self.voice_tab.tts_engine_combo.currentData() or "voxcpm")
        return out

    def _apply_saved_settings(self):
        cfg = load_settings()
        if not cfg:
            return
        try:
            w = int(cfg.get("window_width", 0) or 0)
            h = int(cfg.get("window_height", 0) or 0)
            if w >= 900 and h >= 650:
                self.resize(w, h)

            if "include_visual_gaps" in cfg:
                self.timestamp_tab.include_gaps_chk.setChecked(bool(cfg["include_visual_gaps"]))

            vs = cfg.get("video", {})
            if isinstance(vs, dict):
                self.video_tab.take_spin.setValue(int(vs.get("take_sec", 3)))
                self.video_tab.skip_spin.setValue(int(vs.get("skip_sec", 10)))
                self.video_tab.crf_spin.setValue(int(vs.get("crf", 23)))
                p_idx = self.video_tab.preset_combo.findData(vs.get("preset", "fast"))
                if p_idx >= 0:
                    self.video_tab.preset_combo.setCurrentIndex(p_idx)
                e_idx = self.video_tab.encoder_combo.findData(vs.get("encoder", "auto"))
                if e_idx >= 0:
                    self.video_tab.encoder_combo.setCurrentIndex(e_idx)
                if "workers" in vs:
                    self._apply_video_workers(int(vs["workers"]))
                if "fast_copy_full" in vs:
                    self.video_tab.fast_copy_full.setChecked(bool(vs["fast_copy_full"]))
                if "mute_310" in vs:
                    self.video_tab.mute_310.setChecked(bool(vs["mute_310"]))
                if "auto_fit_vo" in vs:
                    self.video_tab.auto_fit_vo.setChecked(bool(vs["auto_fit_vo"]))
                if "hwaccel_decode" in vs:
                    self.video_tab.hwaccel_decode_chk.setChecked(bool(vs["hwaccel_decode"]))
                if "overwrite" in vs and hasattr(self.video_tab, "overwrite_chk"):
                    self.video_tab.overwrite_chk.setChecked(bool(vs["overwrite"]))
                self._restore_video_phase3_settings(vs)

            vo = cfg.get("voice", {})
            if isinstance(vo, dict):
                ref_p = str(vo.get("reference_path", "") or "")
                if ref_p and os.path.isfile(ref_p):
                    self.voice_tab.set_reference(ref_p)
                if "word_limit" in vo:
                    self.voice_tab.word_limit.setValue(int(vo["word_limit"]))
                if "inference_steps" in vo:
                    self.voice_tab.steps_spin.setValue(int(vo["inference_steps"]))
                if "timestamp_mode" in vo:
                    self.voice_tab.timestamp_mode.setChecked(bool(vo["timestamp_mode"]))
                if "include_outro" in vo:
                    self.voice_tab.include_outro.setChecked(bool(vo["include_outro"]))
                if "ultimate_clone" in vo:
                    self.voice_tab.ultimate_clone.setChecked(bool(vo["ultimate_clone"]))
                if "normalize_lufs" in vo:
                    self.voice_tab.normalize_lufs.setChecked(bool(vo["normalize_lufs"]))
                if "trim_silence" in vo:
                    self.voice_tab.trim_silence_chk.setChecked(bool(vo["trim_silence"]))
                if "speed_rate" in vo:
                    s_idx = self.voice_tab.speed_combo.findData(float(vo["speed_rate"]))
                    if s_idx >= 0:
                        self.voice_tab.speed_combo.setCurrentIndex(s_idx)
                self._restore_voice_phase2_settings(vo)
        except Exception:
            pass

    def _save_user_settings(self):
        try:
            payload = {
                "window_width": self.width(),
                "window_height": self.height(),
                "include_visual_gaps": self.timestamp_tab.include_gaps_chk.isChecked(),
                "video": {
                    "take_sec": self.video_tab.take_spin.value(),
                    "skip_sec": self.video_tab.skip_spin.value(),
                    "crf": self.video_tab.crf_spin.value(),
                    "preset": self.video_tab.preset_combo.currentData(),
                    "workers": self.video_tab.workers_spin.value(),
                    "encoder": self.video_tab.encoder_combo.currentData(),
                    "fast_copy_full": self.video_tab.fast_copy_full.isChecked(),
                    "mute_310": self.video_tab.mute_310.isChecked(),
                    "auto_fit_vo": self.video_tab.auto_fit_vo.isChecked(),
                    "hwaccel_decode": self.video_tab.hwaccel_decode_chk.isChecked(),
                    "overwrite": (
                        self.video_tab.overwrite_chk.isChecked()
                        if hasattr(self.video_tab, "overwrite_chk")
                        else False
                    ),
                    **self._collect_video_phase3_settings(),
                },
                "voice": {
                    "reference_path": self.voice_tab.reference_path,
                    "word_limit": self.voice_tab.word_limit.value(),
                    "inference_steps": self.voice_tab.steps_spin.value(),
                    "timestamp_mode": self.voice_tab.timestamp_mode.isChecked(),
                    "include_outro": self.voice_tab.include_outro.isChecked(),
                    "ultimate_clone": self.voice_tab.ultimate_clone.isChecked(),
                    "normalize_lufs": self.voice_tab.normalize_lufs.isChecked(),
                    "trim_silence": self.voice_tab.trim_silence_chk.isChecked(),
                    "speed_rate": float(self.voice_tab.speed_combo.currentData() or 1.0),
                    **self._collect_voice_phase2_settings(),
                },
            }
            save_settings(payload)
        except Exception:
            pass

    def run_full_pipeline(self):
        """Start both video cutting (GPU/CPU) and Voice Over generation concurrently."""
        if not self.video_tab._validate_before_run():
            return
        try:
            self.voice_tab.ensure_engine()
        except Exception as exc:
            QMessageBox.critical(self, "Voice Over Belum Siap", str(exc))
            return
        if not self.voice_tab.parts:
            QMessageBox.warning(self, "Part VO Kosong", "Belum ada Part narasi VO untuk dijalankan.")
            return

        if not self.video_tab._is_running():
            self.video_tab.cut_all()
        if not self.voice_tab._is_generation_running():
            self.voice_tab.generate_all()
        self._update_pipeline_button()

    def _update_pipeline_button(self):
        busy = self.video_tab._is_running() or self.voice_tab._is_generation_running()
        self.run_pipeline_btn.setEnabled(not busy and self.validation.is_valid)
        self.run_pipeline_btn.setText("Sedang Berjalan..." if busy else "Jalankan Video + VO")

    def _connect_signals(self):
        self.timestamp_tab.segments_changed.connect(self._on_segments_changed)
        self.timestamp_tab.proceed_to_jimat310_requested.connect(lambda: self._switch_tab(1))
        self.timestamp_tab.save_manifest_requested.connect(self.save_validated_manifest)
        self.timestamp_tab.script_text_changed.connect(self._on_script_text_edited)
        self.timestamp_tab.file_dropped.connect(self._on_file_dropped)

        self.video_tab.back_to_timestamp_requested.connect(lambda: self._switch_tab(0))
        self.video_tab.videos_updated.connect(self._on_outputs_updated)
        self.video_tab.cutting_params_changed.connect(self._on_cutting_params_changed)

        self.voice_tab.sync_requested.connect(self._on_voice_sync_requested)
        self.voice_tab.vo_updated.connect(self._on_outputs_updated)
        self.voice_tab.speed_changed.connect(self._on_voice_speed_changed)
        self.voice_tab.project_save_requested.connect(lambda: self.save_project(silent=True))

    def _video_out_dir(self) -> str:
        return str(Path(self.capcut_project_dir) / "01_VIDEO_CLIPS")

    def _audio_out_dir(self) -> str:
        return str(Path(self.capcut_project_dir) / "02_AUDIO_VO")

    def load_default_assets(self):
        self.refresh_assets(auto_load=True)

    def refresh_assets(self, auto_load=True):
        self.shared_assets_dir = get_shared_assets_dir()
        self.timestamp_tab.default_assets_dir = str(get_input_script_dir(self.shared_assets_dir))
        self.voice_tab.default_assets_dir = str(get_input_voice_ref_dir(self.shared_assets_dir))

        videos = list_video_files(self.shared_assets_dir)
        scripts = list_script_files(self.shared_assets_dir)
        audio_refs = list_audio_reference_files(self.shared_assets_dir)

        self.video_combo.blockSignals(True)
        self.video_combo.clear()
        for v in videos:
            self.video_combo.addItem(v.name, str(v))
        if self.video_path:
            idx = self.video_combo.findData(self.video_path)
            if idx >= 0:
                self.video_combo.setCurrentIndex(idx)
        self.video_combo.blockSignals(False)

        if videos and (not self.video_path or not os.path.isfile(self.video_path)):
            self._set_video_path(str(videos[0]))
        elif self.video_path:
            self._set_video_path(self.video_path)

        if not self.voice_tab.reference_path and audio_refs:
            self.voice_tab.set_reference(str(audio_refs[0]))

        self.script_combo.blockSignals(True)
        self.script_combo.clear()
        for s in scripts:
            self.script_combo.addItem(s.name, str(s))
        if self.script_path:
            idx = self.script_combo.findData(self.script_path)
            if idx >= 0:
                self.script_combo.setCurrentIndex(idx)
        self.script_combo.blockSignals(False)

        if auto_load:
            manifest_path = Path(self.capcut_project_dir) / "timestamps_validated.json"
            if scripts and (not self.script_path or not os.path.isfile(self.script_path)):
                self.script_path = str(scripts[0])
                idx = self.script_combo.findData(self.script_path)
                if idx >= 0:
                    self.script_combo.blockSignals(True)
                    self.script_combo.setCurrentIndex(idx)
                    self.script_combo.blockSignals(False)

            if self.script_path and os.path.isfile(self.script_path):
                try:
                    raw_text, fmt = load_script_with_format(self.script_path)
                    if manifest_path.is_file():
                        self.timestamp_tab.set_script_text(raw_text, auto_extract=False, source_format=fmt)
                        data = load_manifest(manifest_path)
                        self.timestamp_tab.load_segments(
                            data.get("segments", []),
                            outro_text=data.get("outro_text", ""),
                            include_visual_gaps=data.get("include_visual_gaps", True),
                            detected_format=fmt,
                        )
                    else:
                        self.timestamp_tab.set_script_text(raw_text, auto_extract=True, source_format=fmt)
                except Exception as exc:
                    msg = log_exception("MainWindow.refresh_assets", exc)
                    if auto_load and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
                        QMessageBox.warning(
                            self,
                            "Gagal Memuat Skrip/Manifest",
                            f"Sebagian data gagal dimuat saat refresh:\n{msg}",
                        )
            elif manifest_path.is_file():
                try:
                    data = load_manifest(manifest_path)
                    self.timestamp_tab.load_segments(
                        data.get("segments", []),
                        outro_text=data.get("outro_text", ""),
                        include_visual_gaps=data.get("include_visual_gaps", True),
                    )
                except Exception as exc:
                    msg = log_exception("MainWindow.refresh_assets.manifest", exc)
                    if auto_load and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
                        QMessageBox.warning(
                            self,
                            "Manifest Timestamp Korup",
                            f"Tidak dapat membaca {manifest_path.name}:\n{msg}",
                        )

        self._update_assets_info()

    def _set_video_path(self, path: str):
        self.video_path = path or ""
        self.video_duration_sec = probe_video_duration(self.video_path) if self.video_path else None
        self.capcut_project_dir = str(get_default_capcut_root(self.video_path))
        self.voice_tab.set_output_dir(self._audio_out_dir())
        self.timestamp_tab.set_video_context(
            self.video_duration_sec,
            take_sec=float(self.video_tab.take_spin.value()),
            skip_sec=float(self.video_tab.skip_spin.value()),
        )
        if hasattr(self.timestamp_tab, "set_video_path"):
            self.timestamp_tab.set_video_path(self.video_path)
        self.video_tab.set_context(
            segments=self.segments,
            validation=self.validation,
            video_path=self.video_path,
            output_dir=self._video_out_dir(),
            audio_dir=self._audio_out_dir(),
            vo_speed=float(self.voice_tab.speed_combo.currentData() or 1.0),
        )
        self._refresh_capcut_and_stepper()
        self._update_assets_info()

    def _on_video_selected(self, index: int):
        if index < 0:
            return
        path = self.video_combo.itemData(index)
        if path:
            self._set_video_path(path)

    def _on_script_selected(self, index: int):
        if index < 0:
            return
        path = self.script_combo.itemData(index)
        if path:
            self.load_script_file(path, silent=True)

    def choose_script(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Pilih File Skrip / Timestamp (Semua Format)",
            str(get_input_script_dir(self.shared_assets_dir)),
            FILE_DIALOG_FILTER,
        )
        if path:
            self.load_script_file(path, silent=False)
            idx = self.script_combo.findData(str(Path(path)))
            if idx >= 0:
                self.script_combo.blockSignals(True)
                self.script_combo.setCurrentIndex(idx)
                self.script_combo.blockSignals(False)

    def _on_file_dropped(self, path: str):
        p = Path(path)
        if not p.is_file():
            return
        if p.suffix.lower() in (".mp4", ".mkv", ".mov", ".avi"):
            self._set_video_path(str(p))
            if self.video_combo.findData(str(p)) < 0:
                self.video_combo.addItem(p.name, str(p))
            self.video_combo.setCurrentIndex(self.video_combo.findData(str(p)))
        elif p.suffix.lower() in (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus", ".wma"):
            self.voice_tab.set_reference(str(p))
        else:
            self.load_script_file(str(p), silent=False)

    def load_script_file(self, path: str, silent: bool = False):
        try:
            content, fmt = load_script_with_format(path)
        except Exception as exc:
            if not silent:
                QMessageBox.warning(self, "Gagal Membaca Skrip", f"Tidak bisa membaca {path}:\n{exc}")
            return
        self.script_path = str(Path(path))
        self.timestamp_tab.set_script_text(content, auto_extract=True, source_format=fmt)
        self._update_assets_info()

    def choose_output_root(self):
        path = QFileDialog.getExistingDirectory(
            self, "Pilih Folder Output CapCut", self.capcut_project_dir
        )
        if path:
            self.capcut_project_dir = path
            self.voice_tab.set_output_dir(self._audio_out_dir())
            self._on_segments_changed(self.segments, self.validation)
            self._update_assets_info()

    def _update_assets_info(self):
        vid_name = os.path.basename(self.video_path) if self.video_path else "Belum ada"
        dur_txt = f" ({format_seconds(self.video_duration_sec)})" if self.video_duration_sec else ""
        scr_name = os.path.basename(self.script_path) if self.script_path else "Belum dipilih"
        self.assets_info_label.setText(
            f"Input: {self.shared_assets_dir}  |  Video: {vid_name}{dur_txt}  |  Skrip: {scr_name}  |  Output: {self.capcut_project_dir}"
        )

    def _on_script_text_edited(self, text: str):
        if not self.voice_tab.script.toPlainText().strip():
            self.voice_tab.script.setPlainText(text)

    def _on_cutting_params_changed(self, take_sec: float, skip_sec: float):
        self.timestamp_tab.set_video_context(self.video_duration_sec, take_sec=take_sec, skip_sec=skip_sec)

    def _on_voice_speed_changed(self, speed_rate: float):
        self.video_tab.set_context(
            segments=self.segments,
            validation=self.validation,
            video_path=self.video_path,
            output_dir=self._video_out_dir(),
            audio_dir=self._audio_out_dir(),
            vo_speed=float(speed_rate),
        )
        self._refresh_capcut_and_stepper()

    def _on_segments_changed(self, segments: list[TimestampSegment], validation: ValidationResult):
        self.segments = segments
        self.validation = validation
        self.video_tab.set_context(
            segments=segments,
            validation=validation,
            video_path=self.video_path,
            output_dir=self._video_out_dir(),
            audio_dir=self._audio_out_dir(),
            vo_speed=float(self.voice_tab.speed_combo.currentData() or 1.0),
        )
        self.voice_tab.sync_from_segments(
            segments=segments,
            outro_text=self.timestamp_tab.outro_text,
            raw_script=self.timestamp_tab.get_script_text(),
            silent=True,
        )
        self._refresh_capcut_and_stepper()
        self._update_pipeline_button()

    def _on_voice_sync_requested(self):
        self.voice_tab.sync_from_segments(
            segments=self.segments,
            outro_text=self.timestamp_tab.outro_text,
            raw_script=self.timestamp_tab.get_script_text(),
            silent=False,
        )
        self._refresh_capcut_and_stepper()

    def _on_outputs_updated(self):
        self._update_stepper()
        self._update_pipeline_button()
        self._capcut_refresh_timer.start()

    def _refresh_capcut_and_stepper(self):
        self.capcut_tab.set_context(
            segments=self.segments,
            project_dir=self.capcut_project_dir,
            video_dir=self._video_out_dir(),
            audio_dir=self._audio_out_dir(),
            script_path=self.script_path,
            video_path=self.video_path,
            take_sec=float(self.video_tab.take_spin.value()),
            skip_sec=float(self.video_tab.skip_spin.value()),
            speed=float(self.voice_tab.speed_combo.currentData() or 1.0),
            encoder=str(self.video_tab.encoder_combo.currentData() or "auto"),
        )
        self._update_stepper()

    def _update_stepper(self):
        enabled_segs = [s for s in self.segments if s.enabled]
        vid_total = len(enabled_segs)
        vid_done = sum(1 for s in enabled_segs if s.status == "SELESAI")
        vo_total = len(self.voice_tab.parts)
        vo_done = sum(1 for p in self.voice_tab.parts if p.status == "SELESAI")

        if self.validation.is_valid and enabled_segs:
            self.stage_bar.set_stage_meta(0, f"Valid · {vid_total} segmen", PALETTE["success"])
        elif self.segments:
            self.stage_bar.set_stage_meta(0, f"Perlu perbaikan ({len(self.validation.errors)} error)", PALETTE["danger"])
        else:
            self.stage_bar.set_stage_meta(0, "Menunggu skrip", PALETTE["text_dim"])

        vid_col = PALETTE["success"] if (vid_total and vid_done == vid_total) else (PALETTE["accent"] if vid_done else PALETTE["text_dim"])
        self.stage_bar.set_stage_meta(1, f"{vid_done}/{vid_total} klip selesai", vid_col)

        vo_col = PALETTE["success"] if (vo_total and vo_done == vo_total) else (PALETTE["accent"] if vo_done else PALETTE["text_dim"])
        self.stage_bar.set_stage_meta(2, f"{vo_done}/{vo_total} part selesai", vo_col)

        ready_all = (vid_total > 0 and vid_done == vid_total) and (vo_total > 0 and vo_done == vo_total)
        cap_txt = "Semua siap disusun" if ready_all else "Siap dipantau"
        cap_col = PALETTE["success"] if ready_all else PALETTE["text_muted"]
        self.stage_bar.set_stage_meta(3, cap_txt, cap_col)

    def save_validated_manifest(self):
        try:
            json_path, txt_path = save_manifest(
                project_dir=self.capcut_project_dir,
                segments=self.segments,
                validation=self.validation,
                script_path=self.script_path,
                video_path=self.video_path,
                video_duration_sec=self.video_duration_sec,
                include_visual_gaps=self.timestamp_tab.include_gaps_chk.isChecked(),
                outro_text=self.timestamp_tab.outro_text,
            )
            summary_path = write_capcut_summary(
                project_dir=self.capcut_project_dir,
                segments=self.segments,
                video_dir=self._video_out_dir(),
                audio_dir=self._audio_out_dir(),
                script_path=self.script_path,
                video_path=self.video_path,
                take_sec=float(self.video_tab.take_spin.value()),
                skip_sec=float(self.video_tab.skip_spin.value()),
                speed=float(self.voice_tab.speed_combo.currentData() or 1.0),
                probe_video=False,
            )
            QMessageBox.information(
                self,
                "Timestamp Tersimpan",
                f"Manifest tersimpan:\n• {json_path}\n• {txt_path}\n• {summary_path}",
            )
        except Exception as exc:
            msg = log_exception("MainWindow.save_validated_manifest", exc)
            QMessageBox.critical(self, "Gagal Menyimpan Manifest", f"Tidak bisa menyimpan manifest:\n{msg}")

    def save_project(self, silent=False):
        if silent:
            if not self.current_project_file:
                return
            path = self.current_project_file
        else:
            default_target = self.current_project_file or "jimat_studio_project.json"
            path, _ = QFileDialog.getSaveFileName(
                self, "Simpan Project", default_target, "Project (*.json)"
            )
            if not path:
                return
        data = {
            "schema_version": 4,
            "script_path": self.script_path,
            "video_path": self.video_path,
            "capcut_project_dir": self.capcut_project_dir,
            "decoration_path": self.decoration_path,
            "include_visual_gaps": self.timestamp_tab.include_gaps_chk.isChecked(),
            "outro_text": self.timestamp_tab.outro_text,
            "raw_script": self.timestamp_tab.get_script_text(),
            "segments": [s.to_dict() for s in self.segments],
            "video_settings": {
                "take_sec": self.video_tab.take_spin.value(),
                "skip_sec": self.video_tab.skip_spin.value(),
                "crf": self.video_tab.crf_spin.value(),
                "preset": self.video_tab.preset_combo.currentData(),
                "workers": self.video_tab.workers_spin.value(),
                "encoder": self.video_tab.encoder_combo.currentData(),
                "fast_copy_full": self.video_tab.fast_copy_full.isChecked(),
                "mute_310": self.video_tab.mute_310.isChecked(),
                "auto_fit_vo": self.video_tab.auto_fit_vo.isChecked(),
                "hwaccel_decode": self.video_tab.hwaccel_decode_chk.isChecked(),
                "overwrite": (
                    self.video_tab.overwrite_chk.isChecked()
                    if hasattr(self.video_tab, "overwrite_chk")
                    else False
                ),
                **self._collect_video_phase3_settings(),
            },
            "reference_path": self.voice_tab.reference_path,
            "reference_transcript": self.voice_tab.transcript.toPlainText(),
            "output_dir": self.voice_tab.output_dir,
            "word_limit": self.voice_tab.word_limit.value(),
            "inference_steps": self.voice_tab.steps_spin.value(),
            "timestamp_mode": self.voice_tab.timestamp_mode.isChecked(),
            "include_outro": self.voice_tab.include_outro.isChecked(),
            "ultimate_clone": self.voice_tab.ultimate_clone.isChecked(),
            "normalize_lufs": self.voice_tab.normalize_lufs.isChecked(),
            "trim_silence": self.voice_tab.trim_silence_chk.isChecked(),
            "speed_rate": float(self.voice_tab.speed_combo.currentData() or 1.0),
            **self._collect_voice_phase2_settings(),
            "script": self.voice_tab.script.toPlainText(),
            "parts": [p.__dict__ for p in self.voice_tab.parts],
        }
        try:
            write_json_atomic(path, data)
            self.current_project_file = path
            if not silent:
                QMessageBox.information(self, "Tersimpan", "Project JIMAT STUDIO berhasil disimpan.")
        except Exception as exc:
            msg = log_exception("MainWindow.save_project", exc)
            if not silent:
                QMessageBox.critical(self, "Gagal Menyimpan Project", f"Tidak bisa menyimpan {path}:\n{msg}")

    def load_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Buka Project", "", "Project (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("File project tidak berbentuk JSON object.")
        except Exception as exc:
            msg = log_exception("MainWindow.load_project", exc)
            QMessageBox.critical(self, "Gagal Membuka Project", f"File project korup atau tidak terbaca:\n{msg}")
            return
        self.current_project_file = path

        self.script_path = data.get("script_path", self.script_path)
        self.video_path = data.get("video_path", self.video_path)
        if self.video_path:
            self.video_duration_sec = probe_video_duration(self.video_path)
            if hasattr(self.timestamp_tab, "set_video_path"):
                self.timestamp_tab.set_video_path(self.video_path)
        self.capcut_project_dir = data.get("capcut_project_dir", self.capcut_project_dir)

        self.decoration_path = data.get("decoration_path", "")
        if self.decoration_path and os.path.exists(self.decoration_path):
            self.skin_background.set_pixmap(QPixmap(self.decoration_path))

        vs = data.get("video_settings", {})
        if vs:
            self.video_tab.take_spin.setValue(int(vs.get("take_sec", 3)))
            self.video_tab.skip_spin.setValue(int(vs.get("skip_sec", 10)))
            self.video_tab.crf_spin.setValue(int(vs.get("crf", 23)))
            p_idx = self.video_tab.preset_combo.findData(vs.get("preset", "fast"))
            if p_idx >= 0:
                self.video_tab.preset_combo.setCurrentIndex(p_idx)
            if "workers" in vs:
                self._apply_video_workers(int(vs.get("workers", 2)))
            e_idx = self.video_tab.encoder_combo.findData(vs.get("encoder", "auto"))
            if e_idx >= 0:
                self.video_tab.encoder_combo.setCurrentIndex(e_idx)
            self.video_tab.fast_copy_full.setChecked(bool(vs.get("fast_copy_full", True)))
            self.video_tab.mute_310.setChecked(bool(vs.get("mute_310", False)))
            if "auto_fit_vo" in vs:
                self.video_tab.auto_fit_vo.setChecked(bool(vs.get("auto_fit_vo", True)))
            if "hwaccel_decode" in vs:
                self.video_tab.hwaccel_decode_chk.setChecked(bool(vs.get("hwaccel_decode", True)))
            if "overwrite" in vs and hasattr(self.video_tab, "overwrite_chk"):
                self.video_tab.overwrite_chk.setChecked(bool(vs.get("overwrite", False)))
            self._restore_video_phase3_settings(vs)

        self.voice_tab.set_reference(data.get("reference_path", ""))
        self.voice_tab.transcript.setPlainText(data.get("reference_transcript", ""))
        self.voice_tab.set_output_dir(data.get("output_dir", self._audio_out_dir()))
        self.voice_tab.word_limit.setValue(int(data.get("word_limit", 250)))
        self.voice_tab.steps_spin.setValue(int(data.get("inference_steps", 20)))
        self.voice_tab.timestamp_mode.setChecked(bool(data.get("timestamp_mode", True)))
        self.voice_tab.include_outro.setChecked(bool(data.get("include_outro", False)))
        self.voice_tab.ultimate_clone.setChecked(bool(data.get("ultimate_clone", False)))
        if "normalize_lufs" in data:
            self.voice_tab.normalize_lufs.setChecked(bool(data.get("normalize_lufs", True)))
        if "trim_silence" in data:
            self.voice_tab.trim_silence_chk.setChecked(bool(data.get("trim_silence", True)))
        speed_rate = float(data.get("speed_rate", 1.0))
        s_idx = self.voice_tab.speed_combo.findData(speed_rate)
        self.voice_tab.speed_combo.setCurrentIndex(s_idx if s_idx >= 0 else 3)
        self._restore_voice_phase2_settings(data)
        self.voice_tab.script.setPlainText(data.get("script", ""))

        loaded_parts = []
        for d in data.get("parts", []):
            p = Part(d.get("number", len(loaded_parts) + 1), d.get("text", ""), d.get("start", ""), d.get("end", ""), d.get("suffix", ""))
            p.status = d.get("status", "MENUNGGU")
            p.progress = int(d.get("progress", 0))
            p.output = d.get("output", "")
            p.error = d.get("error", "")
            loaded_parts.append(p)
        self.voice_tab.parts = loaded_parts
        self.voice_tab.refresh_cards()

        raw_script = data.get("raw_script", data.get("script", ""))
        self.timestamp_tab.set_script_text(raw_script, auto_extract=False)
        if "segments" in data:
            segs = [TimestampSegment.from_dict(item) for item in data.get("segments", [])]
            self.timestamp_tab.load_segments(
                segs,
                outro_text=data.get("outro_text", ""),
                include_visual_gaps=data.get("include_visual_gaps", True),
            )
        elif raw_script:
            self.timestamp_tab.extract_from_current_script()

        self._update_assets_info()


def main():
    app = QApplication([])
    win = MainWindow()
    win.show()
    app.exec()


if __name__ == "__main__":
    main()
