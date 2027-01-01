import ctypes
import sys

APP_WINDOW_TITLE = "看盘小助手"
SINGLE_INSTANCE_MUTEX = "Local\\KanpanHelper_SingleInstance_Mutex_v1"
ACTIVATE_MSG_NAME = "KanpanHelper_ActivateWindow_v1"


def _acquire_single_instance() -> int | None:
    """Windows 单实例锁：若已有实例在运行则直接唤起旧窗口并返回 None。"""
    if sys.platform != "win32":
        return 1
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
        if handle and ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, APP_WINDOW_TITLE)
            if hwnd:
                msg_id = user32.RegisterWindowMessageW(ACTIVATE_MSG_NAME)
                if msg_id:
                    user32.PostMessageW(hwnd, msg_id, 0, 0)
            kernel32.CloseHandle(handle)
            return None
        return int(handle) if handle else 1
    except Exception:
        return 1


def main() -> int:
    mutex_handle = _acquire_single_instance()
    if mutex_handle is None:
        return 0

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QProxyStyle, QStyle

    from config import load_config
    from main_window import FloatingTickerWindow
    from win11_theme import apply_app_theme, build_fluent_theme

    class _FastToolTipStyle(QProxyStyle):
        def styleHint(self, hint, option=None, widget=None, returnData=None):
            if hint == QStyle.SH_ToolTip_WakeUpDelay:
                return 160
            if hint == QStyle.SH_ToolTip_FallAsleepDelay:
                return 800
            return super().styleHint(hint, option, widget, returnData)

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setStyle(_FastToolTipStyle(app.style()))
    cfg_init = load_config()
    initial_theme = build_fluent_theme(
        str(cfg_init.get("theme_mode", "system")),
        str(cfg_init.get("backdrop_material", "acrylic")),
        bool(cfg_init.get("follow_system_transparency", True)),
    )
    apply_app_theme(initial_theme)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP_WINDOW_TITLE)

    window = FloatingTickerWindow()
    window.show()
    try:
        return app.exec()
    finally:
        if sys.platform == "win32" and mutex_handle and mutex_handle != 1:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
