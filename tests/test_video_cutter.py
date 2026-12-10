import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from core.timestamp_engine import TimestampSegment
from core.video_cutter import (
    build_visual_filter_args,
    classify_gpu_adapter,
    compute_310_chunks,
    compute_autofit_take_skip,
    cut_segment,
    detect_crop_box,
    detect_encoder_profile,
    extract_frame_thumbnail,
    find_ffmpeg,
    probe_video_info,
)


def _run_ffmpeg_cmd(cmd):
    import os

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags, check=True)


class TestVideoCutter(unittest.TestCase):
    def test_compute_310_chunks(self):
        chunks = compute_310_chunks(0.0, 30.0, take_sec=3.0, skip_sec=10.0)
        self.assertEqual(chunks, [(0.0, 3.0), (13.0, 3.0), (26.0, 3.0)])
        # Tail < 0.25s should be omitted
        chunks_short_tail = compute_310_chunks(0.0, 13.1, take_sec=3.0, skip_sec=10.0)
        self.assertEqual(chunks_short_tail, [(0.0, 3.0)])

    def test_compute_autofit_take_skip(self):
        # 12 words (~4.8s estimated VO) in 20s segment; default 3/10 gives only 2*3=6s or short
        seg = TimestampSegment(
            part_number=1,
            kind="narration",
            cut_mode="310",
            start="00:00",
            end="00:20",
            text="Ini adalah kalimat narasi yang cukup panjang agar auto fit menurunkan jeda skip.",
        )
        take, skip, changed = compute_autofit_take_skip(seg, take_sec=3.0, skip_sec=15.0)
        self.assertEqual(take, 3.0)
        self.assertTrue(changed)
        self.assertLess(skip, 15.0)

        # visual_gap / full mode is never auto-fitted
        gap = TimestampSegment(part_number=2, kind="visual_gap", cut_mode="full", start="00:20", end="00:30")
        t2, s2, ch2 = compute_autofit_take_skip(gap, take_sec=3.0, skip_sec=10.0)
        self.assertFalse(ch2)
        self.assertEqual((t2, s2), (3.0, 10.0))

    def test_classify_gpu_adapter_and_encoder_profile_tiers(self):
        nv = classify_gpu_adapter("NVIDIA GeForce RTX 4060")
        self.assertEqual(nv["tier"], 1)
        self.assertEqual(nv["encoder"], "h264_nvenc")

        igpu = classify_gpu_adapter("Intel(R) UHD Graphics 630")
        self.assertEqual(igpu["tier"], 2)
        self.assertEqual(igpu["encoder"], "h264_qsv")

        virt = classify_gpu_adapter("Microsoft Basic Render Driver")
        self.assertIsNone(virt)

        # Dedicated GPU chosen when >= 30 fps
        prof_nv = detect_encoder_profile(
            _adapters=[nv, igpu],
            _listed_encoders="h264_nvenc h264_qsv libx264",
            _prober=lambda enc: {"h264_nvenc": 120.0, "h264_qsv": 45.0, "libx264": 60.0}.get(enc),
        )
        self.assertEqual(prof_nv["selected"], "h264_nvenc")

        # Weak iGPU falls back to CPU libx264
        prof_weak = detect_encoder_profile(
            _adapters=[igpu],
            _listed_encoders="h264_qsv libx264",
            _prober=lambda enc: {"h264_qsv": 20.0, "libx264": 70.0}.get(enc),
        )
        self.assertEqual(prof_weak["selected"], "libx264")
        self.assertEqual(prof_weak["selected_tier"], "CPU")

    def test_build_visual_filter_args(self):
        args_none, mode_none = build_visual_filter_args(None)
        self.assertEqual((args_none, mode_none), ([], ""))

        args_vf, mode_vf = build_visual_filter_args({"mirror": True, "zoom_pct": 105})
        self.assertEqual(mode_vf, "vf")
        self.assertEqual(args_vf[0], "-vf")
        self.assertIn("hflip", args_vf[1])
        self.assertIn("crop=trunc(iw/1.05/2)*2", args_vf[1])

        args_916, mode_916 = build_visual_filter_args({"mirror": True, "vertical_916": True})
        self.assertEqual(mode_916, "filter_complex")
        self.assertIn("-filter_complex", args_916)
        self.assertIn("[vout]", args_916)
        self.assertIn("boxblur=20:5", args_916[1])

    def test_ffmpeg_crop_thumbnail_and_cut_segment_e2e(self):
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg tidak tersedia")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Letterboxed 640x360 video with 60px black bars top/bottom -> active 640x240
            lb_vid = tmp_path / "letterbox.mp4"
            _run_ffmpeg_cmd([
                ffmpeg, "-y",
                "-f", "lavfi", "-i", "color=c=red:s=640x240:r=30:d=3.0",
                "-vf", "pad=640:360:0:60:black",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(lb_vid),
            ])

            crop = detect_crop_box(lb_vid)
            self.assertIsNotNone(crop)
            w, h, _x, _y = (int(v) for v in crop.split(":"))
            self.assertEqual(w, 640)
            self.assertLessEqual(h, 256)

            thumb = extract_frame_thumbnail(lb_vid, 1.0, tmp_path / "thumb.jpg", width=240)
            self.assertIsNotNone(thumb)
            self.assertTrue(thumb.is_file() and thumb.stat().st_size > 0)

            # Short <5s UTUH clip with vertical_916 + auto_crop_bars on silent source
            out_dir = tmp_path / "out_clips"
            seg_short = TimestampSegment(
                part_number=1, kind="visual_gap", cut_mode="full", start="00:00", end="00:02"
            )
            out_916 = cut_segment(
                segment=seg_short,
                video_path=lb_vid,
                output_dir=out_dir,
                encoder="libx264",
                fast_copy_full=True,
                auto_reencode_short_full=True,
                video_filters={"auto_crop_bars": True, "vertical_916": True, "mirror": True, "zoom_pct": 103},
            )
            self.assertTrue(out_916.is_file())
            info_916 = probe_video_info(out_916)
            self.assertEqual(info_916["width"], 1080)
            self.assertEqual(info_916["height"], 1920)


if __name__ == "__main__":
    unittest.main()
