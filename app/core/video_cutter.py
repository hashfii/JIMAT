import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from core.asset_loader import (
    WORKSPACE_ROOT,
    get_default_capcut_root,
    get_shared_assets_dir,
    list_script_files,
    list_video_files,
    load_script_with_format,
)
from core.timestamp_engine import (
    TimestampSegment,
    extract_timestamps_auto,
    format_seconds,
    load_manifest,
    save_manifest,
    validate_segments,
)

_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_PROBE_CACHE: dict[tuple[str, int, int], dict] = {}
_ENCODER_CACHE: dict[str, list[str]] = {}
_CACHE_LOCK = threading.Lock()


def _find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    exe = f"{name}.exe" if os.name == "nt" else name
    candidates = [
        WORKSPACE_ROOT / "tools" / exe,
        WORKSPACE_ROOT / "tools" / "ffmpeg" / "bin" / exe,
        WORKSPACE_ROOT / "ffmpeg" / "bin" / exe,
        APP_ROOT / "tools" / exe,
        APP_ROOT / "ffmpeg" / "bin" / exe,
    ]
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            winget_root = Path(local_app) / "Microsoft" / "WinGet"
            candidates.append(winget_root / "Links" / exe)
            pkg_root = winget_root / "Packages"
            if pkg_root.is_dir():
                for pkg_dir in sorted(pkg_root.glob("Gyan.FFmpeg*")):
                    for match in pkg_dir.rglob(exe):
                        if match.is_file():
                            return str(match)
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def find_ffmpeg() -> str | None:
    return _find_binary("ffmpeg")


def find_ffprobe() -> str | None:
    return _find_binary("ffprobe")


def get_recommended_workers() -> int:
    cpus = os.cpu_count() or 4
    return min(4, max(1, cpus // 2))


def probe_video_info(video_path: str | Path) -> dict | None:
    """Probe video duration, dimensions, fps, and codec via cached single ffprobe call."""
    ffprobe = find_ffprobe()
    if not ffprobe:
        return None
    p = Path(video_path)
    if not p.is_file():
        return None
    try:
        st = p.stat()
        cache_key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        return None

    with _CACHE_LOCK:
        cached = _PROBE_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)

    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v", "error",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                str(p),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_SUBPROCESS_FLAGS,
            timeout=25,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        fmt = data.get("format", {})
        streams = data.get("streams", [])
        v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
        a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

        dur_raw = fmt.get("duration") or v_stream.get("duration")
        duration = float(dur_raw) if dur_raw is not None else None
        fps_raw = v_stream.get("r_frame_rate") or "0/1"
        fps = 0.0
        if "/" in str(fps_raw):
            num, den = str(fps_raw).split("/", 1)
            if float(den) > 0:
                fps = float(num) / float(den)
        info = {
            "duration": duration,
            "width": int(v_stream.get("width") or 0),
            "height": int(v_stream.get("height") or 0),
            "fps": round(fps, 3),
            "codec": str(v_stream.get("codec_name") or ""),
            "has_audio": a_stream is not None,
        }
        with _CACHE_LOCK:
            _PROBE_CACHE[cache_key] = info
        return dict(info)
    except Exception:
        return None


def probe_video_duration(video_path: str | Path) -> float | None:
    info = probe_video_info(video_path)
    if info and info.get("duration") is not None:
        return float(info["duration"])
    return None


def detect_available_encoders() -> list[str]:
    """Detect and verify working H.264 encoders (GPU hardware encoders + libx264)."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return ["libx264"]

    with _CACHE_LOCK:
        cached = _ENCODER_CACHE.get(ffmpeg)
        if cached is not None:
            return list(cached)

    verified: list[str] = []
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_SUBPROCESS_FLAGS,
            timeout=10,
        )
        listed = proc.stdout or ""
    except Exception:
        listed = ""

    for hw_enc in ("h264_nvenc", "h264_qsv", "h264_amf"):
        if hw_enc not in listed:
            continue
        try:
            test = subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=black:s=64x64:d=0.1",
                    "-c:v", hw_enc, "-frames:v", "2", "-f", "null", "-",
                ],
                capture_output=True,
                creationflags=_SUBPROCESS_FLAGS,
                timeout=8,
            )
            if test.returncode == 0:
                verified.append(hw_enc)
        except Exception:
            pass

    if "libx264" in listed or not verified:
        verified.append("libx264")

    with _CACHE_LOCK:
        _ENCODER_CACHE[ffmpeg] = verified
    return list(verified)


def resolve_video_encoder(preferred: str = "auto") -> str:
    """Resolve preferred encoder ('auto', 'libx264', 'h264_nvenc', 'h264_qsv', 'h264_amf')."""
    pref = (preferred or "auto").strip().lower()
    available = detect_available_encoders()
    if pref != "auto" and pref in available:
        return pref
    if pref == "auto":
        for hw in ("h264_nvenc", "h264_qsv", "h264_amf"):
            if hw in available:
                return hw
    return "libx264"


def build_video_encode_args(
    encoder: str = "libx264",
    crf: int = 23,
    preset: str = "fast",
    threads_per_worker: int = 0,
) -> list[str]:
    """Build quality-balanced FFmpeg H.264 encode flags with CapCut-safe yuv420p pixel format."""
    enc = (encoder or "libx264").lower()
    q = int(crf)
    args: list[str] = []
    if enc == "h264_nvenc":
        args = ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", str(q), "-b:v", "0", "-pix_fmt", "yuv420p"]
    elif enc == "h264_qsv":
        args = ["-c:v", "h264_qsv", "-global_quality", str(q), "-pix_fmt", "yuv420p"]
    elif enc == "h264_amf":
        args = ["-c:v", "h264_amf", "-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q), "-pix_fmt", "yuv420p"]
    else:
        args = ["-c:v", "libx264", "-preset", str(preset), "-crf", str(q), "-pix_fmt", "yuv420p"]

    if threads_per_worker > 0:
        args.extend(["-threads", str(int(threads_per_worker))])
    return args


def compute_310_chunks(
    start_sec: float,
    end_sec: float,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
) -> list[tuple[float, float]]:
    """Return list of (chunk_start_sec, chunk_duration_sec) inside [start_sec, end_sec]."""
    take = max(0.5, float(take_sec))
    skip = max(0.0, float(skip_sec))
    step = take + skip
    chunks: list[tuple[float, float]] = []
    pos = float(start_sec)
    while pos < float(end_sec):
        dur = min(take, float(end_sec) - pos)
        if dur >= 0.25:
            chunks.append((pos, dur))
        pos += step
    return chunks


def build_cut_plan(
    segments: list[TimestampSegment],
    video_path: str | Path,
    output_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    crf: int = 23,
    preset: str = "fast",
    mute_310_audio: bool = False,
    fast_copy_full: bool = True,
    encoder: str = "auto",
) -> list[dict]:
    """Build structured cut plan for all enabled segments."""
    out_dir = Path(output_dir)
    plan: list[dict] = []
    for seg in segments:
        if not seg.enabled:
            continue
        s_sec = seg.start_seconds
        e_sec = seg.end_seconds
        if s_sec is None or e_sec is None or e_sec <= s_sec:
            continue
        if seg.cut_mode == "full":
            chunk_count = 1
            est_sec = e_sec - s_sec
        else:
            chunks = compute_310_chunks(s_sec, e_sec, take_sec=take_sec, skip_sec=skip_sec)
            chunk_count = len(chunks)
            est_sec = sum(d for _, d in chunks)
        plan.append(
            {
                "file_stem": seg.file_stem,
                "label": seg.label,
                "kind": seg.kind,
                "cut_mode": seg.cut_mode,
                "start": seg.start,
                "end": seg.end,
                "output_path": str(out_dir / f"{seg.file_stem}.mp4"),
                "chunk_count": chunk_count,
                "estimated_seconds": round(est_sec, 2),
                "editor_note": seg.editor_note,
                "crf": crf,
                "preset": preset,
                "encoder": encoder,
                "mute_310_audio": mute_310_audio,
                "fast_copy_full": fast_copy_full,
                "source_video": str(video_path),
            }
        )
    return plan


def _wait_if_paused(pause_event: threading.Event | None, stop_event: threading.Event | None) -> bool:
    if stop_event and stop_event.is_set():
        return False
    while pause_event and pause_event.is_set():
        if stop_event and stop_event.is_set():
            return False
        time.sleep(0.08)
    return not (stop_event and stop_event.is_set())


def _run_ffmpeg(cmd: list[str], stop_event: threading.Event | None = None) -> None:
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_SUBPROCESS_FLAGS,
    )
    while proc.poll() is None:
        if stop_event and stop_event.is_set():
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise InterruptedError("Proses dihentikan.")
        time.sleep(0.10)

    stdout_txt, stderr_txt = proc.communicate()
    if proc.returncode != 0:
        err = (stderr_txt or stdout_txt or "").strip()
        tail = err[-400:] if len(err) > 400 else err
        raise RuntimeError(f"ffmpeg gagal (kode {proc.returncode}): {tail}")


def cut_segment(
    segment: TimestampSegment,
    video_path: str | Path,
    output_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    crf: int = 23,
    preset: str = "fast",
    mute_310_audio: bool = False,
    fast_copy_full: bool = True,
    workers: int = 0,
    encoder: str = "auto",
    pause_event: threading.Event | None = None,
    stop_event: threading.Event | None = None,
    progress_cb=None,
) -> Path:
    """Cut a single segment in either 'full' (UTUH) or parallel '310' (take/skip) mode."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("ffmpeg tidak ditemukan di PATH maupun folder tools/ffmpeg.")

    src = Path(video_path)
    if not src.is_file():
        raise FileNotFoundError(f"File video sumber tidak ditemukan: {src}")

    s_sec = segment.start_seconds
    e_sec = segment.end_seconds
    if s_sec is None or e_sec is None or e_sec <= s_sec:
        raise ValueError(f"{segment.label}: rentang timestamp tidak valid ({segment.start} -> {segment.end}).")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = out_dir / f"{segment.file_stem}.mp4"
    active_encoder = resolve_video_encoder(encoder)

    if not _wait_if_paused(pause_event, stop_event):
        raise InterruptedError("Proses dihentikan.")

    if segment.cut_mode == "full":
        dur = e_sec - s_sec
        if progress_cb:
            progress_cb(15)
        if fast_copy_full:
            cmd = [
                ffmpeg, "-y",
                "-ss", f"{s_sec:.3f}",
                "-i", str(src),
                "-t", f"{dur:.3f}",
                "-c", "copy",
                "-movflags", "+faststart",
                "-avoid_negative_ts", "make_zero",
                str(out_mp4),
            ]
            _run_ffmpeg(cmd, stop_event=stop_event)
        else:
            enc_args = build_video_encode_args(active_encoder, crf=crf, preset=preset)
            cmd = [
                ffmpeg, "-y",
                "-ss", f"{s_sec:.3f}",
                "-i", str(src),
                "-t", f"{dur:.3f}",
                *enc_args,
                "-c:a", "aac",
                "-movflags", "+faststart",
                "-avoid_negative_ts", "make_zero",
                str(out_mp4),
            ]
            try:
                _run_ffmpeg(cmd, stop_event=stop_event)
            except RuntimeError:
                if active_encoder != "libx264":
                    fb_args = build_video_encode_args("libx264", crf=crf, preset=preset)
                    fb_cmd = [
                        ffmpeg, "-y",
                        "-ss", f"{s_sec:.3f}",
                        "-i", str(src),
                        "-t", f"{dur:.3f}",
                        *fb_args,
                        "-c:a", "aac",
                        "-movflags", "+faststart",
                        "-avoid_negative_ts", "make_zero",
                        str(out_mp4),
                    ]
                    _run_ffmpeg(fb_cmd, stop_event=stop_event)
                else:
                    raise

        if not out_mp4.is_file() or out_mp4.stat().st_size == 0:
            raise RuntimeError(f"Output video kosong untuk {segment.file_stem}.")
        if progress_cb:
            progress_cb(100)
        return out_mp4

    # 3/10 mode with parallel chunk workers
    chunks = compute_310_chunks(s_sec, e_sec, take_sec=take_sec, skip_sec=skip_sec)
    if not chunks:
        raise ValueError(f"{segment.label}: rentang terlalu pendek untuk pola 3/10.")

    tmp_dir = out_dir / f"_tmp_{segment.file_stem}"
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    max_workers = int(workers) if workers and int(workers) > 0 else get_recommended_workers()
    max_workers = max(1, min(max_workers, len(chunks)))
    cpus = os.cpu_count() or 4
    threads_per_worker = max(2, cpus // max_workers) if max_workers > 1 else 0
    audio_flags = ["-an"] if mute_310_audio else ["-c:a", "aac"]

    def _encode_chunk(idx: int, c_start: float, c_dur: float) -> tuple[int, Path | None]:
        if not _wait_if_paused(pause_event, stop_event):
            raise InterruptedError("Proses dihentikan.")
        chunk_file = tmp_dir / f"chunk_{idx:04d}.mp4"
        enc_args = build_video_encode_args(
            active_encoder, crf=crf, preset=preset, threads_per_worker=threads_per_worker
        )
        cmd = [
            ffmpeg, "-y",
            "-ss", f"{c_start:.3f}",
            "-i", str(src),
            "-t", f"{c_dur:.3f}",
            *enc_args,
            *audio_flags,
            "-avoid_negative_ts", "make_zero",
            str(chunk_file),
        ]
        try:
            _run_ffmpeg(cmd, stop_event=stop_event)
        except RuntimeError:
            if active_encoder != "libx264":
                fb_args = build_video_encode_args(
                    "libx264", crf=crf, preset=preset, threads_per_worker=threads_per_worker
                )
                fb_cmd = [
                    ffmpeg, "-y",
                    "-ss", f"{c_start:.3f}",
                    "-i", str(src),
                    "-t", f"{c_dur:.3f}",
                    *fb_args,
                    *audio_flags,
                    "-avoid_negative_ts", "make_zero",
                    str(chunk_file),
                ]
                _run_ffmpeg(fb_cmd, stop_event=stop_event)
            else:
                raise
        if chunk_file.is_file() and chunk_file.stat().st_size > 0:
            return idx, chunk_file
        return idx, None

    try:
        total_chunks = len(chunks)
        chunk_map: dict[int, Path] = {}
        done_count = 0

        if max_workers == 1:
            for idx, (c_start, c_dur) in enumerate(chunks):
                c_idx, c_path = _encode_chunk(idx, c_start, c_dur)
                if c_path is not None:
                    chunk_map[c_idx] = c_path
                done_count += 1
                if progress_cb:
                    progress_cb(int((done_count / total_chunks) * 90))
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = [
                    pool.submit(_encode_chunk, idx, c_start, c_dur)
                    for idx, (c_start, c_dur) in enumerate(chunks)
                ]
                for fut in as_completed(futures):
                    c_idx, c_path = fut.result()
                    if c_path is not None:
                        chunk_map[c_idx] = c_path
                    done_count += 1
                    if progress_cb:
                        progress_cb(int((done_count / total_chunks) * 90))

        chunk_paths = [chunk_map[i] for i in sorted(chunk_map)]
        if not chunk_paths:
            raise RuntimeError(f"Tidak ada chunk yang berhasil dibuat untuk {segment.file_stem}.")

        if len(chunk_paths) == 1:
            _run_ffmpeg([
                ffmpeg, "-y",
                "-i", str(chunk_paths[0]),
                "-c", "copy",
                "-movflags", "+faststart",
                str(out_mp4),
            ], stop_event=stop_event)
        else:
            concat_list = tmp_dir / "concat.txt"
            concat_lines = [f"file '{p.name}'" for p in chunk_paths]
            concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
            try:
                _run_ffmpeg([
                    ffmpeg, "-y",
                    "-f", "concat", "-safe", "0",
                    "-i", str(concat_list),
                    "-c", "copy",
                    "-movflags", "+faststart",
                    str(out_mp4),
                ], stop_event=stop_event)
            except RuntimeError:
                fb_args = build_video_encode_args("libx264", crf=crf, preset=preset)
                _run_ffmpeg([
                    ffmpeg, "-y",
                    "-f", "concat", "-safe", "0",
                    "-i", str(concat_list),
                    *fb_args,
                    *audio_flags,
                    "-movflags", "+faststart",
                    str(out_mp4),
                ], stop_event=stop_event)

        if not out_mp4.is_file() or out_mp4.stat().st_size == 0:
            raise RuntimeError(f"Gagal menggabungkan klip {segment.file_stem}.")
        if progress_cb:
            progress_cb(100)
        return out_mp4
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def cut_all_segments(
    segments: list[TimestampSegment],
    video_path: str | Path,
    output_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    crf: int = 23,
    preset: str = "fast",
    mute_310_audio: bool = False,
    fast_copy_full: bool = True,
    workers: int = 0,
    encoder: str = "auto",
    overwrite: bool = False,
    pause_event: threading.Event | None = None,
    stop_event: threading.Event | None = None,
    segment_cb=None,
) -> list[TimestampSegment]:
    """Process all enabled segments sequentially with parallel chunk encoding and pause/stop support."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for seg in segments:
        if not seg.enabled:
            continue
        if stop_event and stop_event.is_set():
            break
        if not _wait_if_paused(pause_event, stop_event):
            break

        expected_out = out_dir / f"{seg.file_stem}.mp4"
        if not overwrite and seg.status == "SELESAI" and expected_out.is_file():
            seg.output_video = str(expected_out)
            if segment_cb:
                segment_cb(seg)
            continue

        seg.status = "PROSES"
        seg.error = ""
        if segment_cb:
            segment_cb(seg)

        try:
            out_path = cut_segment(
                segment=seg,
                video_path=video_path,
                output_dir=out_dir,
                take_sec=take_sec,
                skip_sec=skip_sec,
                crf=crf,
                preset=preset,
                mute_310_audio=mute_310_audio,
                fast_copy_full=fast_copy_full,
                workers=workers,
                encoder=encoder,
                pause_event=pause_event,
                stop_event=stop_event,
            )
            seg.output_video = str(out_path)
            seg.status = "SELESAI"
        except InterruptedError:
            seg.status = "STOP"
            if segment_cb:
                segment_cb(seg)
            break
        except Exception as exc:
            seg.status = "GAGAL"
            seg.error = str(exc)

        if segment_cb:
            segment_cb(seg)

    return segments


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JIMAT 310 - Pemotong Video Dual-Mode Berbasis Timestamp")
    parser.add_argument("--input", "--assets", dest="input_dir", help="Folder input 01_INPUT (default: auto-detect)")
    parser.add_argument("--manifest", help="Path file timestamps_validated.json")
    parser.add_argument("--video", help="Path file video sumber (.mp4)")
    parser.add_argument("--output-dir", help="Folder output klip video (default: 02_OUTPUT_CAPCUT/<video>/01_VIDEO_CLIPS)")
    parser.add_argument("--take", type=float, default=3.0, help="Durasi ambil (detik) untuk mode 3/10")
    parser.add_argument("--skip", type=float, default=10.0, help="Durasi skip (detik) untuk mode 3/10")
    parser.add_argument("--crf", type=int, default=23, help="Nilai CRF x264 / CQ")
    parser.add_argument("--preset", default="fast", help="Preset x264")
    parser.add_argument("--workers", type=int, default=0, help="Jumlah worker paralel chunk (0 = otomatis)")
    parser.add_argument("--encoder", default="auto", choices=["auto", "libx264", "h264_nvenc", "h264_qsv", "h264_amf"], help="Encoder video")
    parser.add_argument("--mute-310", action="store_true", help="Bisukan audio asli pada klip mode 3/10")
    parser.add_argument("--reencode-full", action="store_true", help="Re-encode klip UTUH (lebih presisi, lebih lambat)")
    parser.add_argument("--no-visual-gaps", action="store_true", help="Abaikan celah visual/dialog jika ekstraksi ulang")
    parser.add_argument("--overwrite", action="store_true", help="Timpa klip video yang sudah ada")
    parser.add_argument("--dry-run", action="store_true", help="Tampilkan rencana pemotongan tanpa mengeksekusi ffmpeg")
    args = parser.parse_args(argv)

    input_dir = Path(args.input_dir) if args.input_dir else get_shared_assets_dir()
    videos = [Path(args.video)] if args.video else list_video_files(input_dir)
    if not videos or not videos[0].is_file():
        print(f"[ERROR] File video tidak ditemukan di folder 01_INPUT: {input_dir}")
        return 1
    video_path = videos[0]
    project_dir = get_default_capcut_root(video_path)
    video_out_dir = Path(args.output_dir) if args.output_dir else (project_dir / "01_VIDEO_CLIPS")
    audio_out_dir = project_dir / "02_AUDIO_VO"

    manifest_path = Path(args.manifest) if args.manifest else (project_dir / "timestamps_validated.json")
    script_path = ""
    outro_text = ""

    if manifest_path.is_file():
        data = load_manifest(manifest_path)
        segments = data.get("segments", [])
        script_path = data.get("script_path", "")
        outro_text = data.get("outro_text", "")
        print(f"[MANIFEST] Menggunakan {manifest_path}")
    else:
        scripts = list_script_files(input_dir)
        if not scripts or not scripts[0].is_file():
            print(f"[ERROR] Tidak ada manifest maupun skrip di folder 01_INPUT: {input_dir}")
            return 1
        script_path = str(scripts[0])
        raw, fmt = load_script_with_format(scripts[0])
        ext_res = extract_timestamps_auto(raw, source_format=fmt, include_visual_gaps=not args.no_visual_gaps)
        segments, outro_text = ext_res.segments, ext_res.outro_text
        print(f"[AUTO-EXTRACT] {scripts[0]} (Format: {ext_res.detected_format})")

    video_dur = probe_video_duration(video_path)
    validation = validate_segments(segments, video_duration_sec=video_dur, take_sec=args.take, skip_sec=args.skip)
    eff_workers = args.workers if args.workers > 0 else get_recommended_workers()
    eff_encoder = resolve_video_encoder(args.encoder)
    print(f"[VIDEO]  {video_path}")
    if video_dur is not None:
        print(f"[DURASI] {format_seconds(video_dur)} ({video_dur:.1f}s)")
    print(f"[ENGINE] Encoder: {eff_encoder} | Workers paralel: {eff_workers}")
    print(f"[VALIDASI] {validation.summary}")

    if not validation.is_valid:
        print("\n[GATE TERKUNCI] Timestamp belum valid! Jalankan JIMATTIMESTAMP.bat terlebih dahulu untuk memperbaiki:")
        for err in validation.errors:
            print(f"  - {err.message}")
        return 2

    plan = build_cut_plan(
        segments=segments,
        video_path=video_path,
        output_dir=video_out_dir,
        take_sec=args.take,
        skip_sec=args.skip,
        crf=args.crf,
        preset=args.preset,
        mute_310_audio=args.mute_310,
        fast_copy_full=not args.reencode_full,
        encoder=eff_encoder,
    )

    n_310 = sum(1 for item in plan if item["cut_mode"] == "310")
    n_full = sum(1 for item in plan if item["cut_mode"] == "full")
    print(f"[RENCANA] {len(plan)} klip ({n_310} mode 3/10, {n_full} mode UTUH visual/dialog)")
    print(f"[OUTPUT]  {video_out_dir}")

    if args.dry_run:
        for idx, item in enumerate(plan, start=1):
            note_part = f" | {item['editor_note']}" if item["editor_note"] else ""
            print(
                f"  [{idx:02d}] {item['file_stem']}.mp4 | {item['cut_mode'].upper():4s} | "
                f"{item['start']} -> {item['end']} | est ~{item['estimated_seconds']:.1f}s "
                f"({item['chunk_count']} chunk){note_part}"
            )
        print(f"\n[DRY-RUN] Siap memotong {len(plan)} klip video.")
        return 0

    if not find_ffmpeg():
        print("[ERROR] ffmpeg tidak ditemukan di PATH! Install ffmpeg terlebih dahulu lalu ulangi.")
        return 1

    if not manifest_path.is_file():
        save_manifest(
            project_dir=project_dir,
            segments=segments,
            validation=validation,
            script_path=script_path,
            video_path=str(video_path),
            video_duration_sec=video_dur,
            include_visual_gaps=not args.no_visual_gaps,
            outro_text=outro_text,
        )

    def _on_seg(seg: TimestampSegment):
        if seg.status == "PROSES":
            print(f"[CUT] {seg.file_stem}.mp4 ({seg.cut_mode.upper()}) {seg.start} -> {seg.end} ...")
        elif seg.status == "SELESAI":
            print(f"  [OK] {seg.output_video}")
        elif seg.status == "GAGAL":
            print(f"  [GAGAL] {seg.file_stem}: {seg.error}")

    cut_all_segments(
        segments=segments,
        video_path=video_path,
        output_dir=video_out_dir,
        take_sec=args.take,
        skip_sec=args.skip,
        crf=args.crf,
        preset=args.preset,
        mute_310_audio=args.mute_310,
        fast_copy_full=not args.reencode_full,
        workers=eff_workers,
        encoder=eff_encoder,
        overwrite=args.overwrite,
        segment_cb=_on_seg,
    )

    from core.capcut_packager import write_capcut_summary
    summary_path = write_capcut_summary(
        project_dir=project_dir,
        segments=segments,
        video_dir=video_out_dir,
        audio_dir=audio_out_dir,
        script_path=script_path,
        video_path=str(video_path),
        take_sec=args.take,
        skip_sec=args.skip,
        probe_video=True,
    )
    print(f"\n[SELESAI] Ringkasan CapCut diperbarui: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
