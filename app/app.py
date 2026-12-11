import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QMessageBox
from core.crash_guard import CRASH_LOG_PATH, install_crash_handlers, log_exception
from ui.main_window import MainWindow


def main():
    install_crash_handlers("JIMAT STUDIO V4.7")
    app = QApplication(sys.argv)
    app.setApplicationName("JIMAT STUDIO — BUNSHIN & VIDEO PIPELINE")
    app.setOrganizationName("JIMAT")
    try:
        window = MainWindow()
    except Exception as exc:
        msg = log_exception("startup", exc)
        if os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
            QMessageBox.critical(
                None,
                "JIMAT STUDIO - Gagal Memulai",
                f"Terjadi kesalahan saat membuka aplikasi:\n{msg}\n\nLog disimpan di:\n{CRASH_LOG_PATH}",
            )
        sys.exit(1)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
