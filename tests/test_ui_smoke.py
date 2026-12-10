import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

APP_DIR = Path(__file__).resolve().parent.parent / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox

from core.timestamp_engine import TimestampSegment
from ui.main_window import MainWindow
from ui.widgets.timestamp_tab import ThumbnailWorker
from ui.widgets.voice_tab import GlossaryDialog, Part


class TestUISmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_main_window_controls_settings_roundtrip_and_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_file = tmp_path / "settings.json"
            fake_vid = tmp_path / "film_smoke.mp4"
            fake_vid.write_bytes(b"fake")

            with patch("core.settings_store.SETTINGS_FILE", cfg_file), \
                 patch("ui.main_window.probe_video_duration", return_value=120.0), \
                 patch("ui.widgets.voice_tab.load_glossary", return_value={"Tokyo": "To-kyo"}), \
                 patch("ui.widgets.voice_tab.save_glossary"):
                win = MainWindow()
                try:
                    self.assertIn("V4.6", win.windowTitle())
                    labels = [lbl.text() for lbl in win.findChildren(QLabel)]
                    self.assertTrue(any("v4.6" in t for t in labels))

                    # TimestampTab checks
                    self.assertGreaterEqual(win.timestamp_tab.table.columnWidth(6), 112)
                    short_utuh = TimestampSegment(
                        part_number=1, kind="visual_gap", cut_mode="full", start="00:00", end="00:03"
                    )
                    win.timestamp_tab._update_preview_warning(short_utuh)
                    self.assertFalse(win.timestamp_tab.preview_warning_label.isHidden())
                    self.assertIn("<5s", win.timestamp_tab.preview_warning_label.text())

                    # ThumbnailWorker instantiation + stale request guard
                    worker = ThumbnailWorker(request_id=1, video_path="", start_sec=0.0, end_sec=1.0, cache_dir=tmp)
                    spy_done = MagicMock()
                    worker.completed.connect(spy_done)
                    worker.run()
                    spy_done.assert_called_once()
                    win.timestamp_tab._thumb_request_id = 5
                    win.timestamp_tab.preview_info_label.setText("KeepThis")
                    win.timestamp_tab._on_thumbnail_ready(4, "", "", "stale")
                    self.assertEqual(win.timestamp_tab.preview_info_label.text(), "KeepThis")

                    # VideoTab controls + workers protection
                    vt = win.video_tab
                    self.assertFalse(vt.overwrite_chk.isChecked())
                    for attr in ("mirror_chk", "zoom_spin", "auto_crop_chk", "vertical_916_chk", "reencode_short_full_chk"):
                        self.assertTrue(hasattr(vt, attr), f"Missing VideoTab.{attr}")
                    vt.apply_saved_workers(5)
                    vt._apply_encoder_profile({
                        "selected": "libx264", "available": ["libx264"],
                        "recommended_workers": 2, "ffprobe_available": True,
                        "selected_tier": "CPU", "reason": "test",
                    })
                    self.assertEqual(vt.workers_spin.value(), 5)

                    # VoiceTab controls + GlossaryDialog
                    vo = win.voice_tab
                    for attr in ("clean_reference_chk", "normalize_id_chk", "cfg_spin", "seed_spin", "eta_label", "tts_engine_combo"):
                        self.assertTrue(hasattr(vo, attr), f"Missing VoiceTab.{attr}")
                    gdlg = GlossaryDialog(vo)
                    self.assertIn("Tokyo = To-kyo", gdlg.editor.toPlainText())
                    gdlg.close()

                    # CapCutTab controls
                    cc = win.capcut_tab
                    for attr in ("export_master_vo_btn", "render_rough_cut_btn", "stop_render_btn", "render_progress"):
                        self.assertTrue(hasattr(cc, attr), f"Missing CapCutTab.{attr}")

                    # _set_video_path propagation & silent save_project guard
                    win._set_video_path(str(fake_vid))
                    self.assertEqual(win.video_tab.video_path, str(fake_vid))
                    self.assertEqual(win.timestamp_tab.video_path, str(fake_vid))
                    self.assertEqual(win.capcut_tab.project_dir, win.capcut_project_dir)

                    win.current_project_file = ""
                    with patch.object(QFileDialog, "getSaveFileName", side_effect=AssertionError("Dialog opened!")):
                        win.save_project(silent=True)

                    # Mutate Phase 1/2/3 settings for round-trip persistence
                    vt.overwrite_chk.setChecked(True)
                    vt.mirror_chk.setChecked(True)
                    vt.zoom_spin.setValue(105)
                    vt.auto_crop_chk.setChecked(True)
                    vt.vertical_916_chk.setChecked(True)
                    vt.reencode_short_full_chk.setChecked(False)
                    vo.clean_reference_chk.setChecked(False)
                    vo.normalize_id_chk.setChecked(False)
                    vo.cfg_spin.setValue(2.6)
                    vo.seed_spin.setValue(777)
                    idx_draft = vo.tts_engine_combo.findData("draft_female")
                    self.assertGreaterEqual(idx_draft, 0)
                    vo.tts_engine_combo.setCurrentIndex(idx_draft)
                finally:
                    win.close()

                self.assertTrue(cfg_file.is_file())

                win2 = MainWindow()
                try:
                    self.assertEqual(win2.video_tab.workers_spin.value(), 5)
                    self.assertTrue(win2.video_tab.overwrite_chk.isChecked())
                    self.assertTrue(win2.video_tab.mirror_chk.isChecked())
                    self.assertEqual(win2.video_tab.zoom_spin.value(), 105)
                    self.assertTrue(win2.video_tab.auto_crop_chk.isChecked())
                    self.assertTrue(win2.video_tab.vertical_916_chk.isChecked())
                    self.assertFalse(win2.video_tab.reencode_short_full_chk.isChecked())
                    self.assertFalse(win2.voice_tab.clean_reference_chk.isChecked())
                    self.assertFalse(win2.voice_tab.normalize_id_chk.isChecked())
                    self.assertAlmostEqual(win2.voice_tab.cfg_spin.value(), 2.6, places=1)
                    self.assertEqual(win2.voice_tab.seed_spin.value(), 777)
                    self.assertEqual(win2.voice_tab.tts_engine_combo.currentData(), "draft_female")
                finally:
                    win2.close()

    def test_voice_tab_edit_part_generate_one_and_draft_mode(self):
        with patch("core.settings_store.SETTINGS_FILE", Path(tempfile.gettempdir()) / "jimat_nonexistent_settings.json"):
            win = MainWindow()
            self.addCleanup(win.close)
            vo = win.voice_tab

            part = Part(number=1, text="Teks awal")
            part.status = "SELESAI"
            part.progress = 100
            part.output = "dummy.wav"
            part.error = "err"
            vo.parts = [part]
            save_spy = MagicMock()
            vo.project_save_requested.connect(save_spy)

            class FakeEditDlg:
                def __init__(self, p, parent=None):
                    self.p = p
                def exec(self):
                    self.p.text = "Teks baru"
                    return True

            with patch("ui.widgets.voice_tab.EditDialog", FakeEditDlg), \
                 patch.object(QFileDialog, "getSaveFileName", side_effect=AssertionError("Popup opened!")):
                vo.edit_part(part)

            self.assertEqual((part.status, part.progress, part.output, part.error), ("MENUNGGU", 0, "", ""))
            save_spy.assert_not_called()

            with tempfile.TemporaryDirectory() as tmp:
                wav = Path(tmp) / "Part_001.wav"
                wav.write_bytes(b"RIFF0000")
                part.status = "SELESAI"
                part.output = str(wav)

                with patch.object(vo, "_start_generation") as mock_start, \
                     patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                    vo.generate_one(part)
                    mock_start.assert_called_once_with(run_all=False, single_part=part)
                    self.assertEqual(part.status, "MENUNGGU")

            # Draft mode ensure_engine succeeds without reference WAV
            vo.reference_path = ""
            vo.tts_engine_combo.setCurrentIndex(vo.tts_engine_combo.findData("draft_male"))
            vo.ensure_engine()


if __name__ == "__main__":
    unittest.main()
