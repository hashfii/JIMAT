import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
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
from core.document_reader import FILE_DIALOG_FILTER
from core.capcut_packager import write_capcut_summary
from core.timestamp_engine import (
    TimestampSegment,
    ValidationResult,
    clean_narration,
    format_seconds,
    load_manifest,
    save_manifest,
)
from core.video_cutter import probe_video_duration
from ui.widgets.capcut_tab import CapCutTab
from ui.widgets.timestamp_tab import TimestampTab
from ui.widgets.video_tab import VideoTab
from ui.widgets.voice_tab import (
    EditDialog,
    GenerationWorker,
    Part,
    PartCard,
    VoiceTab,
    parse_plain_script,
    parse_timestamp_sections,
    split_by_word_limit,
    split_sentences,
)


class SkinBackground(QWidget):
    """Non-interactive decorative artwork layer behind the entire app page."""

    def __init__(self, pixmap=None, opacity=0.22, parent=None):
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
        self.setWindowTitle("JIMAT STUDIO — Alur Produksi Recap Video & VO")
        self.resize(1320, 900)

        self.shared_assets_dir = get_shared_assets_dir()
        self.script_path = ""
        self.video_path = ""
        self.video_duration_sec: float | None = None
        self.capcut_project_dir = str(get_default_capcut_root())
        self.decoration_path = ""
        self.segments: list[TimestampSegment] = []
        self.validation = ValidationResult(False, [], [], "Belum diekstrak.")

        self._build_ui()
        self._connect_signals()
        self.load_default_assets()

    def _build_ui(self):
        central = QWidget()
        central.setStyleSheet("background:#101317;")
        self.setCentralWidget(central)

        skin_path = APP_ROOT / "resources" / "jimat_hand_seal.png"
        self.skin_background = SkinBackground(
            QPixmap(str(skin_path)) if skin_path.exists() else QPixmap(),
            opacity=0.20,
            parent=central,
        )
        self.skin_background.setGeometry(central.rect())
        self.skin_background.lower()
        central.installEventFilter(self)

        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Header
        header = QVBoxLayout()
        header.setSpacing(2)
        title = QLabel("JIMAT STUDIO — V4 TERPADU")
        title.setObjectName("AppTitle")
        title.setAlignment(Qt.AlignCenter)
        sub = QLabel("01_INPUT → JIMAT TIMESTAMP (VALIDASI) → JIMAT 310 & JIMAT BUNSHIN → 02_OUTPUT_CAPCUT")
        sub.setObjectName("Subtitle")
        sub.setAlignment(Qt.AlignCenter)
        header.addWidget(title)
        header.addWidget(sub)
        root.addLayout(header)

        # Assets & Project Bar
        assets_bar = QFrame()
        assets_bar.setObjectName("Panel")
        abl = QVBoxLayout(assets_bar)
        abl.setSpacing(6)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("🎬 Video:"))
        self.video_combo = QComboBox()
        self.video_combo.setMinimumWidth(200)
        self.video_combo.currentIndexChanged.connect(self._on_video_selected)
        row1.addWidget(self.video_combo)

        row1.addWidget(QLabel("📄 Skrip:"))
        self.script_combo = QComboBox()
        self.script_combo.setMinimumWidth(280)
        self.script_combo.currentIndexChanged.connect(self._on_script_selected)
        row1.addWidget(self.script_combo, 1)

        refresh_btn = QPushButton("🔄 Refresh Input")
        refresh_btn.clicked.connect(lambda: self.refresh_assets(auto_load=True))
        row1.addWidget(refresh_btn)

        pick_script_btn = QPushButton("📂 Pilih Skrip")
        pick_script_btn.clicked.connect(self.choose_script)
        row1.addWidget(pick_script_btn)

        save_proj_btn = QPushButton("💾 Save Project")
        save_proj_btn.clicked.connect(lambda: self.save_project(silent=False))
        row1.addWidget(save_proj_btn)

        load_proj_btn = QPushButton("📂 Load Project")
        load_proj_btn.clicked.connect(self.load_project)
        row1.addWidget(load_proj_btn)
        abl.addLayout(row1)

        row2 = QHBoxLayout()
        self.assets_info_label = QLabel("")
        self.assets_info_label.setStyleSheet("color:#8f9aa6;")
        row2.addWidget(self.assets_info_label, 1)
        out_btn = QPushButton("📁 Folder Output CapCut")
        out_btn.clicked.connect(self.choose_output_root)
        row2.addWidget(out_btn)
        abl.addLayout(row2)
        root.addWidget(assets_bar)

        # Pipeline Stepper Bar
        stepper = QHBoxLayout()
        stepper.setSpacing(8)
        self.step_btns: list[QPushButton] = []
        step_titles = [
            "1. JIMAT TIMESTAMP",
            "2. JIMAT 310 (VIDEO)",
            "3. JIMAT BUNSHIN (VO)",
            "4. OUTPUT CAPCUT",
        ]
        for idx, st_title in enumerate(step_titles):
            btn = QPushButton(st_title)
            btn.setObjectName("StepBtn")
            btn.clicked.connect(lambda _=False, i=idx: self.tabs.setCurrentIndex(i))
            stepper.addWidget(btn, 1)
            self.step_btns.append(btn)
        root.addLayout(stepper)

        # 4-Tab Workspace
        self.tabs = QTabWidget()
        self.timestamp_tab = TimestampTab()
        self.video_tab = VideoTab()
        self.voice_tab = VoiceTab()
        self.capcut_tab = CapCutTab()

        self.tabs.addTab(self.timestamp_tab, "1. JIMAT TIMESTAMP")
        self.tabs.addTab(self.video_tab, "2. JIMAT 310 (Potong Video)")
        self.tabs.addTab(self.voice_tab, "3. JIMAT BUNSHIN (Voice Over)")
        self.tabs.addTab(self.capcut_tab, "4. OUTPUT CAPCUT")
        root.addWidget(self.tabs, 1)

        self.setStyleSheet("""
            QMainWindow { background: #101317; }
            QAbstractScrollArea, QScrollArea { background: transparent; border: none; }
            QWidget#PartScroll, QWidget#PartCards { background: #101317; }
            QWidget { color: #e9eef3; font-size: 13px; }
            QFrame#Panel, QFrame#PartCard {
                background: rgba(23,28,34,235);
                border: 1px solid #2a333d;
                border-radius: 10px;
            }
            QFrame#PartCard { border-left: 4px solid #4b82d8; }
            QLabel#AppTitle { font-size: 28px; font-weight: 900; letter-spacing: 1px; }
            QLabel#Subtitle { color: #8f9aa6; font-size: 11px; }
            QLabel#PartTitle { font-size: 17px; font-weight: 800; }
            QLabel#Timestamp, QLabel#FileLabel { color: #8f9aa6; }
            QLabel#Preview { color: #d5dce3; }
            QLabel#Status { font-weight: 800; }
            QLabel#Overview { font-size: 16px; font-weight: 800; }
            QPushButton {
                background: #242c35; border: 1px solid #35414d;
                border-radius: 8px; padding: 7px 11px;
            }
            QPushButton:hover { background: #303b47; }
            QPushButton:disabled { color: #67727e; background: #1a2027; border-color: #252d36; }
            QPushButton#StepBtn { font-weight: 700; padding: 8px; }
            QTabWidget::pane {
                border: 1px solid #2a333d;
                border-radius: 10px;
                background: rgba(16,19,23,215);
            }
            QTabBar::tab {
                background: #1b2129; color: #9aa6b2;
                border: 1px solid #2a333d; border-bottom: none;
                border-top-left-radius: 8px; border-top-right-radius: 8px;
                padding: 8px 16px; margin-right: 4px; font-weight: 700;
            }
            QTabBar::tab:selected { background: #26313d; color: #ffffff; border-color: #4b82d8; }
            QTableWidget {
                background: #0f1318; border: 1px solid #2a333d;
                gridline-color: #222a33; border-radius: 6px;
            }
            QHeaderView::section {
                background: #1a2028; color: #cfd8e3;
                border: 1px solid #2a333d; padding: 6px; font-weight: 700;
            }
            QProgressBar {
                background: #0d1014; border: 1px solid #303944;
                border-radius: 7px; height: 16px; text-align: center;
            }
            QProgressBar::chunk { background: #4b82d8; border-radius: 6px; }
            QTextEdit, QLineEdit, QSpinBox, QComboBox {
                background: #0f1318; border: 1px solid #303944;
                border-radius: 8px; padding: 6px;
            }
            QListWidget {
                background: #0f1318; border: 1px solid #2a333d; border-radius: 6px;
            }
        """)

    def eventFilter(self, obj, event):
        if obj is self.centralWidget() and event.type() == QEvent.Type.Resize:
            self.skin_background.setGeometry(obj.rect())
            self.skin_background.lower()
        return super().eventFilter(obj, event)

    def _connect_signals(self):
        self.timestamp_tab.segments_changed.connect(self._on_segments_changed)
        self.timestamp_tab.proceed_to_jimat310_requested.connect(lambda: self.tabs.setCurrentIndex(1))
        self.timestamp_tab.save_manifest_requested.connect(self.save_validated_manifest)
        self.timestamp_tab.script_text_changed.connect(self._on_script_text_edited)
        self.timestamp_tab.file_dropped.connect(self._on_file_dropped)

        self.video_tab.back_to_timestamp_requested.connect(lambda: self.tabs.setCurrentIndex(0))
        self.video_tab.videos_updated.connect(self._on_outputs_updated)
        self.video_tab.cutting_params_changed.connect(self._on_cutting_params_changed)

        self.voice_tab.sync_requested.connect(self._on_voice_sync_requested)
        self.voice_tab.vo_updated.connect(self._on_outputs_updated)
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

        # Videos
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

        # Reference WAV auto-detect if unset
        if not self.voice_tab.reference_path and audio_refs:
            self.voice_tab.set_reference(str(audio_refs[0]))

        # Scripts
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
            elif manifest_path.is_file():
                data = load_manifest(manifest_path)
                self.timestamp_tab.load_segments(
                    data.get("segments", []),
                    outro_text=data.get("outro_text", ""),
                    include_visual_gaps=data.get("include_visual_gaps", True),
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
        elif p.suffix.lower() == ".wav":
            self.voice_tab.set_reference(str(p))
        else:
            self.load_script_file(str(p), silent=False)

    def load_script_file(self, path: str, silent: bool = False):
        try:
            content, fmt = load_script_with_format(path)
        except Exception as exc:
            if not silent:
                QMessageBox.warning(self, "Gagal membaca skrip", f"Tidak bisa membaca {path}:\n{exc}")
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
            f"Input: {self.shared_assets_dir}  •  Video: {vid_name}{dur_txt}  •  Skrip: {scr_name}  •  Output: {self.capcut_project_dir}"
        )

    def _on_script_text_edited(self, text: str):
        if not self.voice_tab.script.toPlainText().strip():
            self.voice_tab.script.setPlainText(text)

    def _on_cutting_params_changed(self, take_sec: float, skip_sec: float):
        self.timestamp_tab.set_video_context(self.video_duration_sec, take_sec=take_sec, skip_sec=skip_sec)

    def _on_segments_changed(self, segments: list[TimestampSegment], validation: ValidationResult):
        self.segments = segments
        self.validation = validation
        self.video_tab.set_context(
            segments=segments,
            validation=validation,
            video_path=self.video_path,
            output_dir=self._video_out_dir(),
        )
        self.voice_tab.sync_from_segments(
            segments=segments,
            outro_text=self.timestamp_tab.outro_text,
            raw_script=self.timestamp_tab.get_script_text(),
            silent=True,
        )
        self._refresh_capcut_and_stepper()

    def _on_voice_sync_requested(self):
        self.voice_tab.sync_from_segments(
            segments=self.segments,
            outro_text=self.timestamp_tab.outro_text,
            raw_script=self.timestamp_tab.get_script_text(),
            silent=False,
        )
        self._refresh_capcut_and_stepper()

    def _on_outputs_updated(self):
        self._refresh_capcut_and_stepper()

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
        )
        self._update_stepper()

    def _update_stepper(self):
        enabled_segs = [s for s in self.segments if s.enabled]
        vid_done = sum(1 for s in enabled_segs if s.status == "SELESAI")
        vo_total = len(self.voice_tab.parts)
        vo_done = sum(1 for p in self.voice_tab.parts if p.status == "SELESAI")

        if self.validation.is_valid and enabled_segs:
            self.step_btns[0].setText(f"1. TIMESTAMP ✓ ({len(enabled_segs)})")
        else:
            self.step_btns[0].setText("1. TIMESTAMP ⚠")

        self.step_btns[1].setText(f"2. JIMAT 310 ({vid_done}/{len(enabled_segs)})")
        self.step_btns[2].setText(f"3. JIMAT BUNSHIN ({vo_done}/{vo_total})")
        self.step_btns[3].setText("4. OUTPUT CAPCUT")

    def save_validated_manifest(self):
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

    def save_project(self, silent=False):
        path, _ = QFileDialog.getSaveFileName(
            self, "Simpan Project", "jimat_studio_project.json", "Project (*.json)"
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
            },
            "reference_path": self.voice_tab.reference_path,
            "reference_transcript": self.voice_tab.transcript.toPlainText(),
            "output_dir": self.voice_tab.output_dir,
            "word_limit": self.voice_tab.word_limit.value(),
            "inference_steps": self.voice_tab.steps_spin.value(),
            "timestamp_mode": self.voice_tab.timestamp_mode.isChecked(),
            "include_outro": self.voice_tab.include_outro.isChecked(),
            "ultimate_clone": self.voice_tab.ultimate_clone.isChecked(),
            "speed_rate": float(self.voice_tab.speed_combo.currentData() or 1.0),
            "script": self.voice_tab.script.toPlainText(),
            "parts": [p.__dict__ for p in self.voice_tab.parts],
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        if not silent:
            QMessageBox.information(self, "Tersimpan", "Project JIMAT STUDIO berhasil disimpan.")

    def load_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Buka Project", "", "Project (*.json)")
        if not path:
            return
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.script_path = data.get("script_path", self.script_path)
        self.video_path = data.get("video_path", self.video_path)
        if self.video_path:
            self.video_duration_sec = probe_video_duration(self.video_path)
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
                self.video_tab.workers_spin.setValue(int(vs.get("workers", 2)))
            e_idx = self.video_tab.encoder_combo.findData(vs.get("encoder", "auto"))
            if e_idx >= 0:
                self.video_tab.encoder_combo.setCurrentIndex(e_idx)
            self.video_tab.fast_copy_full.setChecked(bool(vs.get("fast_copy_full", True)))
            self.video_tab.mute_310.setChecked(bool(vs.get("mute_310", False)))

        self.voice_tab.set_reference(data.get("reference_path", ""))
        self.voice_tab.transcript.setPlainText(data.get("reference_transcript", ""))
        self.voice_tab.set_output_dir(data.get("output_dir", self._audio_out_dir()))
        self.voice_tab.word_limit.setValue(int(data.get("word_limit", 250)))
        self.voice_tab.steps_spin.setValue(int(data.get("inference_steps", 20)))
        self.voice_tab.timestamp_mode.setChecked(bool(data.get("timestamp_mode", True)))
        self.voice_tab.include_outro.setChecked(bool(data.get("include_outro", False)))
        self.voice_tab.ultimate_clone.setChecked(bool(data.get("ultimate_clone", False)))
        speed_rate = float(data.get("speed_rate", 1.0))
        s_idx = self.voice_tab.speed_combo.findData(speed_rate)
        self.voice_tab.speed_combo.setCurrentIndex(s_idx if s_idx >= 0 else 3)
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
