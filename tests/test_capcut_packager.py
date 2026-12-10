import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

APP_DIR = Path(__file__).resolve().parent.parent / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.capcut_packager import (
    build_capcut_rows,
    export_master_vo_track,
    render_rough_cut_preview,
    write_capcut_srt,
)
from core.timestamp_engine import TimestampSegment
from core.video_cutter import find_ffmpeg, probe_video_info


def _run_ffmpeg_cmd(cmd):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags, check=True)


def _parse_srt(srt_text: str):
    blocks = [b.strip() for b in srt_text.strip().split("\n\n") if b.strip()]
    parsed = []
    ts_re = re.compile(r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})")
    for b in blocks:
        lines = b.splitlines()
        m = ts_re.match(lines[1])
        assert m, f"Invalid SRT timestamp: {lines[1]}"
        h1, m1, s1, ms1, h2, m2, s2, ms2 = map(int, m.groups())
        start = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        end = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
        parsed.append((int(lines[0]), start, end, "\n".join(lines[2:])))
    return parsed


class TestCapCutPackager(unittest.TestCase):
    def test_build_capcut_rows_and_write_capcut_srt_no_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj_dir = tmp_path / "proj"
            vid_dir = tmp_path / "01_VIDEO_CLIPS"
            aud_dir = tmp_path / "02_AUDIO_VO"
            vid_dir.mkdir()
            aud_dir.mkdir()

            # Create Part_001.wav (6.0s) so build_capcut_rows reads real WAV duration
            sr = 24000
            sf.write(str(aud_dir / "Part_001.wav"), np.zeros(sr * 6, dtype=np.float32), sr, subtype="PCM_16")
            sf.write(str(aud_dir / "Part_003.wav"), np.zeros(sr * 5, dtype=np.float32), sr, subtype="PCM_16")

            seg1 = TimestampSegment(
                part_number=1, kind="narration", start="00:00", end="00:03",
                text="[PAUSE:2.0] Kalimat pertama cukup panjang untuk beberapa cue subtitle di sini",
            )
            seg2 = TimestampSegment(
                part_number=2, kind="visual_gap", start="00:03", end="00:05", text="",
            )
            seg3 = TimestampSegment(
                part_number=3, kind="narration", start="00:05", end="00:08",
                text="Kalimat ketiga setelah jeda visual [PAUSE:1.0] lanjut akhir.",
            )

            rows = build_capcut_rows([seg1, seg2, seg3], vid_dir, aud_dir, probe_video=False)
            self.assertEqual(len(rows), 3)
            self.assertAlmostEqual(rows[0]["vo_duration"], 6.0, places=2)
            self.assertEqual(rows[1]["kind"], "visual_gap")

            # Force vo_dur (6.0 / 5.0) > vid_dur (3.0 / 3.0)
            mock_rows = [
                {"kind": "narration", "file_stem": "Part_001", "video_duration": 3.0, "vo_duration": 6.0, "video_exists": True, "vo_exists": True},
                {"kind": "visual_gap", "file_stem": "Part_002_VISUAL", "video_duration": 2.0, "vo_duration": 0.0, "video_exists": True, "vo_exists": False},
                {"kind": "narration", "file_stem": "Part_003", "video_duration": 3.0, "vo_duration": 5.0, "video_exists": True, "vo_exists": True},
            ]
            with patch("core.capcut_packager.build_capcut_rows", return_value=mock_rows):
                srt_path = write_capcut_srt(proj_dir, [seg1, seg2, seg3], vid_dir, aud_dir, probe_video=False)

            cues = _parse_srt(srt_path.read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(cues), 2)
            prev_end = 0.0
            for idx, start, end, _txt in cues:
                self.assertGreaterEqual(start, prev_end - 1e-6, f"Cue {idx} overlapped prev_end {prev_end}")
                self.assertGreaterEqual(end - start, 0.149)
                prev_end = end
            self.assertLessEqual(prev_end, 8.001)

    def test_export_master_vo_track_alignment_resample_and_overflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj_dir = tmp_path / "proj"
            vid_dir = tmp_path / "01_VIDEO_CLIPS"
            aud_dir = tmp_path / "02_AUDIO_VO"
            vid_dir.mkdir()
            aud_dir.mkdir()

            seg1 = TimestampSegment(part_number=1, kind="narration", start="00:00", end="00:02", text="Satu")
            seg2 = TimestampSegment(part_number=2, kind="visual_gap", start="00:02", end="00:04", text="")
            seg3 = TimestampSegment(part_number=3, kind="narration", start="00:04", end="00:06", text="Tiga")

            # Part 1: 24 kHz stereo, 3.5s (overflows 2.0s slot)
            sr24 = 24000
            t1 = np.arange(int(sr24 * 3.5), dtype=np.float32) / sr24
            m1 = 0.4 * np.sin(2.0 * np.pi * 440.0 * t1).astype(np.float32)
            sf.write(str(aud_dir / "Part_001.wav"), np.stack([m1, m1], axis=1), sr24, subtype="PCM_16")

            # Part 3: 48 kHz mono, 1.0s
            sr48 = 48000
            t3 = np.arange(int(sr48 * 1.0), dtype=np.float32) / sr48
            m3 = 0.4 * np.sin(2.0 * np.pi * 660.0 * t3).astype(np.float32)
            sf.write(str(aud_dir / "Part_003.wav"), m3, sr48, subtype="PCM_16")

            mock_rows = [
                {"kind": "narration", "file_stem": "Part_001", "video_duration": 2.0, "vo_duration": 3.5, "video_exists": True, "vo_exists": True, "audio_files": [str(aud_dir / "Part_001.wav")]},
                {"kind": "visual_gap", "file_stem": "Part_002_VISUAL", "video_duration": 2.0, "vo_duration": 0.0, "video_exists": True, "vo_exists": False, "audio_files": []},
                {"kind": "narration", "file_stem": "Part_003", "video_duration": 2.0, "vo_duration": 1.0, "video_exists": True, "vo_exists": True, "audio_files": [str(aud_dir / "Part_003.wav")]},
            ]
            with patch("core.capcut_packager.build_capcut_rows", return_value=mock_rows):
                wav_path, stats = export_master_vo_track(
                    proj_dir, [seg1, seg2, seg3], vid_dir, aud_dir, sample_rate=48000, probe_video=False
                )

            self.assertEqual(stats["placed_parts"], ["Part_001", "Part_003"])
            self.assertEqual(stats["overflow_parts"], ["Part_001"])
            self.assertAlmostEqual(stats["total_duration"], 6.0, places=2)

            data, out_sr = sf.read(str(wav_path), dtype="float32")
            self.assertEqual(out_sr, 48000)
            self.assertEqual(data.ndim, 1)
            self.assertLess(float(np.max(np.abs(data[int(48000 * 2.05) : int(48000 * 3.95)]))), 1e-4)
            self.assertGreater(float(np.max(np.abs(data[int(48000 * 4.05) : int(48000 * 4.95)]))), 0.1)

    def test_render_rough_cut_preview_ffmpeg_e2e(self):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg tidak tersedia")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj_dir = tmp_path / "proj"
            vid_dir = tmp_path / "01_VIDEO_CLIPS"
            aud_dir = tmp_path / "02_AUDIO_VO"
            vid_dir.mkdir()
            aud_dir.mkdir()

            _run_ffmpeg_cmd([
                ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=30:d=2.0",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid_dir / "Part_001.mp4"),
            ])
            _run_ffmpeg_cmd([
                ffmpeg, "-y",
                "-f", "lavfi", "-i", "color=c=green:s=640x360:r=30:d=2.0",
                "-f", "lavfi", "-i", "sine=frequency=880:duration=2.0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000",
                str(vid_dir / "Part_002_VISUAL.mp4"),
            ])
            sr = 48000
            t = np.arange(int(sr * 1.5), dtype=np.float32) / sr
            sf.write(str(aud_dir / "Part_001.wav"), 0.4 * np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32), sr, subtype="PCM_16")

            seg1 = TimestampSegment(part_number=1, kind="narration", start="00:00", end="00:02", text="Narasi")
            seg2 = TimestampSegment(part_number=2, kind="visual_gap", start="00:02", end="00:04", text="")

            out_mp4 = render_rough_cut_preview(
                proj_dir, [seg1, seg2], vid_dir, aud_dir, encoder="libx264"
            )
            self.assertTrue(out_mp4.is_file() and out_mp4.stat().st_size > 1000)
            self.assertEqual(list(proj_dir.glob("_rough_cut_tmp_*")), [])
            info = probe_video_info(out_mp4)
            self.assertTrue(info.get("has_audio"))
            self.assertEqual((info.get("width"), info.get("height")), (640, 360))


if __name__ == "__main__":
    unittest.main()
