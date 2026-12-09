import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from main_window import FloatingTickerWindow


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("看盘小助手")

    window = FloatingTickerWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
