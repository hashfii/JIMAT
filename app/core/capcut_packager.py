import csv
from datetime import datetime
from pathlib import Path
import re
import sys
import threading
import wave

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from core.pause_parser import parse_pause_markers
from core.timestamp_engine import TimestampSegment, clean_narration
from core.video_cutter import probe_video_duration

_WAV_DUR_CACHE: dict[tuple[str, int, int], float] = {}
_WAV_LOCK = threading.Lock()
_AUDIO_PART_RE = re.compile(r"^Part_0*(\d+)([A-Z]*)\.wav$", re.IGNORECASE)


def read_wav_duration(path: str | Path) -> float | None:
    """Read WAV duration in seconds using cached stdlib wave reader."""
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
    rows: list[dict] = []

    for seg in segments:
        if not seg.enabled:
            continue

        expected_name = f"{seg.file_stem}.mp4"
        video_file = video_index.get(expected_name.lower(), v_dir / expected_name)
        video_exists = expected_name.lower() in video_index
        est_vid_dur = seg.estimated_clip_seconds(take_sec=take_sec, skip_sec=skip_sec)
        actual_vid_dur = probe_video_duration(video_file) if (probe_video and video_exists) else None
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
                "video_duration_is_actual": actual_vid_dur is not None,
                "audio_files": [str(p) for p in audio_files],
                "audio_display": audio_display,
                "vo_exists": vo_exists if seg.kind == "narration" else False,
                "vo_duration": round(vo_dur, 1),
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
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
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
    return csv_path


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
    """Generate chronological CAPCUT_SUBTITLES.srt aligned to video clips and VO durations."""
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

    for r in rows:
        vid_dur = max(0.0, float(r.get("video_duration") or 0.0))
        if r["kind"] == "visual_gap":
            cursor += vid_dur
            continue

        vo_dur = max(0.0, float(r.get("vo_duration") or 0.0))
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

        scale_pause = 1.0
        if total_pause >= vo_dur * 0.75 and total_pause > 0:
            scale_pause = (vo_dur * 0.4) / total_pause
        speech_budget = max(0.4, vo_dur - total_pause * scale_pause)

        part_pos = cursor
        max_end = cursor + max(slot_dur, vo_dur)
        for kind, val in items:
            if kind == "pause":
                part_pos = min(max_end, part_pos + float(val) * scale_pause)
                continue
            cue_txt = str(val)
            frac = max(1, len(cue_txt)) / total_chars
            dur = max(0.30, speech_budget * frac)
            c_start = part_pos
            c_end = min(max_end, c_start + dur)
            if c_end - c_start >= 0.15:
                srt_blocks.append(
                    f"{cue_idx}\n{_format_srt_ts(c_start)} --> {_format_srt_ts(c_end)}\n{cue_txt}\n"
                )
                cue_idx += 1
            part_pos = c_end

        cursor += slot_dur

    srt_path = proj / "CAPCUT_SUBTITLES.srt"
    srt_path.write_text("\n".join(srt_blocks), encoding="utf-8")
    return srt_path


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
    summary_path.write_text("\n".join(lines), encoding="utf-8")
    return summary_path
