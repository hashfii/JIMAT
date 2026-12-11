import faulthandler
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import tempfile
import threading
import traceback

APP_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = APP_ROOT / "logs"
CRASH_LOG_PATH = LOG_DIR / "jimat_crash.log"

_LOGGER_NAME = "jimat.crash"
_INSTALLED = False
_FAULT_LOG_HANDLE = None
_LOG_LOCK = threading.Lock()


def get_crash_logger() -> logging.Logger:
    """Return configured rotating crash logger at app/logs/jimat_crash.log."""
    logger = logging.getLogger(_LOGGER_NAME)
    if logger.handlers:
        return logger
    with _LOG_LOCK:
        if logger.handlers:
            return logger
        logger.setLevel(logging.INFO)
        logger.propagate = False
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                str(CRASH_LOG_PATH),
                maxBytes=2_000_000,
                backupCount=3,
                encoding="utf-8",
            )
            fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
            handler.setFormatter(fmt)
            logger.addHandler(handler)
        except Exception:
            pass
    return logger


def log_exception(context: str, exc: BaseException) -> str:
    """Log an exception traceback cleanly and return a concise user-facing message."""
    logger = get_crash_logger()
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    try:
        logger.error("[%s] %s\n%s", context, exc, tb)
    except Exception:
        pass
    msg = str(exc).strip() or type(exc).__name__
    return msg


def _show_fatal_dialog(title: str, detail: str) -> None:
    if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
        return
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance()
        if app is None:
            return
        if threading.current_thread() is not threading.main_thread():
            return
        QMessageBox.critical(
            None,
            title,
            f"{detail}\n\nLog detail disimpan di:\n{CRASH_LOG_PATH}",
        )
    except Exception:
        pass


def install_crash_handlers(app_name: str = "JIMAT STUDIO") -> Path:
    """Install idempotent global sys/threading excepthooks and faulthandler logging."""
    global _INSTALLED, _FAULT_LOG_HANDLE
    logger = get_crash_logger()
    if _INSTALLED:
        return CRASH_LOG_PATH

    _INSTALLED = True
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        if _FAULT_LOG_HANDLE is None:
            _FAULT_LOG_HANDLE = open(CRASH_LOG_PATH, "a", encoding="utf-8")
            faulthandler.enable(file=_FAULT_LOG_HANDLE, all_threads=True)
    except Exception:
        pass

    orig_sys_hook = sys.excepthook
    orig_thread_hook = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            orig_sys_hook(exc_type, exc_value, exc_tb)
            return
        tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            logger.critical("[%s Unhandled Exception]\n%s", app_name, tb)
        except Exception:
            pass
        try:
            sys.stderr.write(tb + "\n")
        except Exception:
            pass
        _show_fatal_dialog(f"{app_name} - Error Tak Terduga", f"{exc_type.__name__}: {exc_value}")

    def _thread_hook(args):
        if args.exc_type is not None and issubclass(args.exc_type, SystemExit):
            return
        tb = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        tname = getattr(args.thread, "name", "worker")
        try:
            logger.error("[%s Thread '%s']\n%s", app_name, tname, tb)
        except Exception:
            pass
        if orig_thread_hook is not None and os.environ.get("JIMAT_SILENT_THREAD_HOOK") != "1":
            try:
                sys.stderr.write(f"[Thread {tname}] {tb}\n")
            except Exception:
                pass

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook
    return CRASH_LOG_PATH


def write_text_atomic(path: str | Path, content: str, encoding: str = "utf-8") -> Path:
    """Atomically write text file via temporary sibling file + os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.stem}_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
        return target
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def write_json_atomic(path: str | Path, data: object) -> Path:
    """Atomically serialize JSON data as UTF-8."""
    return write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def safe_open_path(path: str | Path, parent=None) -> bool:
    """Safely open a file or directory on Windows/OS without crashing on missing or locked paths."""
    p = Path(path) if path else None
    if p is None or not p.exists():
        if parent is not None and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
            try:
                from PySide6.QtWidgets import QMessageBox

                QMessageBox.information(parent, "Tidak Ditemukan", f"Path tidak tersedia:\n{path}")
            except Exception:
                pass
        return False
    try:
        if hasattr(os, "startfile"):
            os.startfile(str(p))
        else:
            import subprocess

            subprocess.Popen(["xdg-open", str(p)])
        return True
    except OSError as exc:
        msg = log_exception(f"safe_open_path:{p}", exc)
        if parent is not None and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
            try:
                from PySide6.QtWidgets import QMessageBox

                QMessageBox.warning(parent, "Gagal Membuka File/Folder", f"Tidak bisa membuka {p}:\n{msg}")
            except Exception:
                pass
        return False


def prune_directory_cache(cache_dir: str | Path, max_files: int = 150, pattern: str = "*") -> int:
    """Keep at most max_files newest matching files in cache_dir, deleting oldest safely."""
    folder = Path(cache_dir)
    if not folder.is_dir() or max_files < 1:
        return 0
    entries: list[tuple[float, Path]] = []
    try:
        for p in folder.glob(pattern):
            if p.is_file() and not p.name.startswith("."):
                try:
                    entries.append((p.stat().st_mtime, p))
                except OSError:
                    pass
    except OSError:
        return 0
    if len(entries) <= max_files:
        return 0
    entries.sort(key=lambda item: item[0])
    removed = 0
    for _mtime, old_file in entries[: len(entries) - max_files]:
        try:
            old_file.unlink()
            removed += 1
        except OSError:
            pass
    return removed
