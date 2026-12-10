import os

from PySide6.QtCore import Qt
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
    write_capcut_csv,
    write_capcut_srt,
    write_capcut_summary,
)
from core.timestamp_engine import TimestampSegment
from ui.motion import PALETTE, AnimatedButton, monospace_font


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
            "2. Drag seluruh file dari 02_AUDIO_VO/ ke track Audio sesuai nomor Part masing-masing.\n"
            "3. (Opsional) Klik Export Subtitle .SRT lalu drag CAPCUT_SUBTITLES.srt ke track Text CapCut untuk subtitle otomatis tanpa typo.\n"
            "4. Editing Final: rapikan transisi, audio/BGM, visual klip *_VISUAL.mp4 (audio asli terjaga), lalu Review Final & Export Video."
        )
        steps_lbl.setWordWrap(True)
        steps_lbl.setStyleSheet(f"color:{PALETTE['text_muted']};")
        cl.addWidget(steps_lbl)
        root.addWidget(checklist)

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
        self.path_label.setText(f"Folder: {project_dir}")
        self.refresh_table()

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

    def generate_csv_file(self):
        if not self.project_dir:
            return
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

    def generate_srt_file(self):
        if not self.project_dir:
            return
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

    def _open_dir(self, path: str):
        if not path:
            return
        os.makedirs(path, exist_ok=True)
        os.startfile(path)
