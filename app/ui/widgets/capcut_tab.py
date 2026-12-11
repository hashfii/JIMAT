import os
import threading

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.capcut_packager import (
    build_capcut_rows,
    export_master_vo_track,
    render_rough_cut_preview,
    write_capcut_csv,
    write_capcut_srt,
    write_capcut_summary,
)
from core.crash_guard import log_exception, safe_open_path
from core.timestamp_engine import TimestampSegment
from ui.motion import (
    PALETTE,
    AnimatedButton,
    AnimatedProgressBar,
    ErrorDetailDialog,
    monospace_font,
)


class MasterVOWorker(QObject):
    """Background worker to build CAPCUT_MASTER_VO.wav without freezing GUI."""

    succeeded = Signal(str, dict)
    failed = Signal(str)
    finished = Signal()

    def __init__(
        self,
        project_dir: str,
        segments: list[TimestampSegment],
        video_dir: str,
        audio_dir: str,
        take_sec: float = 3.0,
        skip_sec: float = 10.0,
        speed: float = 1.0,
    ):
        super().__init__()
        self.project_dir = project_dir
        self.segments = list(segments)
        self.video_dir = video_dir
        self.audio_dir = audio_dir
        self.take_sec = float(take_sec)
        self.skip_sec = float(skip_sec)
        self.speed = float(speed)

    def run(self):
        try:
            wav_path, stats = export_master_vo_track(
                project_dir=self.project_dir,
                segments=self.segments,
                video_dir=self.video_dir,
                audio_dir=self.audio_dir,
                take_sec=self.take_sec,
                skip_sec=self.skip_sec,
                speed=self.speed,
                probe_video=True,
            )
            self.succeeded.emit(str(wav_path), stats)
        except Exception as exc:
            log_exception("CapCutTab.MasterVOWorker", exc)
            self.failed.emit(str(exc))
        finally:
            self.finished.emit()


class RoughCutWorker(QObject):
    """Background worker to render CAPCUT_ROUGH_CUT.mp4 without blocking UI."""

    progress = Signal(int)
    succeeded = Signal(str)
    failed = Signal(str)
    finished = Signal()

    def __init__(
        self,
        project_dir: str,
        segments: list[TimestampSegment],
        video_dir: str,
        audio_dir: str,
        take_sec: float = 3.0,
        skip_sec: float = 10.0,
        speed: float = 1.0,
        encoder: str = "auto",
        stop_event: threading.Event | None = None,
    ):
        super().__init__()
        self.project_dir = project_dir
        self.segments = list(segments)
        self.video_dir = video_dir
        self.audio_dir = audio_dir
        self.take_sec = float(take_sec)
        self.skip_sec = float(skip_sec)
        self.speed = float(speed)
        self.encoder = str(encoder or "auto")
        self.stop_event = stop_event or threading.Event()

    def run(self):
        try:
            out_path = render_rough_cut_preview(
                project_dir=self.project_dir,
                segments=self.segments,
                video_dir=self.video_dir,
                audio_dir=self.audio_dir,
                take_sec=self.take_sec,
                skip_sec=self.skip_sec,
                speed=self.speed,
                encoder=self.encoder,
                stop_event=self.stop_event,
                progress_cb=lambda pct: self.progress.emit(int(pct)),
            )
            self.succeeded.emit(str(out_path))
        except InterruptedError as exc:
            self.failed.emit(str(exc) or "Render Rough-Cut dihentikan.")
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.finished.emit()


class CapCutTab(QWidget):
    """Tab 4: OUTPUT SIAP CAPCUT - Chronological Video + VO alignment & summary."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.segments: list[TimestampSegment] = []
        self.project_dir: str = ""
        self.video_dir: str = ""
        self.audio_dir: str = ""
        self.script_path: str = ""
        self.video_path: str = ""
        self.take_sec: float = 3.0
        self.skip_sec: float = 10.0
        self.speed: float = 1.0
        self.encoder: str = "auto"
        self._rough_thread: QThread | None = None
        self._rough_worker: RoughCutWorker | None = None
        self._master_thread: QThread | None = None
        self._master_worker: MasterVOWorker | None = None
        self._table_dirty: bool = False
        self._stop_event = threading.Event()
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        header = QFrame()
        header.setObjectName("Panel")
        hl = QVBoxLayout(header)
        hl.setContentsMargins(12, 10, 12, 10)
        hl.setSpacing(8)

        top = QHBoxLayout()
        self.summary_label = QLabel("Belum ada data timeline")
        self.summary_label.setObjectName("Overview")
        top.addWidget(self.summary_label, 1)

        self.path_label = QLabel("")
        self.path_label.setStyleSheet(f"color:{PALETTE['text_muted']}; font-size:11px;")
        top.addWidget(self.path_label)
        hl.addLayout(top)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        refresh_btn = AnimatedButton("Refresh", icon_name="refresh", variant="ghost")
        refresh_btn.clicked.connect(self.refresh_table)
        btns.addWidget(refresh_btn)

        gen_md_btn = AnimatedButton("Generate CAPCUT_SUMMARY.md", icon_name="file", variant="primary")
        gen_md_btn.clicked.connect(self.generate_summary_file)
        btns.addWidget(gen_md_btn)

        gen_csv_btn = AnimatedButton("Export CSV", icon_name="export", variant="secondary")
        gen_csv_btn.clicked.connect(self.generate_csv_file)
        btns.addWidget(gen_csv_btn)

        self.export_srt_btn = AnimatedButton("Export Subtitle .SRT", icon_name="table", variant="secondary")
        self.export_srt_btn.clicked.connect(self.generate_srt_file)
        btns.addWidget(self.export_srt_btn)

        btns.addStretch()

        open_vid_btn = AnimatedButton("Buka 01_VIDEO_CLIPS", icon_name="film", variant="secondary")
        open_vid_btn.clicked.connect(lambda: self._open_dir(self.video_dir))
        btns.addWidget(open_vid_btn)

        open_vo_btn = AnimatedButton("Buka 02_AUDIO_VO", icon_name="mic", variant="secondary")
        open_vo_btn.clicked.connect(lambda: self._open_dir(self.audio_dir))
        btns.addWidget(open_vo_btn)

        open_proj_btn = AnimatedButton("Buka Folder CapCut", icon_name="folder", variant="ghost")
        open_proj_btn.clicked.connect(lambda: self._open_dir(self.project_dir))
        btns.addWidget(open_proj_btn)
        hl.addLayout(btns)

        master_row = QHBoxLayout()
        master_row.setSpacing(8)
        self.export_master_vo_btn = AnimatedButton("Export Master VO (.WAV)", icon_name="mic", variant="secondary")
        self.export_master_vo_btn.setToolTip("Gabungkan seluruh part VO ke 1 file CAPCUT_MASTER_VO.wav sesuai slot video (anti-drift).")
        self.export_master_vo_btn.clicked.connect(self.generate_master_vo_file)
        master_row.addWidget(self.export_master_vo_btn)

        self.render_rough_cut_btn = AnimatedButton("Render Rough-Cut (.MP4)", icon_name="play", variant="primary")
        self.render_rough_cut_btn.setToolTip("Render preview CAPCUT_ROUGH_CUT.mp4 (klip video + Master VO + audio visual/dialog).")
        self.render_rough_cut_btn.clicked.connect(self.start_rough_cut_render)
        master_row.addWidget(self.render_rough_cut_btn)

        self.stop_render_btn = AnimatedButton("Stop Render", icon_name="stop", variant="danger")
        self.stop_render_btn.clicked.connect(self.stop_rough_cut_render)
        self.stop_render_btn.setVisible(False)
        master_row.addWidget(self.stop_render_btn)

        self.render_progress = AnimatedProgressBar()
        self.render_progress.setFixedWidth(220)
        self.render_progress.setVisible(False)
        master_row.addWidget(self.render_progress)

        self.render_status_label = QLabel("")
        self.render_status_label.setStyleSheet(f"color:{PALETTE['text_muted']}; font-size:11px;")
        master_row.addWidget(self.render_status_label, 1)
        hl.addLayout(master_row)
        root.addWidget(header)

        table_panel = QFrame()
        table_panel.setObjectName("Panel")
        tl = QVBoxLayout(table_panel)
        tl.setContentsMargins(12, 10, 12, 10)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "#", "Klip Video", "Mode", "Timestamp", "Durasi Klip", "Audio VO", "Durasi VO", "Status & Catatan"
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(7, QHeaderView.Stretch)
        tl.addWidget(self.table, 1)
        root.addWidget(table_panel, 1)

        checklist = QFrame()
        checklist.setObjectName("Panel")
        cl = QVBoxLayout(checklist)
        cl.setContentsMargins(12, 10, 12, 10)
        title = QLabel("ALUR CAPCUT -> EXPORT FINAL")
        title.setStyleSheet("font-weight:700;")
        cl.addWidget(title)
        steps_lbl = QLabel(
            "1. Drag seluruh file dari 01_VIDEO_CLIPS/ ke track Video utama CapCut (urutan Part_001, Part_002, Part_002_VISUAL sudah kronologis).\n"
            "2. Klik Export Master VO (.WAV) lalu drag CAPCUT_MASTER_VO.wav (1 file utuh anti-drift) ke track Audio — atau drag 02_AUDIO_VO/ per part.\n"
            "3. Klik Export Subtitle .SRT lalu drag CAPCUT_SUBTITLES.srt ke track Text CapCut untuk subtitle otomatis tanpa typo.\n"
            "4. (Opsional) Klik Render Rough-Cut (.MP4) untuk preview gabungan Video + Master VO + audio *_VISUAL sebelum editing final di CapCut."
        )
        steps_lbl.setWordWrap(True)
        steps_lbl.setStyleSheet(f"color:{PALETTE['text_muted']};")
        cl.addWidget(steps_lbl)
        root.addWidget(checklist)

    def showEvent(self, event):
        super().showEvent(event)
        if self._table_dirty:
            self._table_dirty = False
            self.refresh_table()

    def set_context(
        self,
        segments: list[TimestampSegment],
        project_dir: str,
        video_dir: str,
        audio_dir: str,
        script_path: str = "",
        video_path: str = "",
        take_sec: float = 3.0,
        skip_sec: float = 10.0,
        speed: float = 1.0,
        encoder: str = "auto",
    ):
        self.segments = segments
        self.project_dir = project_dir
        self.video_dir = video_dir
        self.audio_dir = audio_dir
        self.script_path = script_path
        self.video_path = video_path
        self.take_sec = float(take_sec)
        self.skip_sec = float(skip_sec)
        self.speed = float(speed)
        self.encoder = str(encoder or "auto")
        self.path_label.setText(f"Folder: {project_dir}")
        if self.isVisible():
            self._table_dirty = False
            self.refresh_table()
        else:
            self._table_dirty = True

    def refresh_table(self):
        if not self.project_dir:
            self.table.setRowCount(0)
            return

        rows = build_capcut_rows(
            segments=self.segments,
            video_dir=self.video_dir,
            audio_dir=self.audio_dir,
            take_sec=self.take_sec,
            skip_sec=self.skip_sec,
            speed=self.speed,
            probe_video=False,
        )

        total_vid = len(rows)
        ready_vid = sum(1 for r in rows if r["video_exists"])
        nar_rows = [r for r in rows if r["kind"] == "narration"]
        total_vo = len(nar_rows)
        ready_vo = sum(1 for r in nar_rows if r["vo_exists"])
        est_vid_min = sum(r["video_duration"] for r in rows) / 60.0
        est_vo_min = sum(r["vo_duration"] for r in nar_rows) / 60.0
        self.summary_label.setText(
            f"Video: {ready_vid}/{total_vid} (~{est_vid_min:.1f}m)  |  Audio VO: {ready_vo}/{total_vo} (~{est_vo_min:.1f}m)"
        )

        mono = monospace_font(10)
        self.table.setRowCount(len(rows))
        for idx, r in enumerate(rows):
            num_it = QTableWidgetItem(str(idx + 1))
            num_it.setFont(mono)
            num_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(idx, 0, num_it)

            vid_prefix = "[OK] " if r["video_exists"] else "[ ] "
            vid_it = QTableWidgetItem(vid_prefix + r["video_file"])
            vid_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(idx, 1, vid_it)

            mode_lbl = "UTUH" if r["cut_mode"] == "full" else "3/10"
            mode_it = QTableWidgetItem(mode_lbl)
            mode_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(idx, 2, mode_it)

            ts_it = QTableWidgetItem(f"{r['start']} -> {r['end']}")
            ts_it.setFont(mono)
            ts_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(idx, 3, ts_it)

            vd_prefix = "" if r["video_duration_is_actual"] else "~"
            vd_it = QTableWidgetItem(f"{vd_prefix}{r['video_duration']:.1f}s")
            vd_it.setFont(mono)
            vd_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(idx, 4, vd_it)

            if r["kind"] == "visual_gap":
                au_txt = "-"
                vo_dur_txt = "-"
            else:
                au_prefix = "[OK] " if r["vo_exists"] else "[ ] "
                au_txt = au_prefix + r["audio_display"]
                vo_p = "" if r["vo_duration_is_actual"] else "~"
                vo_dur_txt = f"{vo_p}{r['vo_duration']:.1f}s"

            au_it = QTableWidgetItem(au_txt)
            au_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(idx, 5, au_it)

            vo_it = QTableWidgetItem(vo_dur_txt)
            vo_it.setFont(mono)
            vo_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(idx, 6, vo_it)

            note_part = f" | {r['editor_note']}" if r["editor_note"] else ""
            st_it = QTableWidgetItem(f"{r['sync_status']}{note_part}")
            st_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            if "Siap" in r["sync_status"]:
                st_it.setForeground(QColor(PALETTE["success"]))
            elif "Video < VO" in r["sync_status"]:
                st_it.setForeground(QColor(PALETTE["warning"]))
            else:
                st_it.setForeground(QColor(PALETTE["text_muted"]))
            self.table.setItem(idx, 7, st_it)

            if r["kind"] == "visual_gap":
                bg = QColor("#221E1A")
                for c in range(8):
                    it = self.table.item(idx, c)
                    if it:
                        it.setBackground(bg)

    def generate_summary_file(self):
        if not self.project_dir:
            return
        try:
            summary_path = write_capcut_summary(
                project_dir=self.project_dir,
                segments=self.segments,
                video_dir=self.video_dir,
                audio_dir=self.audio_dir,
                script_path=self.script_path,
                video_path=self.video_path,
                take_sec=self.take_sec,
                skip_sec=self.skip_sec,
                speed=self.speed,
                probe_video=True,
            )
            self.refresh_table()
            QMessageBox.information(
                self,
                "Summary Tersimpan",
                f"CAPCUT_SUMMARY.md berhasil dibuat:\n{summary_path}",
            )
        except Exception as exc:
            msg = log_exception("CapCutTab.generate_summary_file", exc)
            ErrorDetailDialog("Gagal Membuat CAPCUT_SUMMARY.md", msg, parent=self).exec()

    def generate_csv_file(self):
        if not self.project_dir:
            return
        try:
            csv_path = write_capcut_csv(
                project_dir=self.project_dir,
                segments=self.segments,
                video_dir=self.video_dir,
                audio_dir=self.audio_dir,
                take_sec=self.take_sec,
                skip_sec=self.skip_sec,
                speed=self.speed,
                probe_video=True,
            )
            QMessageBox.information(
                self,
                "CSV Tersimpan",
                f"CAPCUT_SUMMARY.csv berhasil dibuat:\n{csv_path}",
            )
        except Exception as exc:
            msg = log_exception("CapCutTab.generate_csv_file", exc)
            ErrorDetailDialog("Gagal Export CSV", msg, parent=self).exec()

    def generate_srt_file(self):
        if not self.project_dir:
            return
        try:
            srt_path = write_capcut_srt(
                project_dir=self.project_dir,
                segments=self.segments,
                video_dir=self.video_dir,
                audio_dir=self.audio_dir,
                take_sec=self.take_sec,
                skip_sec=self.skip_sec,
                speed=self.speed,
                probe_video=True,
            )
            QMessageBox.information(
                self,
                "Subtitle SRT Tersimpan",
                f"CAPCUT_SUBTITLES.srt siap di-drag ke CapCut:\n{srt_path}",
            )
        except Exception as exc:
            msg = log_exception("CapCutTab.generate_srt_file", exc)
            ErrorDetailDialog("Gagal Export Subtitle .SRT", msg, parent=self).exec()

    def generate_master_vo_file(self):
        if not self.project_dir:
            return
        if (self._master_thread is not None and self._master_thread.isRunning()) or (
            self._rough_thread is not None and self._rough_thread.isRunning()
        ):
            return
        self.export_master_vo_btn.setEnabled(False)
        self.render_rough_cut_btn.setEnabled(False)
        self.render_status_label.setText("Menyusun CAPCUT_MASTER_VO.wav...")

        thread = QThread()
        worker = MasterVOWorker(
            project_dir=self.project_dir,
            segments=self.segments,
            video_dir=self.video_dir,
            audio_dir=self.audio_dir,
            take_sec=self.take_sec,
            skip_sec=self.skip_sec,
            speed=self.speed,
        )
        self._master_thread = thread
        self._master_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.succeeded.connect(self._on_master_vo_succeeded)
        worker.failed.connect(self._on_master_vo_failed)
        worker.finished.connect(thread.quit)
        thread.finished.connect(lambda t=thread, w=worker: self._cleanup_master_worker(t, w))
        thread.start()

    def _on_master_vo_succeeded(self, wav_path: str, stats: dict):
        self.export_master_vo_btn.setEnabled(True)
        self.render_rough_cut_btn.setEnabled(True)
        self.render_status_label.setText(f"Selesai: {os.path.basename(wav_path)}")
        overflow = stats.get("overflow_parts") or []
        overflow_note = f"\nPart terpotong (VO > durasi klip): {', '.join(overflow)}" if overflow else ""
        QMessageBox.information(
            self,
            "Master VO Tersimpan",
            (
                f"CAPCUT_MASTER_VO.wav siap di-drag ke CapCut:\n{wav_path}\n\n"
                f"Durasi total: {stats.get('total_duration', 0):.1f}s | "
                f"Terpasang: {len(stats.get('placed_parts', []))} | "
                f"Belum ada VO: {len(stats.get('missing_parts', []))}"
                f"{overflow_note}"
            ),
        )

    def _on_master_vo_failed(self, message: str):
        self.export_master_vo_btn.setEnabled(True)
        self.render_rough_cut_btn.setEnabled(True)
        self.render_status_label.setText("")
        ErrorDetailDialog("Gagal Export Master VO (.WAV)", message, parent=self).exec()

    def _cleanup_master_worker(self, thread: QThread | None = None, worker: MasterVOWorker | None = None):
        t = thread or self._master_thread
        w = worker or self._master_worker
        if t is not None:
            t.deleteLater()
        if w is not None:
            w.deleteLater()
        if thread is None or self._master_thread is thread:
            self._master_thread = None
            self._master_worker = None

    def _set_render_ui(self, rendering: bool, status_text: str = ""):
        self.export_master_vo_btn.setEnabled(not rendering)
        self.render_rough_cut_btn.setEnabled(not rendering)
        self.stop_render_btn.setVisible(rendering)
        self.stop_render_btn.setEnabled(rendering)
        self.render_progress.setVisible(rendering)
        if rendering:
            self.render_progress.setValue(0)
        self.render_status_label.setText(status_text)

    def start_rough_cut_render(self):
        if not self.project_dir:
            return
        if self._rough_thread is not None and self._rough_thread.isRunning():
            return
        if not [s for s in self.segments if s.enabled]:
            QMessageBox.warning(self, "Timeline Kosong", "Belum ada segmen aktif untuk di-render.")
            return

        self._stop_event.clear()
        thread = QThread()
        worker = RoughCutWorker(
            project_dir=self.project_dir,
            segments=self.segments,
            video_dir=self.video_dir,
            audio_dir=self.audio_dir,
            take_sec=self.take_sec,
            skip_sec=self.skip_sec,
            speed=self.speed,
            encoder=self.encoder,
            stop_event=self._stop_event,
        )
        self._rough_thread = thread
        self._rough_worker = worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_rough_progress)
        worker.succeeded.connect(self._on_rough_succeeded)
        worker.failed.connect(self._on_rough_failed)
        worker.finished.connect(thread.quit)
        thread.finished.connect(lambda t=thread, w=worker: self._cleanup_rough_worker(t, w))
        self._set_render_ui(True, "Merender CAPCUT_ROUGH_CUT.mp4...")
        thread.start()

    def stop_rough_cut_render(self):
        if self._rough_thread is not None and self._rough_thread.isRunning():
            self._stop_event.set()
            self.stop_render_btn.setEnabled(False)
            self.render_status_label.setText("Menghentikan render...")

    def _on_rough_progress(self, pct: int):
        self.render_progress.setValue(pct)
        self.render_status_label.setText(f"Merender Rough-Cut ({pct}%)...")

    def _on_rough_succeeded(self, out_path: str):
        self._set_render_ui(False, f"Selesai: {os.path.basename(out_path)}")
        QMessageBox.information(
            self,
            "Rough-Cut Selesai",
            f"CAPCUT_ROUGH_CUT.mp4 berhasil di-render:\n{out_path}",
        )

    def _on_rough_failed(self, message: str):
        self._set_render_ui(False, "")
        if "dihentikan" in message.lower():
            QMessageBox.information(self, "Render Dihentikan", message)
        else:
            QMessageBox.critical(self, "Render Rough-Cut Gagal", message)

    def _cleanup_rough_worker(self, thread: QThread | None = None, worker: RoughCutWorker | None = None):
        t = thread or self._rough_thread
        w = worker or self._rough_worker
        if t is not None:
            t.deleteLater()
        if w is not None:
            w.deleteLater()
        if thread is None or self._rough_thread is thread:
            self._rough_thread = None
            self._rough_worker = None
            self._stop_event.clear()

    def shutdown_background_tasks(self) -> list[QThread]:
        self._stop_event.set()
        dangling: list[QThread] = []
        if self._rough_thread is not None and self._rough_thread.isRunning():
            self._rough_thread.quit()
            if not self._rough_thread.wait(2500):
                dangling.append(self._rough_thread)
        if self._master_thread is not None and self._master_thread.isRunning():
            self._master_thread.quit()
            if not self._master_thread.wait(2500):
                dangling.append(self._master_thread)
        return dangling

    def _open_dir(self, path: str):
        if not path:
            return
        os.makedirs(path, exist_ok=True)
        safe_open_path(path, self)
