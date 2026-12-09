from pathlib import Path
import re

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
AUDIO_EXTENSIONS = {".wav"}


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
    """List reference audio files (.wav) from 01_INPUT/voice_ref and 01_INPUT."""
    base = Path(assets_dir) if assets_dir is not None else get_input_root()
    return _scan_dirs_by_extensions([base / "voice_ref", base], AUDIO_EXTENSIONS)


def load_script_with_format(path: str | Path) -> tuple[str, str]:
    """Load script/timestamp file content along with detected format label."""
    return read_document(path)


def load_script_text(path: str | Path) -> str:
    """Load script/timestamp content from any supported document format."""
    text, _fmt = read_document(path)
    return text
