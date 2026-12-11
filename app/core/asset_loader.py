import os
from pathlib import Path
import re
import threading

from core.crash_guard import prune_directory_cache
from core.document_reader import (
    SUPPORTED_DOCUMENT_EXTENSIONS,
    read_document,
    read_docx_text,
)

APP_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = APP_ROOT.parent
INPUT_ROOT = WORKSPACE_ROOT / "01_INPUT"
INPUT_VIDEO_DIR = INPUT_ROOT / "video"
INPUT_SCRIPT_DIR = INPUT_ROOT / "skrip"
INPUT_VOICE_REF_DIR = INPUT_ROOT / "voice_ref"
OUTPUT_CAPCUT_ROOT = WORKSPACE_ROOT / "02_OUTPUT_CAPCUT"

# Keep alias for internal compatibility
WORKSPACE_ASSETS_DIR = INPUT_ROOT

SCRIPT_EXTENSIONS = SUPPORTED_DOCUMENT_EXTENSIONS
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi"}
AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus", ".wma", ".mp4", ".mkv", ".mov"}
_VIDEO_REF_EXTENSIONS = {".mp4", ".mkv", ".mov"}


def get_input_root() -> Path:
    """Return the workspace 01_INPUT directory (falling back to legacy assets if present)."""
    if INPUT_ROOT.is_dir():
        return INPUT_ROOT
    legacy_assets = WORKSPACE_ROOT / "assets"
    if legacy_assets.is_dir():
        return legacy_assets
    return INPUT_ROOT


def get_shared_assets_dir() -> Path:
    """Backward-compatible alias returning the main 01_INPUT directory."""
    return get_input_root()


def get_input_video_dir(input_root: Path | None = None) -> Path:
    base = Path(input_root) if input_root is not None else get_input_root()
    sub = base / "video"
    return sub if sub.is_dir() else base


def get_input_script_dir(input_root: Path | None = None) -> Path:
    base = Path(input_root) if input_root is not None else get_input_root()
    sub = base / "skrip"
    return sub if sub.is_dir() else base


def get_input_voice_ref_dir(input_root: Path | None = None) -> Path:
    base = Path(input_root) if input_root is not None else get_input_root()
    sub = base / "voice_ref"
    return sub if sub.is_dir() else base


def get_default_capcut_root(video_path: str | Path | None = None) -> Path:
    """Return the default CapCut project output folder under 02_OUTPUT_CAPCUT/."""
    if video_path:
        raw_stem = Path(video_path).stem.strip()
        project_name = re.sub(r'[<>:"/\\|?*]+', "_", raw_stem).strip(" ._") or "project"
    else:
        project_name = "project"
    return OUTPUT_CAPCUT_ROOT / project_name


def _scan_dirs_by_extensions(dirs: list[Path], extensions: set[str]) -> list[Path]:
    seen: set[Path] = set()
    files: list[Path] = []
    for folder in dirs:
        if not folder.is_dir():
            continue
        for p in folder.iterdir():
            if (
                p.is_file()
                and not p.name.startswith("~$")
                and not p.name.startswith("_")
                and p.suffix.lower() in extensions
            ):
                resolved = p.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(p)
    return sorted(files, key=lambda p: p.name.lower())


def list_script_files(assets_dir: Path | None = None) -> list[Path]:
    """List script/timestamp files across all supported formats in 01_INPUT/skrip and 01_INPUT."""
    base = Path(assets_dir) if assets_dir is not None else get_input_root()
    files = _scan_dirs_by_extensions([base / "skrip", base], SCRIPT_EXTENSIONS)
    priority = {
        ".docx": 0, ".docm": 1, ".doc": 2, ".txt": 3, ".md": 4,
        ".srt": 5, ".vtt": 6, ".json": 7, ".jsonl": 8, ".xlsx": 9, ".csv": 10, ".pdf": 11,
    }
    return sorted(files, key=lambda p: (priority.get(p.suffix.lower(), 20), p.name.lower()))


def list_video_files(assets_dir: Path | None = None) -> list[Path]:
    """List video files (.mp4, .mkv, .mov, .avi) from 01_INPUT/video and 01_INPUT."""
    base = Path(assets_dir) if assets_dir is not None else get_input_root()
    return _scan_dirs_by_extensions([base / "video", base], VIDEO_EXTENSIONS)


def list_audio_reference_files(assets_dir: Path | None = None) -> list[Path]:
    """List reference audio/video files from 01_INPUT/voice_ref and 01_INPUT, true audio first."""
    base = Path(assets_dir) if assets_dir is not None else get_input_root()
    files = _scan_dirs_by_extensions([base / "voice_ref", base], AUDIO_EXTENSIONS)
    return sorted(
        files,
        key=lambda p: (
            1 if p.suffix.lower() in _VIDEO_REF_EXTENSIONS else 0,
            0 if p.suffix.lower() == ".wav" else 1,
            p.name.lower(),
        ),
    )


def prepare_clean_voice_reference(
    src_path: str | Path,
    cache_dir: str | Path | None = None,
    clean_audio: bool = True,
    stop_event: threading.Event | None = None,
) -> Path:
    """Convert any supported audio/video reference into a cached 48 kHz mono pcm_s16le WAV."""
    if stop_event is not None and stop_event.is_set():
        raise InterruptedError("Proses dihentikan.")

    src = Path(src_path)
    if not src.is_file():
        raise FileNotFoundError(f"File voice reference tidak ditemukan: {src}")

    st = src.stat()
    safe_stem = re.sub(r'[<>:"/\\|?*\s]+', "_", src.stem).strip("._") or "ref"
    mode_tag = "clean" if clean_audio else "raw"
    base_cache = Path(cache_dir) if cache_dir is not None else src.parent
    ref_cache_dir = base_cache / "_ref_cache"
    ref_cache_dir.mkdir(parents=True, exist_ok=True)
    out_wav = ref_cache_dir / f"{safe_stem}_{st.st_mtime_ns}_{st.st_size}_{mode_tag}.wav"
    if out_wav.is_file() and out_wav.stat().st_size > 256:
        return out_wav

    from core.video_cutter import _run_ffmpeg, find_ffmpeg

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        if src.suffix.lower() == ".wav":
            return src
        raise RuntimeError(
            f"FFmpeg tidak ditemukan untuk mengonversi voice reference '{src.name}' ke WAV."
        )

    tmp_wav = out_wav.with_name(f".{out_wav.stem}.tmp.wav")

    def _run_convert(with_clean_filter: bool) -> bool:
        cmd = [
            ffmpeg,
            "-nostdin",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-vn",
            "-sn",
            "-dn",
        ]
        if with_clean_filter:
            cmd.extend([
                "-af",
                "highpass=f=80,silenceremove=start_periods=1:start_silence=0.15:start_threshold=-45dB,loudnorm=I=-18:TP=-2.0:LRA=9",
            ])
        cmd.extend(["-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(tmp_wav)])
        try:
            _run_ffmpeg(cmd, stop_event=stop_event, stall_timeout_sec=90.0)
            return tmp_wav.is_file() and tmp_wav.stat().st_size > 256
        except InterruptedError:
            raise
        except Exception:
            return False

    try:
        ok = False
        if clean_audio:
            ok = _run_convert(True)
            if not ok and tmp_wav.exists():
                try:
                    tmp_wav.unlink()
                except OSError:
                    pass
        if not ok:
            ok = _run_convert(False)
        if ok:
            os.replace(tmp_wav, out_wav)
            prune_directory_cache(ref_cache_dir, max_files=30, pattern="*.wav")
            return out_wav
    finally:
        if tmp_wav.exists():
            try:
                tmp_wav.unlink()
            except OSError:
                pass

    if src.suffix.lower() == ".wav":
        return src
    raise RuntimeError(f"Gagal mengonversi voice reference '{src.name}' ke WAV.")


def load_script_with_format(path: str | Path) -> tuple[str, str]:
    """Load script/timestamp file content along with detected format label."""
    return read_document(path)


def load_script_text(path: str | Path) -> str:
    """Load script/timestamp content from any supported document format."""
    text, _fmt = read_document(path)
    return text
