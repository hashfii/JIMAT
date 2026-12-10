import csv
import io
import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.pause_parser import parse_pause_markers
from core.timestamp_engine import (
    TimestampSegment,
    auto_fix_segments,
    export_segments_csv,
    export_segments_srt,
    extract_timestamps_auto,
    validate_segments,
)


class TestTimestampEngine(unittest.TestCase):
    def test_extract_from_mixed_formats(self):
        # Standard recap script ([start] narration body [end] + visual gap between PART 2 & PART 3)
        recap_script = """PART 1
[00:00] Pembukaan cerita di kota tua yang sunyi dan gelap sekali di malam hari. [00:15]

PART 2
[00:20] Narasi kedua berjalan cukup panjang [PAUSE:0.8] lalu lanjut menuju akhir adegan ini. [00:35] Keluarin visualnya

PART 3
[00:45] Penutup cerita yang sangat menegangkan di pelabuhan tua malam itu. [00:55]
"""
        res = extract_timestamps_auto(recap_script, include_visual_gaps=True)
        self.assertTrue(res.detected_format)
        narrations = [s for s in res.segments if s.kind == "narration"]
        gaps = [s for s in res.segments if s.kind == "visual_gap"]
        self.assertEqual(len(narrations), 3)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0].start_seconds, 35.0)
        self.assertEqual(gaps[0].end_seconds, 45.0)
        self.assertEqual(narrations[0].start_seconds, 0.0)
        self.assertEqual(narrations[0].end_seconds, 15.0)
        self.assertIn("[PAUSE:0.8]", narrations[1].text)

        # Range-line format extraction
        range_script = """[00:00 - 00:15] Adegan pembuka
00:20 - 00:35 Adegan lanjutan"""
        r_res = extract_timestamps_auto(range_script, include_visual_gaps=False)
        self.assertEqual(len(r_res.segments), 2)
        self.assertIn("Adegan pembuka", r_res.segments[0].editor_note)

        # SRT format extraction
        srt_script = """1
00:00:02,000 --> 00:00:12,000
Narasi SRT pertama

2
00:00:15,000 --> 00:00:25,000
Narasi SRT kedua
"""
        s_res = extract_timestamps_auto(srt_script, include_visual_gaps=False)
        self.assertEqual(len(s_res.segments), 2)
        self.assertEqual(s_res.segments[0].text, "Narasi SRT pertama")

        # JSON format extraction
        json_script = """
```json
[
  {"start": "00:05", "end": "00:20", "text": "Kalimat JSON pertama"},
  {"start": "00:25", "end": "00:40", "text": "Kalimat JSON kedua"}
]
```
"""
        j_res = extract_timestamps_auto(json_script, include_visual_gaps=False)
        self.assertEqual(len(j_res.segments), 2)
        self.assertEqual(j_res.segments[0].text, "Kalimat JSON pertama")
        self.assertEqual(j_res.segments[1].start_seconds, 25.0)

    def test_validate_segments_errors_and_warnings(self):
        # Overlap, start >= end, exceeds duration, short segment
        segs = [
            TimestampSegment(part_number=1, kind="narration", start="00:10", end="00:05", text="Terbalik"),
            TimestampSegment(part_number=2, kind="narration", start="00:08", end="00:10", text="Pendek"),
            TimestampSegment(part_number=3, kind="narration", start="00:09", end="01:30", text="Overlap dan lewat"),
        ]
        res = validate_segments(segs, video_duration_sec=60.0, take_sec=3.0, skip_sec=10.0)
        self.assertFalse(res.is_valid)
        err_codes = {e.code for e in res.errors}
        self.assertIn("START_GE_END", err_codes)
        self.assertIn("EXCEEDS_VIDEO", err_codes)
        self.assertIn("OVERLAP", err_codes)

        # Valid segments without video duration -> warning NO_VIDEO_DURATION
        ok_segs = [
            TimestampSegment(part_number=1, kind="narration", start="00:00", end="00:20", text="Oke"),
        ]
        res_ok = validate_segments(ok_segs, video_duration_sec=None)
        self.assertTrue(res_ok.is_valid)
        self.assertIn("NO_VIDEO_DURATION", {w.code for w in res_ok.warnings})

    def test_auto_fix_segments_swaps_clamps_and_sorts(self):
        segs = [
            TimestampSegment(part_number=2, kind="narration", start="00:30", end="01:15", text="Lewat durasi"),
            TimestampSegment(part_number=1, kind="narration", start="00:20", end="00:05", text="Terbalik"),
        ]
        fixed = auto_fix_segments(segs, video_duration_sec=50.0)
        self.assertEqual(len(fixed), 2)
        self.assertEqual(fixed[0].part_number, 1)
        self.assertEqual(fixed[0].start, "00:00:05")
        self.assertEqual(fixed[0].end, "00:00:20")
        self.assertEqual(fixed[1].part_number, 2)
        self.assertEqual(fixed[1].end, "00:00:50")

    def test_export_srt_and_csv(self):
        segs = [
            TimestampSegment(part_number=1, kind="narration", cut_mode="310", start="00:00", end="00:12", text="Pembuka film"),
            TimestampSegment(part_number=2, kind="visual_gap", cut_mode="full", start="00:12", end="00:18", text="", editor_note="Dialog tokoh"),
            TimestampSegment(part_number=3, kind="narration", cut_mode="310", start="00:18", end="00:30", text="Nonaktif", enabled=False),
        ]
        srt = export_segments_srt(segs)
        self.assertIn("00:00:00,000 --> 00:00:12,000", srt)
        self.assertIn("[Part_001] Pembuka film", srt)
        self.assertIn("[Part_002_VISUAL] Dialog tokoh", srt)
        self.assertNotIn("Nonaktif", srt)

        csv_text = export_segments_csv(segs)
        rows = list(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1][1], "Part_001")
        self.assertEqual(rows[2][2], "visual_gap")
        self.assertEqual(rows[3][0], "TIDAK")

    def test_parse_pause_markers(self):
        parsed = parse_pause_markers("[PAUSE:1.5] Awal cerita [PAUSE:0.8] lanjut akhir.")
        self.assertEqual(parsed[0], ("pause", 1.5))
        self.assertEqual(parsed[1][0], "speech")
        self.assertIn("Awal cerita", parsed[1][1])
        self.assertEqual(parsed[2], ("pause", 0.8))
        self.assertEqual(parsed[3][0], "speech")
        self.assertIn("lanjut akhir.", parsed[3][1])


if __name__ == "__main__":
    unittest.main()
