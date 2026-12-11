from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime
import io
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading
import wave

import numpy as np
import soundfile as sf

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from core.crash_guard import write_text_atomic
from core.pause_parser import parse_pause_markers
from core.timestamp_engine import TimestampSegment, clean_narration
from core.video_cutter import (
    _CombinedStop,
    _run_ffmpeg,
    build_video_encode_args,
    find_ffmpeg,
    get_recommended_workers,
    probe_video_duration,
    probe_video_info,
    resolve_video_encoder,
)

_WAV_DUR_CACHE: OrderedDict[tuple[str, int, int], float] = OrderedDict()
_WAV_LOCK = threading.Lock()
_AUDIO_PART_RE = re.compile(r"^Part_0*(\d+)([A-Z]*)\.wav$", re.IGNORECASE)


def read_wav_duration(path: str | Path) -> float | None:
    """Read WAV duration in seconds using bounded LRU cached stdlib wave reader."""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        st = p.stat()
        key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        return None

    with _WAV_LOCK:
        cached = _WAV_DUR_CACHE.get(key)
        if cached is not None:
            _WAV_DUR_CACHE.move_to_end(key)
            return cached

    try:
        with wave.open(str(p), "rb") as wf:
            rate = wf.getframerate()
            frames = wf.getnframes()
            if rate <= 0:
                return None
            dur = frames / float(rate)
        with _WAV_LOCK:
            _WAV_DUR_CACHE[key] = dur
            _WAV_DUR_CACHE.move_to_end(key)
            while len(_WAV_DUR_CACHE) > 1024:
                _WAV_DUR_CACHE.popitem(last=False)
        return dur
    except Exception:
        return None


def _index_audio_directory(audio_dir: Path) -> dict[int, list[Path]]:
    """Single-pass O(M) indexing of Part_NNN[suffix].wav files by part number."""
    index: dict[int, list[tuple[str, Path]]] = {}
    if not audio_dir.is_dir():
        return {}
    for p in audio_dir.iterdir():
        if not p.is_file():
            continue
        m = _AUDIO_PART_RE.match(p.name)
        if not m:
            continue
        pnum = int(m.group(1))
        suffix = m.group(2).upper()
        index.setdefault(pnum, []).append((suffix, p))

    out: dict[int, list[Path]] = {}
    for pnum, items in index.items():
        items.sort(key=lambda item: (0 if item[0] == "" else 1, item[0]))
        out[pnum] = [item[1] for item in items]
    return out


def find_audio_parts_for_segment(part_number: int, audio_dir: Path) -> list[Path]:
    """Find Part_NNN.wav and optional split sub-parts Part_NNNA.wav, Part_NNNB.wav, ..."""
    return _index_audio_directory(audio_dir).get(part_number, [])


def build_capcut_rows(
    segments: list[TimestampSegment],
    video_dir: str | Path,
    audio_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    speed: float = 1.0,
    probe_video: bool = False,
) -> list[dict]:
    """Build chronological CapCut alignment rows in a single O(N + M) pass."""
    v_dir = Path(video_dir)
    a_dir = Path(audio_dir)

    video_index: dict[str, Path] = {}
    if v_dir.is_dir():
        for p in v_dir.iterdir():
            if p.is_file() and p.suffix.lower() == ".mp4":
                video_index[p.name.lower()] = p

    audio_index = _index_audio_directory(a_dir)

    probed_durations: dict[str, float | None] = {}
    if probe_video and video_index:
        needed_paths: list[tuple[str, Path]] = []
        seen_names: set[str] = set()
        for seg in segments:
            if not seg.enabled:
                continue
            ename = f"{seg.file_stem}.mp4".lower()
            if ename in video_index and ename not in seen_names:
                seen_names.add(ename)
                needed_paths.append((ename, video_index[ename]))
        if len(needed_paths) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(needed_paths))) as pool:
                fut_map = {pool.submit(probe_video_duration, vp): ename for ename, vp in needed_paths}
                for fut in as_completed(fut_map):
                    ename = fut_map[fut]
                    try:
                        probed_durations[ename] = fut.result()
                    except Exception:
                        probed_durations[ename] = None
        elif len(needed_paths) == 1:
            ename, vp = needed_paths[0]
            probed_durations[ename] = probe_video_duration(vp)

    rows: list[dict] = []

    for seg in segments:
        if not seg.enabled:
            continue

        expected_name = f"{seg.file_stem}.mp4"
        expected_key = expected_name.lower()
        video_file = video_index.get(expected_key, v_dir / expected_name)
        video_exists = expected_key in video_index
        est_vid_dur = seg.estimated_clip_seconds(take_sec=take_sec, skip_sec=skip_sec)
        actual_vid_dur = probed_durations.get(expected_key) if (probe_video and video_exists) else None
        vid_dur = actual_vid_dur if actual_vid_dur is not None else est_vid_dur

        if seg.kind == "visual_gap":
            audio_files: list[Path] = []
            audio_display = "-"
            vo_dur = 0.0
            vo_exists = True
            vo_actual = False
        else:
            audio_files = audio_index.get(seg.part_number, [])
            vo_exists = len(audio_files) > 0
            if vo_exists:
                audio_display = ", ".join(p.name for p in audio_files)
                durs = [read_wav_duration(p) for p in audio_files]
                valid_durs = [d for d in durs if d is not None]
                if valid_durs:
                    vo_dur = sum(valid_durs)
                    vo_actual = True
                else:
                    vo_dur = seg.estimated_vo_seconds(speed=speed)
                    vo_actual = False
            else:
                audio_display = f"{seg.file_stem}.wav"
                vo_dur = seg.estimated_vo_seconds(speed=speed)
                vo_actual = False

        if seg.kind == "visual_gap":
            sync_status = "Siap (Klip Visual/Dialog)" if video_exists else "Menunggu Video"
        else:
            if video_exists and vo_exists:
                if vo_dur > 0 and vid_dur < vo_dur * 0.75:
                    sync_status = "Video < VO (Perlu cek di CapCut)"
                else:
                    sync_status = "Siap CapCut"
            elif video_exists and not vo_exists:
                sync_status = "Menunggu VO"
            elif not video_exists and vo_exists:
                sync_status = "Menunggu Video"
            else:
                sync_status = "Menunggu Video & VO"

        rows.append(
            {
                "file_stem": seg.file_stem,
                "label": seg.label,
                "kind": seg.kind,
                "cut_mode": seg.cut_mode,
                "start": seg.start,
                "end": seg.end,
                "video_file": expected_name,
                "video_path": str(video_file),
                "video_exists": video_exists,
                "video_duration": round(vid_dur, 1),
                "video_duration_exact": float(vid_dur),
                "video_duration_is_actual": actual_vid_dur is not None,
                "audio_files": [str(p) for p in audio_files],
                "audio_display": audio_display,
                "vo_exists": vo_exists if seg.kind == "narration" else False,
                "vo_duration": round(vo_dur, 1),
                "vo_duration_exact": float(vo_dur),
                "vo_duration_is_actual": vo_actual,
                "editor_note": seg.editor_note,
                "sync_status": sync_status,
            }
        )

    return rows


def write_capcut_csv(
    project_dir: str | Path,
    segments: list[TimestampSegment],
    video_dir: str | Path,
    audio_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    speed: float = 1.0,
    probe_video: bool = False,
) -> Path:
    """Export chronological CapCut alignment table to UTF-8 BOM CSV (Excel-friendly)."""
    proj = Path(project_dir)
    proj.mkdir(parents=True, exist_ok=True)
    rows = build_capcut_rows(
        segments=segments,
        video_dir=video_dir,
        audio_dir=audio_dir,
        take_sec=take_sec,
        skip_sec=skip_sec,
        speed=speed,
        probe_video=probe_video,
    )
    csv_path = proj / "CAPCUT_SUMMARY.csv"
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "No", "Klip Video", "Video Siap", "Mode", "Start", "End",
        "Durasi Klip (s)", "Audio VO", "VO Siap", "Durasi VO (s)",
        "Catatan Editor", "Status Sinkronisasi",
    ])
    for idx, r in enumerate(rows, start=1):
        writer.writerow([
            idx,
            r["video_file"],
            "YA" if r["video_exists"] else "BELUM",
            "UTUH" if r["cut_mode"] == "full" else f"3/10 ({take_sec:.0f}/{skip_sec:.0f})",
            r["start"],
            r["end"],
            r["video_duration"],
            r["audio_display"],
            "YA" if r["vo_exists"] else ("-" if r["kind"] == "visual_gap" else "BELUM"),
            r["vo_duration"] if r["kind"] == "narration" else 0,
            r["editor_note"],
            r["sync_status"],
        ])
    return write_text_atomic(csv_path, buf.getvalue(), encoding="utf-8-sig")


def _format_srt_ts(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000)))
    h = ms_total // 3_600_000
    m = (ms_total % 3_600_000) // 60_000
    s = (ms_total % 60_000) // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _split_caption_lines(text: str, max_words: int = 7) -> list[str]:
    """Break narration text into short, readable 5-7 word CapCut subtitle cues."""
    clean = re.sub(r"\s+", " ", str(text or "").strip())
    if not clean:
        return []
    clauses = [c.strip() for c in re.split(r"(?<=[.!?,;:])\s+", clean) if c.strip()]
    cues: list[str] = []
    limit = max(3, int(max_words))
    for clause in clauses:
        words = clause.split()
        if len(words) <= limit:
            if cues and len(cues[-1].split()) + len(words) <= limit and not cues[-1].endswith((".", "!", "?")):
                cues[-1] = f"{cues[-1]} {clause}"
            else:
                cues.append(clause)
        else:
            for i in range(0, len(words), limit):
                piece = " ".join(words[i:i + limit]).strip()
                if piece:
                    cues.append(piece)
    return cues


def _row_exact_vid_dur(r: dict) -> float:
    val = r.get("video_duration_exact")
    if val is None:
        val = r.get("video_duration")
    return max(0.0, float(val or 0.0))


def _row_exact_vo_dur(r: dict) -> float:
    val = r.get("vo_duration_exact")
    if val is None:
        val = r.get("vo_duration")
    return max(0.0, float(val or 0.0))


def write_capcut_srt(
    project_dir: str | Path,
    segments: list[TimestampSegment],
    video_dir: str | Path,
    audio_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    speed: float = 1.0,
    max_words_per_cue: int = 7,
    probe_video: bool = True,
) -> Path:
    """Generate chronological CAPCUT_SUBTITLES.srt aligned to exact clip and VO durations."""
    proj = Path(project_dir)
    proj.mkdir(parents=True, exist_ok=True)
    rows = build_capcut_rows(
        segments=segments,
        video_dir=video_dir,
        audio_dir=audio_dir,
        take_sec=take_sec,
        skip_sec=skip_sec,
        speed=speed,
        probe_video=probe_video,
    )
    seg_by_stem = {s.file_stem: s for s in segments if s.enabled}

    srt_blocks: list[str] = []
    cue_idx = 1
    cursor = 0.0
    last_cue_end = 0.0

    for r in rows:
        vid_dur = _row_exact_vid_dur(r)
        if r["kind"] == "visual_gap":
            cursor += vid_dur
            continue

        vo_dur = _row_exact_vo_dur(r)
        slot_dur = vid_dur if vid_dur > 0 else vo_dur
        seg = seg_by_stem.get(r["file_stem"])
        raw_narration = clean_narration(seg.text) if seg else ""
        if not raw_narration or vo_dur <= 0.1:
            cursor += slot_dur
            continue

        parsed = parse_pause_markers(raw_narration)
        items: list[tuple[str, object]] = []
        total_pause = 0.0
        total_chars = 0
        for kind, val in parsed:
            if kind == "pause":
                p_dur = max(0.0, float(val))
                total_pause += p_dur
                items.append(("pause", p_dur))
            else:
                cues = _split_caption_lines(str(val), max_words=max_words_per_cue)
                for cue in cues:
                    total_chars += max(1, len(cue))
                    items.append(("cue", cue))

        if total_chars == 0:
            cursor += slot_dur
            continue

        effective_dur = min(vo_dur, slot_dur) if slot_dur > 0 else vo_dur
        scale_pause = 1.0
        if total_pause >= effective_dur * 0.75 and total_pause > 0:
            scale_pause = (effective_dur * 0.4) / total_pause
        speech_budget = max(0.35, effective_dur - total_pause * scale_pause)

        part_pos = max(cursor, last_cue_end)
        max_end = cursor + slot_dur
        for kind, val in items:
            if kind == "pause":
                part_pos = min(max_end, part_pos + float(val) * scale_pause)
                continue
            cue_txt = str(val)
            frac = max(1, len(cue_txt)) / total_chars
            dur = max(0.30, speech_budget * frac)
            c_start = max(part_pos, last_cue_end)
            c_end = min(max_end, c_start + dur)
            if c_end - c_start >= 0.15:
                srt_blocks.append(
                    f"{cue_idx}\n{_format_srt_ts(c_start)} --> {_format_srt_ts(c_end)}\n{cue_txt}\n"
                )
                cue_idx += 1
                last_cue_end = c_end
            part_pos = max(part_pos, c_end)

        cursor += slot_dur

    srt_path = proj / "CAPCUT_SUBTITLES.srt"
    return write_text_atomic(srt_path, "\n".join(srt_blocks), encoding="utf-8")


def write_capcut_summary(
    project_dir: str | Path,
    segments: list[TimestampSegment],
    video_dir: str | Path,
    audio_dir: str | Path,
    script_path: str = "",
    video_path: str = "",
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    speed: float = 1.0,
    probe_video: bool = False,
) -> Path:
    """Create 01_VIDEO_CLIPS, 02_AUDIO_VO, and CAPCUT_SUMMARY.md."""
    proj = Path(project_dir)
    v_dir = Path(video_dir)
    a_dir = Path(audio_dir)
    proj.mkdir(parents=True, exist_ok=True)
    v_dir.mkdir(parents=True, exist_ok=True)
    a_dir.mkdir(parents=True, exist_ok=True)

    rows = build_capcut_rows(
        segments=segments,
        video_dir=v_dir,
        audio_dir=a_dir,
        take_sec=take_sec,
        skip_sec=skip_sec,
        speed=speed,
        probe_video=probe_video,
    )

    total_vid = len(rows)
    ready_vid = sum(1 for r in rows if r["video_exists"])
    nar_rows = [r for r in rows if r["kind"] == "narration"]
    total_vo = len(nar_rows)
    ready_vo = sum(1 for r in nar_rows if r["vo_exists"])
    total_est_vid = sum(r["video_duration"] for r in rows)
    total_est_vo = sum(r["vo_duration"] for r in nar_rows)

    lines = [
        "# CAPCUT SUMMARY - JIMAT STUDIO",
        "",
        f"- **Dibuat**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **Video Sumber**: `{video_path or '-'}`",
        f"- **Skrip Sumber**: `{script_path or '-'}`",
        f"- **Folder Klip Video**: `{v_dir}` ({ready_vid}/{total_vid} tersedia)",
        f"- **Folder Audio VO**: `{a_dir}` ({ready_vo}/{total_vo} bagian tersedia)",
        f"- **Total Estimasi/Durasi Klip Video**: ~{total_est_vid:.1f} detik ({total_est_vid / 60:.1f} menit)",
        f"- **Total Estimasi/Durasi Audio VO**: ~{total_est_vo:.1f} detik ({total_est_vo / 60:.1f} menit)",
        "",
        "## Urutan Timeline CapCut (Kronologis)",
        "",
        "| # | Klip Video | Mode | Timestamp | Durasi Klip | Audio VO | Durasi VO | Catatan Editor | Status |",
        "|---:|---|---|---|---:|---|---:|---|---|",
    ]

    for idx, r in enumerate(rows, start=1):
        vid_prefix = "" if r["video_duration_is_actual"] else "~"
        vid_txt = f"{vid_prefix}{r['video_duration']:.1f}s"
        if r["kind"] == "visual_gap":
            vo_txt = "-"
        else:
            vo_prefix = "" if r["vo_duration_is_actual"] else "~"
            vo_txt = f"{vo_prefix}{r['vo_duration']:.1f}s"
        note = (r["editor_note"] or "-").replace("|", "/")
        mode_lbl = "UTUH (Visual/Dialog)" if r["cut_mode"] == "full" else f"3/10 ({take_sec:.0f}s/{skip_sec:.0f}s)"
        lines.append(
            f"| {idx} | `{r['video_file']}` | {mode_lbl} | `{r['start']} -> {r['end']}` | "
            f"{vid_txt} | `{r['audio_display']}` | {vo_txt} | {note} | {r['sync_status']} |"
        )

    lines.extend([
        "",
        "## Checklist Editing di CapCut",
        "",
        "1. **Import Folder**: Drag seluruh isi `01_VIDEO_CLIPS/` ke track Video utama CapCut (urutan `Part_001.mp4`, `Part_002.mp4`, `Part_002_VISUAL.mp4`, ... otomatis kronologis).",
        "2. **Gabungkan Video + VO**: Drag seluruh isi `02_AUDIO_VO/` ke track Audio di bawah klip `Part_XXX.mp4` yang sesuai nomornya.",
        "3. **Sisipkan Visual/Dialog**: Klip `Part_XXX_VISUAL.mp4` sudah dipotong utuh dengan audio film asli (cek kolom *Catatan Editor* di atas untuk dialog/momen pentingnya).",
        "4. **Editing Final & Subtitle**: Tambahkan transisi, penyesuaian volume BGM/dialog, efek visual, serta import `CAPCUT_SUBTITLES.srt` bila Anda mengekspor subtitle otomatis.",
        "5. **Review Final -> Export Video Final**: Periksa sinkronisasi dari awal sampai akhir sebelum export.",
        "",
    ])

    summary_path = proj / "CAPCUT_SUMMARY.md"
    return write_text_atomic(summary_path, "\n".join(lines), encoding="utf-8")


def _read_mono_float32(path: Path, target_sr: int) -> np.ndarray | None:
    """Read an audio file as mono float32 resampled to target_sr."""
    if not path.is_file():
        return None
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=False)
    except Exception:
        return None
    arr = np.asarray(data, dtype=np.float32)
    if arr.size == 0:
        return np.zeros(0, dtype=np.float32)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=1, dtype=np.float32)
    if int(sr) != int(target_sr) and arr.size > 0:
        import librosa

        arr = librosa.resample(arr, orig_sr=int(sr), target_sr=int(target_sr)).astype(np.float32, copy=False)
    return arr


def _write_wav_atomic(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    """Atomically write mono float32 audio as 16-bit PCM WAV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp.wav", dir=str(path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        clipped = np.clip(samples, -1.0, 1.0)
        sf.write(str(tmp_path), clipped, int(sample_rate), subtype="PCM_16", format="WAV")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _write_silence_blocks(wf: sf.SoundFile, n_samples: int, sr: int) -> None:
    remaining = max(0, int(n_samples))
    if remaining <= 0:
        return
    block_size = min(max(1, int(sr)), remaining)
    zeros = np.zeros(block_size, dtype=np.float32)
    while remaining > 0:
        step = min(block_size, remaining)
        wf.write(zeros[:step])
        remaining -= step


def _write_audio_clipped(wf: sf.SoundFile, samples: np.ndarray) -> None:
    if samples.size == 0:
        return
    peak = float(np.max(np.abs(samples)))
    if peak > 0.98:
        samples = samples * (0.98 / peak)
    wf.write(np.clip(samples, -1.0, 1.0).astype(np.float32, copy=False))


def export_master_vo_track(
    project_dir: str | Path,
    segments: list[TimestampSegment],
    video_dir: str | Path,
    audio_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    speed: float = 1.0,
    sample_rate: int = 48000,
    probe_video: bool = True,
) -> tuple[Path, dict]:
    """Stream-assemble CAPCUT_MASTER_VO.wav (<15 MB RAM) aligned to exact clip durations."""
    proj = Path(project_dir)
    proj.mkdir(parents=True, exist_ok=True)
    sr = int(sample_rate)
    rows = build_capcut_rows(
        segments=segments,
        video_dir=video_dir,
        audio_dir=audio_dir,
        take_sec=take_sec,
        skip_sec=skip_sec,
        speed=speed,
        probe_video=probe_video,
    )

    slots: list[tuple[dict, float, float]] = []
    cursor = 0.0
    for r in rows:
        vid_dur = _row_exact_vid_dur(r)
        vo_dur = _row_exact_vo_dur(r)
        slot_dur = vid_dur if vid_dur > 0 else vo_dur
        slots.append((r, cursor, slot_dur))
        cursor += slot_dur

    placed_parts: list[str] = []
    missing_parts: list[str] = []
    overflow_parts: list[str] = []

    wav_path = proj / "CAPCUT_MASTER_VO.wav"
    fd, tmp_name = tempfile.mkstemp(prefix=".CAPCUT_MASTER_VO_", suffix=".tmp.wav", dir=str(proj))
    os.close(fd)
    tmp_path = Path(tmp_name)
    written_samples = 0

    try:
        with sf.SoundFile(str(tmp_path), mode="w", samplerate=sr, channels=1, subtype="PCM_16", format="WAV") as wf:
            for idx, (r, start_sec, slot_dur) in enumerate(slots):
                if r["kind"] == "visual_gap":
                    continue

                stem = r["file_stem"]
                audio_files = [Path(p) for p in (r.get("audio_files") or [])]
                chunks: list[np.ndarray] = []
                for af in audio_files:
                    arr = _read_mono_float32(af, sr)
                    if arr is not None and arr.size > 0:
                        chunks.append(arr)

                if not chunks:
                    missing_parts.append(stem)
                    continue

                vo_audio = np.concatenate(chunks) if len(chunks) > 1 else chunks[0].copy()
                start_sample = max(0, int(round(start_sec * sr)))
                slot_end_sample = max(start_sample, int(round((start_sec + slot_dur) * sr)))
                slot_samples = slot_end_sample - start_sample
                has_next = idx < len(slots) - 1

                if has_next and vo_audio.size > slot_samples:
                    overflow_parts.append(stem)
                    if slot_samples <= 0:
                        placed_parts.append(stem)
                        continue
                    vo_audio = vo_audio[:slot_samples].copy()
                    fade_len = min(int(round(0.020 * sr)), vo_audio.size)
                    if fade_len > 0:
                        fade = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fade_len, dtype=np.float32)))
                        vo_audio[-fade_len:] *= fade

                if start_sample > written_samples:
                    _write_silence_blocks(wf, start_sample - written_samples, sr)
                    written_samples = start_sample
                elif start_sample < written_samples:
                    skip_n = written_samples - start_sample
                    if skip_n >= vo_audio.size:
                        placed_parts.append(stem)
                        continue
                    vo_audio = vo_audio[skip_n:]

                _write_audio_clipped(wf, vo_audio)
                written_samples += vo_audio.size
                placed_parts.append(stem)

            total_target = max(written_samples, int(round(cursor * sr)))
            if total_target > written_samples:
                _write_silence_blocks(wf, total_target - written_samples, sr)
                written_samples = total_target

        os.replace(tmp_path, wav_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    stats = {
        "total_duration": round(written_samples / float(sr), 3) if sr > 0 else 0.0,
        "placed_parts": placed_parts,
        "missing_parts": missing_parts,
        "overflow_parts": overflow_parts,
    }
    return wav_path, stats


def _escape_concat_path(path: Path) -> str:
    """Format a path safely for FFmpeg concat demuxer list files."""
    return str(path.resolve()).replace("\\", "/").replace("'", "'\\''")


def render_rough_cut_preview(
    project_dir: str | Path,
    segments: list[TimestampSegment],
    video_dir: str | Path,
    audio_dir: str | Path,
    take_sec: float = 3.0,
    skip_sec: float = 10.0,
    speed: float = 1.0,
    encoder: str = "auto",
    stop_event: threading.Event | None = None,
    progress_cb=None,
) -> Path:
    """Render CAPCUT_ROUGH_CUT.mp4 with sync-safe audio over existing clips and streaming low RAM."""

    def _check_stop():
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("Proses dihentikan.")

    def _report(pct: int):
        if progress_cb is not None:
            progress_cb(max(0, min(100, int(pct))))

    _check_stop()
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("FFmpeg tidak ditemukan. Pastikan FFmpeg tersedia di sistem.")

    proj = Path(project_dir)
    proj.mkdir(parents=True, exist_ok=True)
    sample_rate = 48000

    export_master_vo_track(
        project_dir=proj,
        segments=segments,
        video_dir=video_dir,
        audio_dir=audio_dir,
        take_sec=take_sec,
        skip_sec=skip_sec,
        speed=speed,
        sample_rate=sample_rate,
        probe_video=True,
    )
    _report(5)
    _check_stop()

    rows = build_capcut_rows(
        segments=segments,
        video_dir=video_dir,
        audio_dir=audio_dir,
        take_sec=take_sec,
        skip_sec=skip_sec,
        speed=speed,
        probe_video=True,
    )

    clip_candidates: list[tuple[dict, Path]] = []
    for r in rows:
        vp = Path(r["video_path"])
        if r.get("video_exists") and vp.is_file():
            clip_candidates.append((r, vp))

    if not clip_candidates:
        raise RuntimeError("Tidak ada klip video yang tersedia untuk di-render.")

    info_map: dict[int, dict] = {}
    if len(clip_candidates) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(clip_candidates))) as pool:
            fmap = {pool.submit(probe_video_info, vp): idx for idx, (_r, vp) in enumerate(clip_candidates)}
            for fut in as_completed(fmap):
                idx = fmap[fut]
                try:
                    info_map[idx] = fut.result() or {}
                except Exception:
                    info_map[idx] = {}
    else:
        info_map[0] = probe_video_info(clip_candidates[0][1]) or {}

    clip_entries: list[dict] = []
    clip_cursor = 0.0
    for idx, (r, vp) in enumerate(clip_candidates):
        info = info_map.get(idx, {})
        actual_dur = float(info.get("duration") or _row_exact_vid_dur(r) or _row_exact_vo_dur(r) or 0.0)
        clip_entries.append({
            "row": r,
            "path": vp,
            "info": info,
            "start_sec": clip_cursor,
            "slot_dur": max(0.0, actual_dur),
        })
        clip_cursor += max(0.0, actual_dur)

    tmp_dir = Path(tempfile.mkdtemp(prefix="_rough_cut_tmp_", dir=str(proj)))
    out_mp4 = proj / "CAPCUT_ROUGH_CUT.mp4"
    try:
        tmp_video_mp4 = tmp_dir / "concat_video.mp4"
        tmp_mixed_wav = tmp_dir / "mixed_audio.wav"
        tmp_final_mp4 = tmp_dir / "rough_cut.tmp.mp4"

        first_info = clip_entries[0]["info"]
        f_codec = str(first_info.get("codec") or "")
        f_w = int(first_info.get("width") or 0)
        f_h = int(first_info.get("height") or 0)
        f_fps = float(first_info.get("fps") or 0.0)
        uniform = bool(
            f_codec and f_w > 0 and f_h > 0 and f_fps > 0
            and all(
                str(e["info"].get("codec") or "") == f_codec
                and int(e["info"].get("width") or 0) == f_w
                and int(e["info"].get("height") or 0) == f_h
                and abs(float(e["info"].get("fps") or 0.0) - f_fps) <= 0.05
                for e in clip_entries
            )
        )

        total_clip_dur = max(0.1, clip_cursor)

        concat_done = False
        if uniform:
            concat_list = tmp_dir / "concat_copy.txt"
            concat_list.write_text(
                "\n".join(f"file '{_escape_concat_path(e['path'])}'" for e in clip_entries),
                encoding="utf-8",
            )
            try:
                _run_ffmpeg(
                    [
                        ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_list),
                        "-an", "-c:v", "copy", str(tmp_video_mp4),
                    ],
                    stop_event=stop_event,
                    expected_duration_sec=total_clip_dur,
                    progress_cb=lambda p: _report(5 + int(p * 0.65)),
                )
                concat_done = True
            except RuntimeError:
                concat_done = False

        if not concat_done:
            target_w = next((int(e["info"].get("width") or 0) for e in clip_entries if int(e["info"].get("width") or 0) > 0), 1920)
            target_h = next((int(e["info"].get("height") or 0) for e in clip_entries if int(e["info"].get("height") or 0) > 0), 1080)
            target_w = target_w if target_w % 2 == 0 else target_w + 1
            target_h = target_h if target_h % 2 == 0 else target_h + 1
            target_fps = next((float(e["info"].get("fps") or 0.0) for e in clip_entries if float(e["info"].get("fps") or 0.0) > 0), 30.0)

            active_enc_box = [resolve_video_encoder(encoder)]
            enc_lock = threading.Lock()
            local_stop = threading.Event()
            eff_stop = _CombinedStop(stop_event, local_stop)
            vf = (
                f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,"
                f"fps={target_fps:.3f},setsar=1,format=yuv420p"
            )

            def _norm_one(idx: int, entry: dict) -> tuple[int, Path]:
                if eff_stop.is_set():
                    raise InterruptedError("Proses dihentikan.")
                norm_clip = tmp_dir / f"norm_{idx:04d}.mp4"
                with enc_lock:
                    cur_enc = active_enc_box[0]
                enc_args = build_video_encode_args(encoder=cur_enc, crf=21, preset="fast")
                cmd = [
                    ffmpeg, "-y", "-i", str(entry["path"]),
                    "-an", "-vf", vf, *enc_args, str(norm_clip),
                ]
                try:
                    _run_ffmpeg(cmd, stop_event=eff_stop)
                except RuntimeError:
                    if cur_enc == "libx264":
                        raise
                    with enc_lock:
                        active_enc_box[0] = "libx264"
                    fallback_args = build_video_encode_args(encoder="libx264", crf=21, preset="fast")
                    _run_ffmpeg(
                        [ffmpeg, "-y", "-i", str(entry["path"]), "-an", "-vf", vf, *fallback_args, str(norm_clip)],
                        stop_event=eff_stop,
                    )
                return idx, norm_clip

            n_workers = max(1, min(len(clip_entries), get_recommended_workers(active_enc_box[0])))
            norm_map: dict[int, Path] = {}
            if n_workers == 1:
                for idx, entry in enumerate(clip_entries):
                    _check_stop()
                    c_idx, n_path = _norm_one(idx, entry)
                    norm_map[c_idx] = n_path
                    _report(10 + int(((idx + 1) / len(clip_entries)) * 60))
            else:
                pool = ThreadPoolExecutor(max_workers=n_workers)
                futs = [pool.submit(_norm_one, idx, entry) for idx, entry in enumerate(clip_entries)]
                done_n = 0
                try:
                    for fut in as_completed(futs):
                        c_idx, n_path = fut.result()
                        norm_map[c_idx] = n_path
                        done_n += 1
                        _report(10 + int((done_n / len(clip_entries)) * 60))
                except Exception:
                    local_stop.set()
                    for f in futs:
                        f.cancel()
                    pool.shutdown(wait=True, cancel_futures=True)
                    raise
                else:
                    pool.shutdown(wait=True)

            norm_paths = [norm_map[i] for i in sorted(norm_map)]
            concat_norm = tmp_dir / "concat_norm.txt"
            concat_norm.write_text(
                "\n".join(f"file '{_escape_concat_path(p)}'" for p in norm_paths),
                encoding="utf-8",
            )
            _run_ffmpeg(
                [
                    ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_norm),
                    "-an", "-c:v", "copy", str(tmp_video_mp4),
                ],
                stop_event=stop_event,
            )

        _report(72)
        _check_stop()

        written_samples = 0
        with sf.SoundFile(str(tmp_mixed_wav), mode="w", samplerate=sample_rate, channels=1, subtype="PCM_16", format="WAV") as wf:
            for idx, entry in enumerate(clip_entries):
                _check_stop()
                r = entry["row"]
                start_sample = max(0, int(round(entry["start_sec"] * sample_rate)))
                slot_end_sample = max(start_sample, int(round((entry["start_sec"] + entry["slot_dur"]) * sample_rate)))
                slot_samples = slot_end_sample - start_sample
                has_next = idx < len(clip_entries) - 1
                clip_audio: np.ndarray | None = None

                if r["kind"] == "visual_gap":
                    if entry["info"].get("has_audio") and slot_samples > 0:
                        gap_wav = tmp_dir / f"gap_{idx:04d}.wav"
                        try:
                            _run_ffmpeg(
                                [
                                    ffmpeg, "-y", "-i", str(entry["path"]),
                                    "-vn", "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le", str(gap_wav),
                                ],
                                stop_event=stop_event,
                            )
                            gap_audio = _read_mono_float32(gap_wav, sample_rate)
                            if gap_audio is not None and gap_audio.size > 0:
                                if gap_audio.size > slot_samples:
                                    gap_audio = gap_audio[:slot_samples].copy()
                                fade_len = min(int(round(0.015 * sample_rate)), gap_audio.size // 2)
                                if fade_len > 0:
                                    gap_audio[:fade_len] *= np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
                                    gap_audio[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)
                                clip_audio = gap_audio
                        except RuntimeError:
                            clip_audio = None
                else:
                    chunks: list[np.ndarray] = []
                    for af in [Path(p) for p in (r.get("audio_files") or [])]:
                        arr = _read_mono_float32(af, sample_rate)
                        if arr is not None and arr.size > 0:
                            chunks.append(arr)
                    if chunks:
                        vo_audio = np.concatenate(chunks) if len(chunks) > 1 else chunks[0].copy()
                        if has_next and vo_audio.size > slot_samples:
                            if slot_samples <= 0:
                                vo_audio = np.zeros(0, dtype=np.float32)
                            else:
                                vo_audio = vo_audio[:slot_samples].copy()
                                fade_len = min(int(round(0.020 * sample_rate)), vo_audio.size)
                                if fade_len > 0:
                                    fade = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fade_len, dtype=np.float32)))
                                    vo_audio[-fade_len:] *= fade
                        clip_audio = vo_audio

                if clip_audio is not None and clip_audio.size > 0:
                    if start_sample > written_samples:
                        _write_silence_blocks(wf, start_sample - written_samples, sample_rate)
                        written_samples = start_sample
                    elif start_sample < written_samples:
                        skip_n = written_samples - start_sample
                        clip_audio = clip_audio[skip_n:] if skip_n < clip_audio.size else np.zeros(0, dtype=np.float32)
                    if clip_audio.size > 0:
                        _write_audio_clipped(wf, clip_audio)
                        written_samples += clip_audio.size

            total_target = max(written_samples, int(round(clip_cursor * sample_rate)))
            if total_target > written_samples:
                _write_silence_blocks(wf, total_target - written_samples, sample_rate)
                written_samples = total_target

        _report(84)
        _check_stop()

        _run_ffmpeg(
            [
                ffmpeg, "-y",
                "-i", str(tmp_video_mp4),
                "-i", str(tmp_mixed_wav),
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                "-shortest",
                str(tmp_final_mp4),
            ],
            stop_event=stop_event,
            expected_duration_sec=total_clip_dur,
            progress_cb=lambda p: _report(85 + int(p * 0.14)),
        )
        os.replace(tmp_final_mp4, out_mp4)
        _report(100)
        return out_mp4
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
