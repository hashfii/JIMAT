import json
import os
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
SETTINGS_FILE = APP_ROOT / ".jimat_settings.json"


def load_settings(path: Path | None = None) -> dict:
    """Load persisted user preferences safely; return empty dict if absent or invalid."""
    target = Path(path) if path is not None else SETTINGS_FILE
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(data: dict, path: Path | None = None) -> Path:
    """Persist user preferences atomically as UTF-8 JSON."""
    target = Path(path) if path is not None else SETTINGS_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target
