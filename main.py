"""OneTap AI desktop entry point."""
import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from app.core.paths import resource_path
from app.core.settings_manager import SettingsManager
from app.core.single_instance import SingleInstance
from app.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("OneTap AI")
    app.setQuitOnLastWindowClosed(False)
    icon = QIcon(str(resource_path("icon.png")))
    if not icon.isNull():
        app.setWindowIcon(icon)
    instance = SingleInstance()
    if instance.already_running:
        return 0
    settings = SettingsManager()
    window = MainWindow(settings)
    instance.activate.connect(window.bring_to_front)
    if settings.get("launch_minimized") and settings.get("minimize_to_tray"):
        window.hide()
    else:
        window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
