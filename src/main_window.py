from __future__ import annotations

import ctypes
import math
import sys
import time
from datetime import datetime

from PySide6.QtCore import (
    QEasingCurve,
    QDateTime,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QTimeZone,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QIcon,
    QIconEngine,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSystemTrayIcon,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from config import (
    DEFAULT_HOTKEYS,
    get_active_group,
    is_autostart_enabled,
    load_config,
    new_group_id,
    save_config,
    set_autostart_enabled,
    sync_active_stocks,
)
from market_api import (
    MarketTurnover,
    SSE_SECID,
    StockQuote,
    fetch_dashboard_data,
    format_amount,
    is_index_secid,
)
from widgets.hotkey import WindowsHotkeyFilter
from widgets.sparkline import SparklineWidget, _CrosshairHud
from widgets.stock_row import StockRowWidget
from win11_theme import (
    BackdropResult,
    FONT_UI_FAMILY,
    FONT_UI_PRIMARY,
    FONT_UI_SEMIBOLD_FAMILY,
    FONT_UI_SMALL_FAMILY,
    FONT_UI_SMALL_SEMIBOLD_FAMILY,
    FluentTheme,
    apply_app_theme,
    apply_win11_backdrop,
    build_fluent_theme,
    clear_backdrop_background,
    fluent_input_qss,
    fluent_primary_btn_qss,
    fluent_secondary_btn_qss,
    get_hidden_taskbar_owner,
    is_win11_or_newer,
    make_metric_font,
    make_ui_font,
    menu_qss,
    prepare_backdrop_widget,
    scrollbar_qss,
    style_win11_menu,
)

_PIN_ICON_CACHE: dict[tuple[tuple, bool, bool], QIcon] = {}
_MODE_ICON_CACHE: dict[tuple[tuple, bool, bool], QIcon] = {}
_GEAR_ICON_CACHE: dict[tuple[tuple, bool], QIcon] = {}
_ADD_ICON_CACHE: dict[tuple[tuple, bool], QIcon] = {}
_REFRESH_ICON_CACHE: dict[tuple[tuple, bool], QIcon] = {}
_HIDE_ICON_CACHE: dict[tuple[tuple, bool], QIcon] = {}
_CHEVRON_ICON_CACHE: dict[tuple[tuple, bool], QIcon] = {}


_NEW_YORK = QTimeZone(b"America/New_York")
_CHINA = QTimeZone(8 * 3600)


def _open_markets(now: QDateTime) -> set[str]:
    """常规交易时段，按交易所当地时间计算，不含特殊休市日。"""
    cn = now.toTimeZone(_CHINA)
    us = now.toTimeZone(_NEW_YORK)
    markets = set()
    if cn.date().dayOfWeek() <= 5:
        hm = cn.time().hour() * 100 + cn.time().minute()
        if 930 <= hm < 1130 or 1300 <= hm < 1500:
            markets.add("A")
        if 930 <= hm < 1200 or 1300 <= hm < 1600:
            markets.add("港")
    if us.isValid() and us.date().dayOfWeek() <= 5:
        hm = us.time().hour() * 100 + us.time().minute()
        if 930 <= hm < 1600:
            markets.add("美")
    return markets


class QuoteFetchWorker(QThread):
    quotes_ready = Signal(dict, object, bool)

    def __init__(
        self,
        stocks: list[dict],
        fetch_turnover: bool = True,
        cached_quotes: dict[str, StockQuote] | None = None,
        cached_turnover: MarketTurnover | None = None,
        full_trend_refresh: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._stocks = list(stocks)
        self._fetch_turnover = fetch_turnover
        self._cached_quotes = dict(cached_quotes) if cached_quotes else {}
        self._cached_turnover = cached_turnover
        self._full_trend_refresh = full_trend_refresh

    def run(self) -> None:
        data, turnover = fetch_dashboard_data(
            self._stocks,
            fetch_turnover=self._fetch_turnover,
            cached_quotes=self._cached_quotes,
            cached_turnover=self._cached_turnover,
            full_trend_refresh=self._full_trend_refresh,
        )
        self.quotes_ready.emit(data, turnover, self._full_trend_refresh)


def create_tray_icon(theme: FluentTheme | None = None) -> QIcon:
    """Windows 11 Fluent 风格任务栏托盘图标（深浅任务栏皆高对比清晰）"""
    t = theme or build_fluent_theme("system")
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)

    bg_grad = QLinearGradient(0, 0, 64, 64)
    bg_grad.setColorAt(0.0, QColor("#2B2F38"))
    bg_grad.setColorAt(1.0, QColor("#181A20"))
    p.setPen(QPen(QColor(255, 255, 255, 62), 2.0))
    p.setBrush(bg_grad)
    p.drawRoundedRect(QRectF(3, 3, 58, 58), 14, 14)

    dash_pen = QPen(QColor(255, 255, 255, 58), 1.8, Qt.DashLine)
    p.setPen(dash_pen)
    p.drawLine(12, 36, 52, 36)

    path = QPainterPath()
    path.moveTo(12, 42)
    path.lineTo(22, 34)
    path.lineTo(31, 39)
    path.lineTo(42, 22)
    path.lineTo(52, 18)

    line_pen = QPen(QColor("#F6F7FA"), 4.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(line_pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)

    dot_color = QColor(t.accent_hex) if t.is_dark else QColor("#60CDFF")
    p.setPen(QPen(QColor("#FFFFFF"), 1.6))
    p.setBrush(dot_color)
    p.drawEllipse(QRectF(46.5, 12.5, 10.5, 10.5))
    p.end()
    return QIcon(pix)


class _ToolbarVectorIconEngine(QIconEngine):
    """
    Windows 11 原生 Segoe Fluent Icons 风格矢量图标引擎：
    - 遵循 WinUI 3 / Fluent UI System Icons 细圆头线性语言（约 1.15px 轻盈描边 + 圆角端点）；
    - 直接在目标物理像素矩形内原生 DPI 绘制，自动适配 Windows 11 深色 / 浅色主题与系统强调色；
    - 悬停态自动提亮，置顶 Pin 激活态使用 Windows 11 系统主题色点亮。
    """

    def __init__(
        self,
        kind: str,
        theme: FluentTheme,
        *,
        muted: bool = False,
        pinned: bool = False,
        minimal: bool = True,
    ) -> None:
        super().__init__()
        self._kind = kind
        self._theme = theme
        self._muted = muted
        self._pinned = pinned
        self._minimal = minimal

    def clone(self) -> QIconEngine:
        return _ToolbarVectorIconEngine(
            self._kind,
            self._theme,
            muted=self._muted,
            pinned=self._pinned,
            minimal=self._minimal,
        )

    def pixmap(self, size: QSize, mode: QIcon.Mode, state: QIcon.State) -> QPixmap:
        w = max(1, size.width())
        h = max(1, size.height())
        pix = QPixmap(w, h)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        self.paint(p, QRect(0, 0, w, h), mode, state)
        p.end()
        return pix

    def _resolve_color(self, mode: QIcon.Mode) -> QColor:
        t = self._theme
        active = mode == QIcon.Active
        if self._kind == "pin":
            if self._pinned:
                if self._muted and not active:
                    return QColor(t.icon_pin_muted)
                return QColor(t.icon_pin_active)
            if self._muted and not active:
                return QColor(t.icon_muted)
            return QColor(t.icon_hover if active else t.icon_normal)
        if self._kind == "mode":
            if self._minimal:
                if self._muted and not active:
                    return QColor(t.icon_pin_muted)
                return QColor(t.icon_pin_active)
            if self._muted and not active:
                return QColor(t.icon_muted)
            return QColor(t.icon_hover if active else t.icon_normal)
        if self._muted and not active:
            return QColor(t.icon_muted)
        return QColor(t.icon_hover if active else t.icon_normal)

    def paint(self, painter: QPainter, rect: QRect, mode: QIcon.Mode, state: QIcon.State) -> None:
        if rect.isEmpty():
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        side = float(min(rect.width(), rect.height()))
        cx = rect.x() + rect.width() / 2.0
        cy = rect.y() + rect.height() / 2.0
        scale = side / 20.0
        color = self._resolve_color(mode)

        painter.translate(cx, cy)
        painter.scale(scale, scale)

        # Windows 11 Fluent 轻量描边规范（逻辑尺寸下 ~1.15px 细腻锐利）
        stroke = max(1.38, 1.15 / max(0.35, scale))

        if self._kind == "pin":
            self._paint_pin(painter, color, stroke)
        elif self._kind == "mode":
            self._paint_mode(painter, color, stroke)
        elif self._kind == "add":
            self._paint_add(painter, color, stroke)
        elif self._kind == "refresh":
            self._paint_refresh(painter, color, stroke)
        elif self._kind == "gear":
            self._paint_gear(painter, color, stroke)
        elif self._kind == "hide":
            self._paint_hide(painter, color, stroke)
        elif self._kind == "chevron":
            self._paint_chevron(painter, color, stroke)

        painter.restore()

    def _paint_pin(self, p: QPainter, color: QColor, stroke: float) -> None:
        if not self._pinned:
            p.rotate(42.0)
        pen = QPen(color, stroke * 0.94, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        head = QPolygonF(
            [
                QPointF(-3.1, -6.8),
                QPointF(3.1, -6.8),
                QPointF(2.5, -0.8),
                QPointF(-2.5, -0.8),
            ]
        )
        p.setBrush(color if self._pinned else Qt.NoBrush)
        p.drawPolygon(head)
        p.drawLine(QPointF(-4.2, -6.8), QPointF(4.2, -6.8))
        p.drawLine(QPointF(-5.2, -0.5), QPointF(5.2, -0.5))
        p.drawLine(QPointF(0.0, -0.5), QPointF(0.0, 7.2))

    def _paint_mode(self, p: QPainter, color: QColor, stroke: float) -> None:
        # Windows 11 Segoe Fluent 视图切换线性图标：
        # - 极简纯图态：圆角视窗框 + 居中分时折线
        # - 完整行情态：圆角视窗框 + 左侧分时折线 + 右侧价格/涨跌数据栏
        pen = QPen(color, stroke * 0.90, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(-6.8, -5.6, 13.6, 11.2), 2.2, 2.2)

        wave = QPainterPath()
        if self._minimal:
            wave.moveTo(-4.3, 1.8)
            wave.lineTo(-1.4, -1.6)
            wave.lineTo(1.2, 0.9)
            wave.lineTo(4.3, -2.1)
            p.drawPath(wave)
        else:
            wave.moveTo(-4.6, 1.6)
            wave.lineTo(-2.3, -1.4)
            wave.lineTo(-0.2, 0.4)
            p.drawPath(wave)
            # 右侧竖向细分隔 + 两行数值短线（代表完整行情列）
            p.drawLine(QPointF(1.6, -3.4), QPointF(1.6, 3.4))
            p.drawLine(QPointF(3.3, -1.6), QPointF(5.0, -1.6))
            p.drawLine(QPointF(3.3, 1.6), QPointF(5.0, 1.6))

    def _paint_add(self, p: QPainter, color: QColor, stroke: float) -> None:
        p.setPen(QPen(color, stroke * 1.0, Qt.SolidLine, Qt.RoundCap))
        arm = 5.9
        p.drawLine(QPointF(-arm, 0.0), QPointF(arm, 0.0))
        p.drawLine(QPointF(0.0, -arm), QPointF(0.0, arm))

    def _paint_refresh(self, p: QPainter, color: QColor, stroke: float) -> None:
        # Windows 11 Segoe Fluent Sync (\uE72C)：细圆弧 + 轻盈 V 形折角箭头
        r = 5.9
        pen = QPen(color, stroke * 0.96, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(-r, -r, 2.0 * r, 2.0 * r), int(330 * 16), int(-280 * 16))

        ang = math.radians(50.0)
        ex = r * math.cos(ang)
        ey = -r * math.sin(ang)
        # 顺时针切向折角（Segoe Fluent 标志性极简箭头）
        arrow = QPainterPath()
        arrow.moveTo(ex - 3.6, ey + 0.1)
        arrow.lineTo(ex + 0.4, ey + 0.6)
        arrow.lineTo(ex + 0.8, ey - 3.4)
        p.drawPath(arrow)

    def _paint_gear(self, p: QPainter, color: QColor, stroke: float) -> None:
        # Windows 11 Segoe Fluent Settings (\uE713)：通透镂空线性齿轮（非厚重实心块）
        gear_path = QPainterPath()
        teeth = 8
        r_outer = 7.4
        r_root = 5.5
        step = (2.0 * math.pi) / teeth
        for i in range(teeth):
            a0 = step * i
            pts = (
                (r_root, a0 - step * 0.30),
                (r_outer, a0 - step * 0.15),
                (r_outer, a0 + step * 0.15),
                (r_root, a0 + step * 0.30),
            )
            for j, (rad, ang) in enumerate(pts):
                x = rad * math.cos(ang)
                y = rad * math.sin(ang)
                if i == 0 and j == 0:
                    gear_path.moveTo(x, y)
                else:
                    gear_path.lineTo(x, y)
        gear_path.closeSubpath()

        pen = QPen(color, stroke * 0.88, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(gear_path)
        p.drawEllipse(QRectF(-2.5, -2.5, 5.0, 5.0))

    def _paint_hide(self, p: QPainter, color: QColor, stroke: float) -> None:
        # Windows 11 ChromeMinimize (\uE921)
        p.setPen(QPen(color, stroke * 0.98, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(-5.6, 0.0), QPointF(5.6, 0.0))

    def _paint_chevron(self, p: QPainter, color: QColor, stroke: float) -> None:
        # Windows 11 ChevronDown (\uE70D)
        p.setPen(QPen(color, stroke * 0.96, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        path = QPainterPath()
        path.moveTo(-4.4, -1.8)
        path.lineTo(0.0, 2.6)
        path.lineTo(4.4, -1.8)
        p.drawPath(path)


def create_pin_icon(theme: FluentTheme, pinned: bool, muted: bool = False) -> QIcon:
    """Windows 11 Fluent 矢量图钉图标（已置顶为系统强调色竖钉，未置顶为轻盈斜钉）"""
    key = (theme.signature, pinned, muted)
    cached = _PIN_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon(_ToolbarVectorIconEngine("pin", theme, muted=muted, pinned=pinned))
    _PIN_ICON_CACHE[key] = icon
    return icon


def create_mode_icon(theme: FluentTheme, minimal: bool, muted: bool = False) -> QIcon:
    """Windows 11 Fluent 视图模式矢量图标（极简纯图 / 完整行情）"""
    key = (theme.signature, minimal, muted)
    cached = _MODE_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon(_ToolbarVectorIconEngine("mode", theme, muted=muted, minimal=minimal))
    _MODE_ICON_CACHE[key] = icon
    return icon


def create_gear_icon(theme: FluentTheme, muted: bool = False) -> QIcon:
    """Windows 11 Fluent 镂空线性齿轮图标"""
    key = (theme.signature, muted)
    cached = _GEAR_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon(_ToolbarVectorIconEngine("gear", theme, muted=muted))
    _GEAR_ICON_CACHE[key] = icon
    return icon


def create_add_icon(theme: FluentTheme, muted: bool = False) -> QIcon:
    """Windows 11 Fluent 细线性加号图标"""
    key = (theme.signature, muted)
    cached = _ADD_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon(_ToolbarVectorIconEngine("add", theme, muted=muted))
    _ADD_ICON_CACHE[key] = icon
    return icon


def create_refresh_icon(theme: FluentTheme, muted: bool = False) -> QIcon:
    """Windows 11 Fluent 细线性刷新图标"""
    key = (theme.signature, muted)
    cached = _REFRESH_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon(_ToolbarVectorIconEngine("refresh", theme, muted=muted))
    _REFRESH_ICON_CACHE[key] = icon
    return icon


def create_hide_icon(theme: FluentTheme, muted: bool = False) -> QIcon:
    """Windows 11 Fluent 最小化横线图标"""
    key = (theme.signature, muted)
    cached = _HIDE_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon(_ToolbarVectorIconEngine("hide", theme, muted=muted))
    _HIDE_ICON_CACHE[key] = icon
    return icon


def create_chevron_icon(theme: FluentTheme, muted: bool = False) -> QIcon:
    """Windows 11 Fluent 下拉箭头图标"""
    key = (theme.signature, muted)
    cached = _CHEVRON_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon(_ToolbarVectorIconEngine("chevron", theme, muted=muted))
    _CHEVRON_ICON_CACHE[key] = icon
    return icon


_WIN32_USER32_READY = False


def _get_user32():
    """获取已配置 64 位安全 argtypes/restype 的 user32，防止 HWND_TOPMOST(-1) 等被截断导致 SetWindowPos 静默失败。"""
    global _WIN32_USER32_READY
    user32 = ctypes.windll.user32
    if not _WIN32_USER32_READY and sys.platform == "win32":
        from ctypes import wintypes

        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = wintypes.LONG
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        user32.SetWindowLongW.restype = wintypes.LONG
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HMONITOR
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        _WIN32_USER32_READY = True
    return user32


def is_win32_window_actually_visible(hwnd: int) -> bool:
    """检查窗口在 Win32 层是否真实可见且未被最小化（防止 Win+D 或隐藏宿主导致的 Qt/Win32 状态脱节）。"""
    if sys.platform != "win32" or not hwnd:
        return True
    try:
        from ctypes import wintypes

        user32 = _get_user32()
        h = wintypes.HWND(hwnd)
        return bool(user32.IsWindowVisible(h)) and not bool(user32.IsIconic(h))
    except Exception:
        return True


def is_win32_topmost(hwnd: int) -> bool:
    """检查窗口当前是否仍处于 Windows 原生 TOPMOST 层级。"""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        from ctypes import wintypes

        GWL_EXSTYLE = -20
        WS_EX_TOPMOST = 0x00000008
        return bool(_get_user32().GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE) & WS_EX_TOPMOST)
    except Exception:
        return False


def _win32_has_adjacent_monitor(hwnd: int, edge: str, probe_offset: int = 12) -> bool | None:
    """
    在物理像素坐标系中检查当前显示器外侧是否存在相邻显示器（修复 125%/150% 缩放多屏时
    Qt 逻辑坐标出现空隙导致共享内边被误判为外边贴边的问题）。
    """
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        from ctypes import wintypes

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        user32 = _get_user32()
        MONITOR_DEFAULTTONEAREST = 2
        cur_hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST)
        if not cur_hmon:
            return None
        cur_info = _MONITORINFO()
        cur_info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(cur_hmon, ctypes.byref(cur_info)):
            return None

        win_rc = wintypes.RECT()
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(win_rc)):
            return None

        cx = (win_rc.left + win_rc.right) // 2
        cy = (win_rc.top + win_rc.bottom) // 2
        if edge == "left":
            px, py = cur_info.rcMonitor.left - probe_offset, cy
        elif edge == "right":
            px, py = cur_info.rcMonitor.right + probe_offset, cy
        else:
            px, py = cx, cur_info.rcMonitor.top - probe_offset

        found = [False]
        monitor_enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            wintypes.LPARAM,
        )

        def _cb(hmon, _hdc, lprect, _lparam):
            if hmon == cur_hmon:
                return True
            r = lprect.contents
            if r.left <= px < r.right and r.top <= py < r.bottom:
                found[0] = True
                return False
            return True

        cb_fn = monitor_enum_proc(_cb)
        user32.EnumDisplayMonitors(None, None, cb_fn, 0)
        return found[0]
    except Exception:
        return None


def set_win32_topmost(hwnd: int, topmost: bool) -> None:
    """调用 Windows 原生 API 强制置顶或取消置顶（不抢占当前输入焦点）"""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        from ctypes import wintypes

        HWND_TOPMOST = wintypes.HWND(-1)
        HWND_NOTOPMOST = wintypes.HWND(-2)
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        if topmost:
            flags |= SWP_SHOWWINDOW
        _get_user32().SetWindowPos(
            wintypes.HWND(hwnd),
            HWND_TOPMOST if topmost else HWND_NOTOPMOST,
            0,
            0,
            0,
            0,
            flags,
        )
    except Exception:
        pass


def is_win32_window_obscured(hwnd: int) -> bool:
    """判断可见窗口是否被其他窗口遮挡或已被最小化（避免未置顶时被其他程序盖住，点托盘图标反而将其隐藏）。"""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        from ctypes import wintypes

        user32 = _get_user32()
        h_win = wintypes.HWND(hwnd)
        if not user32.IsWindowVisible(h_win) or user32.IsIconic(h_win):
            return True
        rc = wintypes.RECT()
        if not user32.GetWindowRect(h_win, ctypes.byref(rc)):
            return False
        w = rc.right - rc.left
        h = rc.bottom - rc.top
        if w < 10 or h < 10:
            return True
        GA_ROOT = 2
        pts = (
            (rc.left + w // 2, rc.top + h // 2),
            (rc.left + w // 4, rc.top + h // 4),
            (rc.right - w // 4, rc.top + h // 4),
            (rc.left + w // 4, rc.bottom - h // 4),
            (rc.right - w // 4, rc.bottom - h // 4),
            (rc.left + w // 2, rc.top + 12),
            (rc.left + w // 2, rc.bottom - 12),
        )
        covered = 0
        for px, py in pts:
            hit = user32.WindowFromPoint(wintypes.POINT(px, py))
            root = user32.GetAncestor(hit, GA_ROOT) if hit else 0
            if int(root or 0) != int(hwnd):
                covered += 1
        return covered >= 2
    except Exception:
        return False


def raise_win32_window(hwnd: int, topmost: bool, force_front: bool = False) -> None:
    """将窗口抬升至可见最前（不抢输入焦点）；非置顶态传 force_front=True 时通过瞬时 TOPMOST->NOTOPMOST 越过前台窗口。"""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        from ctypes import wintypes

        HWND_TOPMOST = wintypes.HWND(-1)
        HWND_NOTOPMOST = wintypes.HWND(-2)
        HWND_TOP = wintypes.HWND(0)
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW
        user32 = _get_user32()
        if topmost:
            user32.SetWindowPos(wintypes.HWND(hwnd), HWND_TOPMOST, 0, 0, 0, 0, flags)
        elif force_front:
            # Windows 上对未激活非置顶窗口仅用 HWND_TOP 无法盖过当前前台应用；
            # 瞬时置顶再立即取消置顶可 100% 提到所有普通窗口最前且不残留 Pin 状态
            user32.SetWindowPos(wintypes.HWND(hwnd), HWND_TOPMOST, 0, 0, 0, 0, flags)
            user32.SetWindowPos(
                wintypes.HWND(hwnd),
                HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        else:
            user32.SetWindowPos(wintypes.HWND(hwnd), HWND_TOP, 0, 0, 0, 0, flags)
    except Exception:
        pass


class FluentGroupTabButton(QPushButton):
    """WinUI 3 分组标签按钮：支持原生 checkable 语义 + 底部居中 12px×2px 系统强调色圆角指示条。"""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCheckable(True)
        self._indicator_color = QColor("#60CDFF")
        self._indicator_muted = False

    def set_indicator(self, color: QColor, muted: bool) -> None:
        self._indicator_color = QColor(color)
        self._indicator_muted = muted
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self.isChecked():
            return
        w, h = float(self.width()), float(self.height())
        if w < 12.0 or h < 10.0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        col = QColor(self._indicator_color)
        if self._indicator_muted:
            col.setAlpha(180)
        pill_w = min(14.0, max(8.0, w * 0.42))
        pill_h = 2.0
        px = (w - pill_w) / 2.0
        py = h - pill_h - 0.5
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(px, py, pill_w, pill_h), 1.0, 1.0)
        p.end()


class MainCardFrame(QFrame):
    """Windows 11 主卡片容器：顶层窗口统一负责清底，本层仅在降级模式绘制圆角实底，正常模式仅绘极轻缩放抓手。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        theme: FluentTheme | None = None,
        backdrop_active: bool = False,
    ) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
        self._backdrop_active: bool = backdrop_active

    def set_theme(self, theme: FluentTheme, backdrop_active: bool) -> None:
        self._theme = theme
        self._backdrop_active = backdrop_active
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        t = self._theme

        if not self._backdrop_active:
            rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            card_path = QPainterPath()
            card_path.addRoundedRect(rect, 8.0, 8.0)
            p.fillPath(card_path, t.card_fallback_bg)
            border_grad = QLinearGradient(0, 0, 0, h)
            border_grad.setColorAt(0.0, t.card_stroke_top)
            border_grad.setColorAt(0.5, t.card_stroke_mid)
            border_grad.setColorAt(1.0, t.card_stroke_bot)
            p.setPen(QPen(border_grad, 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(card_path)

        # Windows 11 风格：不绘制系统窗口的斜纹缩放抓手，静置与悬停都保持卡片整洁；
        # 窗口仍支持 8 方向拖拽缩放（光标自动切换为斜向双箭头）。
        p.end()


class EdgeStripFrame(QWidget):
    """靠边自动隐藏后的 Windows 11 Fluent 极细贴边条（5px）：带系统强调色指示微条，鼠标划过立即展开"""

    def __init__(self, parent: QWidget | None = None, theme: FluentTheme | None = None) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
        self._edge: str = "right"
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_TranslucentBackground)

    def set_theme(self, theme: FluentTheme) -> None:
        self._theme = theme
        self.update()

    def set_edge(self, edge: str) -> None:
        self._edge = edge
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        if w <= 0 or h <= 0:
            p.end()
            return
        t = self._theme
        rect = QRectF(0.25, 0.25, max(1.0, w - 0.5), max(1.0, h - 0.5))
        radius = min(2.2, min(w, h) / 2.0)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        p.fillPath(path, t.edge_bg)
        p.setPen(QPen(t.edge_border, 0.75))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

        # 中央 Windows 11 Accent 指示微条，余光一眼定位
        p.setPen(Qt.NoPen)
        p.setBrush(t.edge_pill)
        if self._edge == "top":
            pill_w = min(38.0, max(14.0, w * 0.24))
            p.drawRoundedRect(QRectF((w - pill_w) / 2.0, max(0.9, h - 2.4), pill_w, 1.5), 0.75, 0.75)
        else:
            pill_h = min(38.0, max(14.0, h * 0.24))
            px = 1.1 if self._edge == "left" else max(0.7, w - 2.5)
            p.drawRoundedRect(QRectF(px, (h - pill_h) / 2.0, 1.5, pill_h), 0.75, 0.75)
        p.end()


class GroupNameDialog(QDialog):
    """Windows 11 原生 Fluent 分组命名弹窗"""

    def __init__(
        self,
        title: str,
        initial: str = "",
        theme: FluentTheme | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
        self._uses_dwm: bool = is_win11_or_newer()
        self._backdrop_active: bool = False
        self._drag_pos: QPoint | None = None
        t = self._theme

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog | Qt.WindowStaysOnTopHint)
        if self._uses_dwm:
            prepare_backdrop_widget(self)
        else:
            self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(264)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0) if self._uses_dwm else outer.setContentsMargins(6, 6, 6, 6)
        card = QFrame(self)
        card.setObjectName("GroupDlgCard")
        self._card = card
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        lbl = QLabel(title, card)
        lbl.setFont(make_ui_font(16, QFont.DemiBold))
        self._title_lbl = lbl
        lay.addWidget(lbl)

        self.edit = QLineEdit(initial, card)
        self.edit.setMaxLength(8)
        self.edit.setPlaceholderText("输入简短分组名（如：持仓 / 科技）")
        self.edit.setFixedHeight(32)
        self.edit.returnPressed.connect(self.accept)
        self.edit.selectAll()
        lay.addWidget(self.edit)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch()
        btn_cancel = QPushButton("取消", card)
        btn_cancel.setFixedHeight(32)
        btn_cancel.setMinimumWidth(68)
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        self._btn_cancel = btn_cancel

        btn_ok = QPushButton("确定", card)
        btn_ok.setFixedHeight(32)
        btn_ok.setMinimumWidth(68)
        btn_ok.setCursor(Qt.PointingHandCursor)
        btn_ok.clicked.connect(self.accept)
        self._btn_ok = btn_ok
        row.addWidget(btn_cancel)
        row.addWidget(btn_ok)
        lay.addLayout(row)
        self.apply_theme(t)
        self.edit.setFocus()

    def _sync_card_style(self) -> None:
        t = self._theme
        if self._uses_dwm and self._backdrop_active:
            self._card.setStyleSheet("QFrame#GroupDlgCard { background: transparent; border: none; }")
        else:
            self._card.setStyleSheet(
                f"""
                QFrame#GroupDlgCard {{
                    background-color: {t.flyout_bg};
                    border: 1px solid {t.flyout_border};
                    border-radius: 8px;
                }}
                """
            )

    def apply_theme(self, theme: FluentTheme) -> None:
        self._theme = theme
        t = theme
        if self._uses_dwm and self.isVisible():
            prepare_backdrop_widget(self)
            res = apply_win11_backdrop(self, t, corner_preference=2, enable_backdrop=True)
            self._backdrop_active = res.ok
        self._sync_card_style()
        self._title_lbl.setStyleSheet(f"color: {t.text_primary}; background: transparent;")
        self.edit.setStyleSheet(fluent_input_qss(t, font_px=14))
        self._btn_cancel.setStyleSheet(fluent_secondary_btn_qss(t, height_px=32, font_px=14))
        self._btn_ok.setStyleSheet(fluent_primary_btn_qss(t, height_px=32, font_px=14))
        self.repaint()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._uses_dwm:
            res = apply_win11_backdrop(self, self._theme, corner_preference=2, enable_backdrop=True)
            self._backdrop_active = res.ok
            self._sync_card_style()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._uses_dwm:
            clear_backdrop_background(self, self._theme, self._backdrop_active)
            return
        super().paintEvent(event)

    def group_name(self) -> str:
        return self.edit.text().strip()[:8]

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_pos = None


class FloatingTickerWindow(QWidget):
    """桌面悬浮看盘主窗口（支持 8 方向自由缩放、极简分组时段切换、靠边自动隐藏、VWAP 均价线）"""

    RESIZE_MARGIN = 6
    CORNER_MARGIN = 11
    EDGE_SNAP_MARGIN = 14
    EDGE_STRIP_THICKNESS = 5
    EDGE_HIDE_DELAY_MS = 220
    ANOMALY_RETRACT_DELAY_MS = 1220
    MIN_WIDTH = 165
    MAX_WIDTH = 680
    MIN_HEIGHT = 96
    MAX_HEIGHT = 900

    def __init__(self) -> None:
        super().__init__(get_hidden_taskbar_owner())
        self._initializing: bool = True
        self.cfg = load_config()
        self._uses_dwm: bool = is_win11_or_newer()
        self._backdrop_active: bool = False
        self._last_backdrop_result: BackdropResult | None = None
        self._active_dialog: QDialog | None = None
        self._theme: FluentTheme = self._build_current_theme()
        apply_app_theme(self._theme)
        _CrosshairHud.set_global_theme(self._theme)
        self._rows: dict[str, StockRowWidget] = {}
        self._group_buttons: dict[str, FluentGroupTabButton] = {}
        self._quote_cache: dict[str, StockQuote] = {}
        self._turnover_cache: MarketTurnover | None = None
        self._worker: QuoteFetchWorker | None = None
        self._pending_refresh: bool = False
        self._pending_manual: bool = False
        self._pending_force_full: bool = False
        self._tray_menu: QMenu | None = None
        self._hovered: bool = False
        self._modal_open: bool = False
        self._drag_pos: QPoint | None = None
        self._resizing_edges: set[str] = set()
        self._resize_start_global: QPoint = QPoint()
        self._resize_start_geom: QRect = QRect()
        self._manual_height: bool = isinstance(self.cfg.get("window_height"), int)
        self._last_toolbar_state: tuple[bool, int, bool, bool, str] | None = None
        self._last_sse_colors: tuple[str, str, str] = ("", "", "")
        self._last_full_refresh_ts: float = 0.0
        self._last_full_refresh_minute: str = ""
        self._last_refresh_ts: float = 0.0
        self._last_calendar_date: str = datetime.now().strftime("%Y%m%d")
        self._manual_group_override_key: tuple[str, str] | None = None
        # 异动检测状态：secid -> {"date", "last_ts", "history": [(ts, price, pct)], "last_dir", "last_trigger_ts"}
        self._anomaly_state: dict[str, dict] = {}
        self._anomaly_auto_expand_active: bool = False
        self._pending_anomaly_sweeps: list[tuple[str, str]] = []

        # 靠边自动隐藏状态
        self._docked_edge: str | None = (
            self.cfg.get("docked_edge")
            if bool(self.cfg.get("edge_auto_hide", True))
            else None
        )
        self._edge_collapsed: bool = False
        self._edge_animating: bool = False
        self._expand_grace_until: float = 0.0
        self._last_tray_action_ts: float = 0.0
        self._expanded_geom: QRect = QRect()
        # 只在用户选定位置时更新。唤醒期间系统搬动窗口、临时降分辨率都不改变它。
        self._dock_anchor: tuple[str, QPoint] | None = None

        # 启动前先按交易时段自动匹配分组（仅当目标分组非空时切换）
        self._check_auto_group_switch(is_startup=True)

        self._setup_window_flags()
        self._build_ui()
        self._rebuild_group_tabs()
        self._rebuild_rows(preserve_height=self._manual_height)
        self._apply_window_geometry()
        self._expanded_geom = QRect(self.geometry())
        if self._docked_edge and self._detect_dockable_edge(self.frameGeometry()) != self._docked_edge:
            self._docked_edge = None
        self._remember_dock_position()
        self._initializing = False
        self._apply_responsive_layout()
        self._apply_opacity()
        self._setup_tray()
        self._setup_hotkey()

        # 安装全局事件过滤，确保任意边/角缩放光标与拖拽不被子控件截断
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        # Ctrl+滚轮透明度防抖保存定时器
        self._opacity_save_timer = QTimer(self)
        self._opacity_save_timer.setSingleShot(True)
        self._opacity_save_timer.setInterval(350)
        self._opacity_save_timer.timeout.connect(self._commit_opacity_change)

        # 靠边自动隐藏：离开延时收起 + 收起后边缘鼠标接近检测 + 平滑几何动画
        self._edge_hide_timer = QTimer(self)
        self._edge_hide_timer.setSingleShot(True)
        self._edge_hide_timer.setInterval(self.EDGE_HIDE_DELAY_MS)
        self._edge_hide_timer.timeout.connect(self._try_collapse_to_edge)

        # 托盘/老板键唤起非置顶窗口时，短暂保顶 180ms 跨越 Win11 托盘折叠弹窗关闭后的焦点回弹，再释放为普通最前
        self._restore_topmost_release_timer = QTimer(self)
        self._restore_topmost_release_timer.setSingleShot(True)
        self._restore_topmost_release_timer.setInterval(180)
        self._restore_topmost_release_timer.timeout.connect(self._release_temp_topmost_after_restore)

        self._anomaly_retract_timer = QTimer(self)
        self._anomaly_retract_timer.setSingleShot(True)
        self._anomaly_retract_timer.timeout.connect(self._try_retract_after_anomaly)

        self._edge_cursor_poll = QTimer(self)
        self._edge_cursor_poll.setInterval(50)
        self._edge_cursor_poll.timeout.connect(self._poll_cursor_for_edge_expand)

        self._screen_settle_timer = QTimer(self)
        self._screen_settle_timer.setSingleShot(True)
        self._screen_settle_timer.setInterval(800)
        self._screen_settle_timer.timeout.connect(self._restore_after_screen_change)
        for screen in QApplication.screens():
            self._watch_screen(screen)
        app.screenAdded.connect(self._watch_screen)
        app.screenAdded.connect(self._schedule_screen_restore)
        app.screenRemoved.connect(self._schedule_screen_restore)

        self._edge_anim = QVariantAnimation(self)
        self._edge_anim.setDuration(85)
        self._edge_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._edge_anim.valueChanged.connect(self._on_edge_anim_value)
        self._edge_anim.finished.connect(self._on_edge_anim_finished)

        # 定时刷新行情
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._on_refresh_timer)

        # Pin 置顶巩固定时器
        self._pin_timer = QTimer(self)
        self._pin_timer.setInterval(2000)
        self._pin_timer.timeout.connect(self._enforce_topmost)
        if self.cfg.get("always_on_top", False):
            self._pin_timer.start()

        # Windows 11 系统深浅色与强调色实时跟随监听
        if app is not None and hasattr(app.styleHints(), "colorSchemeChanged"):
            try:
                app.styleHints().colorSchemeChanged.connect(lambda _scheme: self._poll_system_theme())
            except Exception:
                pass
        self._theme_poll_timer = QTimer(self)
        self._theme_poll_timer.setInterval(3000)
        self._theme_poll_timer.timeout.connect(self._poll_system_theme)
        self._theme_poll_timer.start()

        QTimer.singleShot(180, self._enforce_topmost)
        if bool(self.cfg.get("click_through", False)):
            QTimer.singleShot(90, lambda: self._apply_click_through(True, notify=False))
        elif (
            self._docked_edge
            and bool(self.cfg.get("edge_auto_hide", True))
            and not bool(self.cfg.get("always_on_top", False))
        ):
            self._edge_hide_timer.start(1200)
        QTimer.singleShot(220, self._sync_window_topmost)

    def _setup_window_flags(self) -> None:
        self.setWindowTitle("看盘小助手")
        if self._uses_dwm:
            # 挂载在隐形 Tool 宿主下使用 Qt.Window，既不占任务栏又获得完整 Win11 原生深邃投影
            flags = Qt.FramelessWindowHint | Qt.Window
        else:
            flags = Qt.FramelessWindowHint | Qt.Tool
        if self.cfg.get("always_on_top", False):
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        if self._uses_dwm:
            prepare_backdrop_widget(self)
        else:
            self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_AlwaysShowToolTips, True)
        self.setMouseTracking(True)
        self.setMinimumSize(self.MIN_WIDTH, self.MIN_HEIGHT)
        self.setMaximumSize(self.MAX_WIDTH, self.MAX_HEIGHT)

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._uses_dwm:
            clear_backdrop_background(self, self._theme, self._backdrop_active)
            return
        super().paintEvent(event)

    def _apply_backdrop(self) -> None:
        if not self._uses_dwm or not self.isVisible():
            self._backdrop_active = False
            return
        corner = 1 if self._edge_collapsed else 2
        res = apply_win11_backdrop(
            self,
            self._theme,
            corner_preference=corner,
            enable_backdrop=True,
        )
        self._last_backdrop_result = res
        self._backdrop_active = res.ok
        self.card.set_theme(self._theme, self._backdrop_active)

    def _apply_static_surface_styles(self) -> None:
        t = self._theme
        self.card.set_theme(t, self._backdrop_active)
        self.edge_strip.set_theme(t)
        self.scroll_area.setStyleSheet(
            f"""
            QScrollArea#ListCanvas {{
                background-color: {t.layer_bg};
                border: 1px solid {t.layer_border};
                border-radius: 8px;
            }}
            {scrollbar_qss(t, width=4)}
            """
        )
        self.empty_label.setObjectName("EmptyLabel")
        self.empty_label.setStyleSheet(
            f"QLabel#EmptyLabel {{ color: {t.text_secondary}; font-size: 13px; font-family: {FONT_UI_FAMILY}; "
            f"background-color: {t.layer_bg}; border: 1px solid {t.layer_border}; border-radius: 8px; }}"
        )
        self.sse_bar.setStyleSheet(
            f"""
            QFrame#SseBar {{
                background-color: {t.layer_bg};
                border: 1px solid {t.layer_border};
                border-radius: 8px;
            }}
            """
        )
        self.sse_title_label.setObjectName("SseTitle")
        self.sse_title_label.setStyleSheet(f"QLabel#SseTitle {{ color: {t.text_primary}; background: transparent; }}")
        self.sse_sparkline.set_theme(t)

    def _build_current_theme(self) -> FluentTheme:
        return build_fluent_theme(
            str(self.cfg.get("theme_mode", "system")),
            str(self.cfg.get("backdrop_material", "acrylic")),
            bool(self.cfg.get("follow_system_transparency", True)),
        )

    def _poll_system_theme(self) -> None:
        new_theme = self._build_current_theme()
        if (
            new_theme.signature != self._theme.signature
            or new_theme.mode_setting != self._theme.mode_setting
            or new_theme.material_setting != self._theme.material_setting
        ):
            self._theme = new_theme
            self._apply_theme(force=True)

    def set_theme_mode(self, mode: str) -> None:
        if mode not in ("system", "dark", "light"):
            return
        self.cfg["theme_mode"] = mode
        save_config(self.cfg)
        self._theme = self._build_current_theme()
        self._apply_theme(force=True)

    def set_backdrop_material(self, material: str) -> None:
        if material not in ("acrylic_clear", "acrylic", "acrylic_deep", "mica", "mica_alt", "solid"):
            return
        self.cfg["backdrop_material"] = material
        save_config(self.cfg)
        self._theme = self._build_current_theme()
        self._apply_theme(force=True)

    def toggle_follow_system_transparency(self) -> None:
        self.cfg["follow_system_transparency"] = not bool(self.cfg.get("follow_system_transparency", True))
        save_config(self.cfg)
        self._theme = self._build_current_theme()
        self._apply_theme(force=True)

    def _apply_theme(self, force: bool = False) -> None:
        t = self._theme
        apply_app_theme(t)
        if self._uses_dwm:
            prepare_backdrop_widget(self)
        _CrosshairHud.set_global_theme(t)
        self._apply_static_surface_styles()
        self._last_sse_colors = ("", "", "")
        self._last_toolbar_state = None
        for row in self._rows.values():
            row.apply_theme(t)
        self._apply_row_styles()
        if self._turnover_cache is not None:
            self._update_sse_bar(self._turnover_cache)
        else:
            self._apply_sse_label_colors(t.sse_amt_hex, t.sse_pred_hex, t.text_secondary)
        self._set_toolbar_muted(not self._hovered)
        if hasattr(self, "tray_icon"):
            self.tray_icon.setIcon(create_tray_icon(t))
        self._sync_tray_menu()
        self._apply_backdrop()
        if self._active_dialog is not None and hasattr(self._active_dialog, "apply_theme"):
            try:
                self._active_dialog.apply_theme(t)
            except Exception:
                pass
        if force:
            self.repaint()
            QTimer.singleShot(0, self._reapply_backdrop_and_repaint)

    def _reapply_backdrop_and_repaint(self) -> None:
        if not self.isVisible():
            return
        if self._uses_dwm:
            prepare_backdrop_widget(self)
        self._apply_backdrop()
        self.repaint()

    def _build_ui(self) -> None:
        self._outer_layout = QVBoxLayout(self)
        if self._uses_dwm:
            self._outer_layout.setContentsMargins(0, 0, 0, 0)
        else:
            self._outer_layout.setContentsMargins(2, 2, 2, 2)

        self.card = MainCardFrame(self, theme=self._theme, backdrop_active=self._backdrop_active)
        self.card.setObjectName("MainCard")
        self.card.setStyleSheet("QFrame#MainCard { background: transparent; border: none; }")
        self._outer_layout.addWidget(self.card)

        self.edge_strip = EdgeStripFrame(self, theme=self._theme)
        self.edge_strip.hide()
        self._outer_layout.addWidget(self.edge_strip)

        root = QVBoxLayout(self.card)
        root.setContentsMargins(self.ROOT_PAD_X, self.ROOT_PAD_TOP, self.ROOT_PAD_X, self.ROOT_PAD_BOTTOM)
        root.setSpacing(self.ROOT_SPACING)

        # Windows 11 Fluent 紧凑顶栏：左侧 NavigationView 风格分组标签，右侧 CommandBar 风格 Subtle 图标按钮
        self.header_bar = QWidget(self.card)
        self.header_bar.setFixedHeight(22)
        self._header_layout = QHBoxLayout(self.header_bar)
        header_layout = self._header_layout
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(2)

        self.group_bar = QWidget(self.header_bar)
        self.group_bar.setObjectName("GroupBar")
        self.group_bar.setStyleSheet("QWidget#GroupBar { background: transparent; }")
        self._group_bar_layout = QHBoxLayout(self.group_bar)
        self._group_bar_layout.setContentsMargins(0, 0, 0, 0)
        self._group_bar_layout.setSpacing(2)

        self.btn_group_more = QPushButton("", self.header_bar)
        self.btn_group_more.setFixedSize(16, 18)
        self.btn_group_more.setIconSize(QSize(10, 10))
        self.btn_group_more.setAttribute(Qt.WA_AlwaysShowToolTips, True)
        self.btn_group_more.setCursor(Qt.PointingHandCursor)
        self.btn_group_more.clicked.connect(self._show_group_overflow_menu)
        self.btn_group_more.hide()

        self.btn_pin = QPushButton("", self.header_bar)
        self.btn_pin.setCheckable(True)
        self.btn_pin.setChecked(bool(self.cfg.get("always_on_top", False)))
        self.btn_pin.setFixedSize(18, 18)
        self.btn_pin.setIconSize(QSize(12, 12))
        self.btn_pin.setAttribute(Qt.WA_AlwaysShowToolTips, True)
        self.btn_pin.setCursor(Qt.PointingHandCursor)
        self.btn_pin.clicked.connect(self.toggle_always_on_top)

        self.btn_add = self._make_icon_btn(
            "", "添加自选：搜索添加 A股 / ETF / 板块 / 港股 / 美股", self.open_search_dialog
        )
        self.btn_add.setIconSize(QSize(12, 12))
        self.btn_mode = self._make_icon_btn(
            "", "显示模式：切换「极简纯图」/「完整行情」", self.toggle_minimal_mode
        )
        self.btn_mode.setCheckable(True)
        self.btn_mode.setChecked(bool(self.cfg.get("minimal_mode", True)))
        self.btn_mode.setIconSize(QSize(12, 12))
        self.btn_refresh = self._make_icon_btn(
            "", "立即刷新：手动拉取最新分时走势与行情", lambda: self.refresh_quotes(force_full=True, manual=True)
        )
        self.btn_refresh.setIconSize(QSize(12, 12))
        self.btn_menu = QPushButton("", self.header_bar)
        self.btn_menu.setFixedSize(18, 18)
        self.btn_menu.setIconSize(QSize(12, 12))
        self.btn_menu.setAttribute(Qt.WA_AlwaysShowToolTips, True)
        self.btn_menu.setToolTip("更多设置：主题外观、显示选项、异动扫光提醒与快捷键")
        self.btn_menu.setCursor(Qt.PointingHandCursor)
        self.btn_menu.clicked.connect(self._show_main_menu_from_button)
        self.btn_hide = self._make_icon_btn("", "隐藏到托盘：老板键一键显隐", self._hide_to_tray)
        self.btn_hide.setIconSize(QSize(12, 12))

        header_layout.addWidget(self.group_bar, 0, Qt.AlignVCenter)
        header_layout.addWidget(self.btn_group_more, 0, Qt.AlignVCenter)
        header_layout.addStretch(1)

        # CommandBar 分隔线：把「置顶 / 添加 / 视图 / 刷新」等数据操作与外观类操作在视觉上分组
        self._toolbar_divider = QFrame(self.header_bar)
        self._toolbar_divider.setObjectName("ToolbarDivider")
        self._toolbar_divider.setFixedWidth(1)
        self._toolbar_divider.setFixedHeight(14)
        self._toolbar_divider.setStyleSheet("QFrame#ToolbarDivider { background: transparent; border: none; }")
        header_layout.addWidget(self._toolbar_divider, 0, Qt.AlignVCenter)

        # 第一组：数据操作（置顶 Pin / 添加自选）
        for btn in (self.btn_pin, self.btn_add):
            header_layout.addWidget(btn, 0, Qt.AlignVCenter)
        # 组内留白：Fluent CommandBar 组间距
        self._toolbar_cluster_gap = QWidget(self.header_bar)
        self._toolbar_cluster_gap.setFixedWidth(6)
        self._toolbar_cluster_gap.setStyleSheet("background: transparent;")
        header_layout.addWidget(self._toolbar_cluster_gap)
        # 第二组：视图与窗口（显示模式 / 立即刷新 / 设置 / 收起）
        for btn in (self.btn_mode, self.btn_refresh, self.btn_menu, self.btn_hide):
            header_layout.addWidget(btn, 0, Qt.AlignVCenter)
        root.addWidget(self.header_bar)

        # 股票列表区域（Windows 11 Fluent Layer Card）
        self.scroll_area = QScrollArea(self.card)
        self.scroll_area.setObjectName("ListCanvas")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.viewport().setObjectName("ListViewport")
        self.scroll_area.viewport().setStyleSheet("QWidget#ListViewport { background: transparent; }")

        self.list_container = QWidget()
        self.list_container.setObjectName("ListContainer")
        self.list_container.setStyleSheet("QWidget#ListContainer { background: transparent; }")
        self.rows_layout = QVBoxLayout(self.list_container)
        self.rows_layout.setContentsMargins(3, 3, 3, 3)
        self.rows_layout.setSpacing(2)
        self.scroll_area.setWidget(self.list_container)
        root.addWidget(self.scroll_area, 1)

        # 空状态提示
        self.empty_label = QLabel("点 + 添加自选标的", self.card)
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setMinimumHeight(32)
        self.empty_label.hide()
        root.addWidget(self.empty_label, 1)

        # 底部：Windows 11 Fluent Layer Card「两市额+较昨增减 | 今/昨双曲线 | 实时总额+全天预计」
        self.sse_bar = QFrame(self.card)
        self.sse_bar.setObjectName("SseBar")
        self.sse_bar.setFixedHeight(40)
        self._sse_layout = QHBoxLayout(self.sse_bar)
        self._sse_layout.setContentsMargins(6, 3, 6, 3)
        self._sse_layout.setSpacing(4)

        self.sse_left_box = QWidget(self.sse_bar)
        self.sse_left_box.setFixedWidth(48)
        sse_label_col_layout = QVBoxLayout(self.sse_left_box)
        sse_label_col_layout.setContentsMargins(0, 0, 0, 0)
        sse_label_col_layout.setSpacing(0)

        self.sse_title_label = QLabel("两市额", self.sse_left_box)
        self.sse_title_label.setObjectName("SseTitle")
        self.sse_title_label.setFont(make_ui_font(11, QFont.Normal))

        self.sse_diff_label = QLabel("--", self.sse_left_box)
        self.sse_diff_label.setObjectName("SseDiff")
        self.sse_diff_label.setFont(make_metric_font(10, QFont.Normal))
        self.sse_diff_label.setStyleSheet(f"QLabel#SseDiff {{ color: {self._theme.text_secondary}; background: transparent; }}")

        sse_label_col_layout.addWidget(self.sse_title_label)
        sse_label_col_layout.addWidget(self.sse_diff_label)

        # 今 vs 昨 累计成交额双曲线缩略图 + 预测虚线
        self.sse_sparkline = SparklineWidget(self.sse_bar, series_mode="turnover", theme=self._theme)

        # 右侧：实时总成交额 + 全天预计成交额
        self.sse_right_box = QWidget(self.sse_bar)
        self.sse_right_box.setFixedWidth(64)
        sse_right_layout = QVBoxLayout(self.sse_right_box)
        sse_right_layout.setContentsMargins(0, 0, 0, 0)
        sse_right_layout.setSpacing(0)

        self.sse_amt_label = QLabel("--", self.sse_right_box)
        self.sse_amt_label.setObjectName("SseAmt")
        self.sse_amt_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.sse_amt_label.setFont(make_metric_font(11, QFont.DemiBold))
        self.sse_amt_label.setStyleSheet(f"QLabel#SseAmt {{ color: {self._theme.sse_amt_hex}; background: transparent; }}")

        self.sse_pred_label = QLabel("预--", self.sse_right_box)
        self.sse_pred_label.setObjectName("SsePred")
        self.sse_pred_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.sse_pred_label.setFont(make_metric_font(10, QFont.Normal))
        self.sse_pred_label.setStyleSheet(f"QLabel#SsePred {{ color: {self._theme.sse_pred_hex}; background: transparent; }}")

        sse_right_layout.addWidget(self.sse_amt_label)
        sse_right_layout.addWidget(self.sse_pred_label)

        self._sse_layout.addWidget(self.sse_left_box)
        self._sse_layout.addWidget(self.sse_sparkline, 1)
        self._sse_layout.addWidget(self.sse_right_box)
        self.sse_bar.setVisible(bool(self.cfg.get("show_sse_volume", True)))
        root.addWidget(self.sse_bar)

        self._apply_static_surface_styles()
        self._update_mode_button_style()
        self._set_toolbar_muted(True)

    # ---- Windows 11 Fluent 4/8px 栅格度量 ----
    # 窗口宽 < 220 走紧凑档（贴近 WinUI 3 Compact 密度），>= 300 走标准档。
    ROOT_PAD_X = 8
    ROOT_PAD_TOP = 6
    ROOT_PAD_BOTTOM = 8
    ROOT_SPACING = 6

    @staticmethod
    def _header_metrics(win_w: int) -> dict:
        """按窗口宽度返回顶栏密度档位（按钮触达区、图标尺寸、顶栏高度、分组标签规格）。"""
        if win_w >= 300:
            btn, icon, bar_h = 24, 14, 28
        elif win_w >= 220:
            btn, icon, bar_h = 22, 13, 26
        else:
            # 工具区须让位给分组标签：165px 极窄下 6 个 18px 按钮恰好不挤压标签
            btn, icon, bar_h = 18, 12, 22
        tab_h = 24 if win_w >= 280 else (22 if win_w >= 220 else 20)
        if win_w < 180:
            tab_extra_w, tab_pad_x, more_w = 6, 2, 10
        else:
            tab_extra_w = 12 if win_w >= 190 else 9
            tab_pad_x = 6 if win_w >= 280 else (4 if win_w >= 190 else 3)
            more_w = 18 if win_w >= 220 else 15
        return {
            "btn": btn,
            "icon": icon,
            "bar_h": bar_h,
            "gap": 1 if win_w < 180 else 2,
            "cluster_gap": 6,
            "tab_h": tab_h,
            "tab_font": 13 if win_w >= 280 else (12 if win_w >= 190 else 11),
            "tab_pad_x": tab_pad_x,
            "tab_extra_w": tab_extra_w,
            "tab_spacing": 1 if win_w < 180 else 2,
            "tab_min_w": 14 if win_w < 180 else 18,
            "more_w": more_w,
        }

    def _make_icon_btn(self, text: str, tooltip: str, slot) -> QPushButton:
        btn = QPushButton(text, self.header_bar)
        btn.setFixedSize(18, 18)
        btn.setAttribute(Qt.WA_AlwaysShowToolTips, True)
        btn.setToolTip(tooltip)
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(slot)
        return btn

    def _rebuild_group_tabs(self) -> None:
        while self._group_bar_layout.count():
            item = self._group_bar_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._group_buttons.clear()

        groups = self.cfg.get("groups", [])
        sched_labels = {"cn": "白天自动切换", "us": "夜间自动切换", "none": "手动分组"}
        for g in groups:
            gid = g["id"]
            gname = str(g.get("name") or "自选")
            display = gname[:4]
            btn = FluentGroupTabButton(display, self.group_bar)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setAttribute(Qt.WA_AlwaysShowToolTips, True)
            btn.setFixedHeight(self._header_metrics(self.width())["tab_h"])
            btn.setContextMenuPolicy(Qt.CustomContextMenu)
            sched_txt = sched_labels.get(g.get("schedule", "none"), "手动分组")
            btn.setToolTip(f"分组「{gname}」（{len(g.get('stocks', []))} 只 · {sched_txt}）\n点击切换 / 顶栏滚轮切组 / 右键管理")
            btn.clicked.connect(lambda checked=False, target_id=gid: self._switch_group(target_id, manual=True))
            btn.customContextMenuRequested.connect(
                lambda pos, target_id=gid, b=btn: self._show_group_context_menu(target_id, b.mapToGlobal(pos))
            )
            self._group_bar_layout.addWidget(btn)
            self._group_buttons[gid] = btn

        self._last_toolbar_state = None
        self._update_group_tab_styles(muted=not self._hovered)

    def _update_group_tab_styles(self, muted: bool = False) -> None:
        t = self._theme
        active_id = str(self.cfg.get("active_group_id") or "")
        win_w = max(self.MIN_WIDTH, self.width())
        hm = self._header_metrics(win_w)
        wide = win_w >= 280
        font_px = hm["tab_font"]
        btn_h = hm["tab_h"]
        btn_sz = hm["btn"]
        groups = self.cfg.get("groups", [])
        if not groups:
            if hasattr(self, "btn_group_more"):
                self.btn_group_more.hide()
            return

        # 精确计算左侧分组栏可用像素宽度，避免分组增多或窗口变窄时文字被压扁或变成 "..."
        tab_pad_x = hm["tab_pad_x"]
        tab_extra_w = hm["tab_extra_w"]
        # 右侧工具区按实际布局需求估算：6 个图标按钮 + 按钮间距 + 组内留白 + CommandBar 分隔线(含两侧间距)
        cluster_gap = hm["cluster_gap"] if win_w >= 240 else 0
        divider_w = (1 + hm["gap"] * 2) if win_w >= 240 else 0
        right_tools_w = 6 * btn_sz + 5 * hm["gap"] + cluster_gap + divider_w
        chrome_w = self.ROOT_PAD_X * 2 + (0 if self._uses_dwm else 4)
        avail_w = max(36, win_w - chrome_w - right_tools_w)
        spacing = hm["tab_spacing"]
        # header 内 QHBoxLayout 的 spacing 也随窄档位收紧（与预算推导保持同一数值）
        if hasattr(self, "_header_layout") and self._header_layout.spacing() != hm["gap"]:
            self._header_layout.setSpacing(hm["gap"])

        measure_font = make_ui_font(font_px, QFont.Weight.DemiBold)
        fm = QFontMetrics(measure_font)

        full_name_map: dict[str, str] = {}
        display_map: dict[str, str] = {}
        req_w_map: dict[str, int] = {}
        ordered_ids: list[str] = []
        for g in groups:
            gid = g["id"]
            if gid not in self._group_buttons:
                continue
            ordered_ids.append(gid)
            gname = str(g.get("name") or "自选")
            full_name_map[gid] = gname
            display = gname[:4]
            display_map[gid] = display
            req_w_map[gid] = max(hm["tab_min_w"], fm.horizontalAdvance(display) + tab_extra_w)

        def _fit_prefix_text(text: str, max_btn_w: int) -> tuple[str, int]:
            """极窄窗口下按字符前缀裁剪（至少保留 1 个完整字符，绝不整段变成 '...'）。"""
            inner_w = max(10, max_btn_w - tab_extra_w + 2)
            for k in range(min(4, len(text)), 0, -1):
                cand = text[:k]
                if fm.horizontalAdvance(cand) <= inner_w:
                    return cand, min(max_btn_w, max(hm["tab_min_w"], fm.horizontalAdvance(cand) + tab_extra_w))
            cand = text[:1] if text else "组"
            return cand, max(hm["tab_min_w"], max_btn_w)

        if not ordered_ids:
            if hasattr(self, "btn_group_more"):
                self.btn_group_more.hide()
            return

        if active_id not in req_w_map:
            active_id = ordered_ids[0]

        total_all = sum(req_w_map[gid] for gid in ordered_ids) + max(0, len(ordered_ids) - 1) * spacing
        more_w = hm["more_w"]
        has_overflow = total_all > avail_w and len(ordered_ids) > 1
        visible_ids: set[str] = set()
        width_override: dict[str, int] = {}

        if not has_overflow:
            visible_ids = set(ordered_ids)
            if total_all > avail_w and len(ordered_ids) == 1:
                only_id = ordered_ids[0]
                clamped = max(hm["tab_min_w"], avail_w)
                fitted_txt, fitted_w = _fit_prefix_text(full_name_map[only_id], clamped)
                display_map[only_id] = fitted_txt
                width_override[only_id] = fitted_w
        else:
            budget = max(hm["tab_min_w"], avail_w - more_w - spacing)
            active_w = req_w_map[active_id]
            if active_w > budget:
                fitted_txt, fitted_w = _fit_prefix_text(full_name_map[active_id], budget)
                display_map[active_id] = fitted_txt
                width_override[active_id] = fitted_w
                used_w = fitted_w
            else:
                used_w = active_w
            visible_ids.add(active_id)

            # 从当前激活分组向两侧扩散优先保留相邻分组，装不下的折叠进下拉按钮
            act_idx = ordered_ids.index(active_id)
            candidates: list[str] = []
            max_dist = max(act_idx, len(ordered_ids) - 1 - act_idx)
            for dist in range(1, max_dist + 1):
                if act_idx - dist >= 0:
                    candidates.append(ordered_ids[act_idx - dist])
                if act_idx + dist < len(ordered_ids):
                    candidates.append(ordered_ids[act_idx + dist])
            for cid in candidates:
                need = spacing + req_w_map[cid]
                if used_w + need <= budget:
                    visible_ids.add(cid)
                    used_w += need

        for gid, btn in self._group_buttons.items():
            is_visible = gid in visible_ids
            btn.setVisible(is_visible)
            if not is_visible:
                continue
            display = display_map.get(gid, "")
            if btn.text() != display:
                btn.setText(display)
            btn.setFixedSize(width_override.get(gid, req_w_map[gid]), btn_h)
            is_active = gid == active_id
            btn.setChecked(is_active)
            btn.set_indicator(QColor(t.accent_indicator_hex), muted=muted)
            tab_active_fam = FONT_UI_SMALL_SEMIBOLD_FAMILY if font_px <= 12 else FONT_UI_SEMIBOLD_FAMILY
            tab_idle_fam = FONT_UI_SMALL_FAMILY if font_px <= 12 else FONT_UI_FAMILY
            if is_active:
                # Windows 11 原生柔和半透明选中块 + 底部居中 12px 系统强调色微条（失焦/离鼠依然清晰可辨）
                fg = t.text_secondary if muted else t.text_primary
                bg = t.tile_muted_selected_bg if muted else t.tile_selected_bg
                bd = "transparent"
                weight = "600"
                btn.setStyleSheet(
                    f"QPushButton {{"
                    f" color: {fg};"
                    f" background: {bg};"
                    f" border: 1px solid {bd};"
                    f" border-radius: 4px;"
                    f" padding: 0px {tab_pad_x}px 2px {tab_pad_x}px;"
                    f" font-family: {tab_active_fam};"
                    f" font-size: {font_px}px;"
                    f" font-weight: {weight};"
                    f"}}"
                    f"QPushButton:hover {{"
                    f" color: {t.text_primary};"
                    f" background: {t.tile_selected_hover_bg};"
                    f" border: 1px solid {t.tile_edge};"
                    f"}}"
                    f"QPushButton:pressed {{"
                    f" background: {t.tile_pressed_bg};"
                    f"}}"
                )
            else:
                fg = t.text_muted_idle if muted else t.text_secondary
                btn.setStyleSheet(
                    f"QPushButton {{"
                    f" color: {fg};"
                    f" background: transparent;"
                    f" border: 1px solid transparent;"
                    f" border-radius: 4px;"
                    f" padding: 0px {tab_pad_x}px 2px {tab_pad_x}px;"
                    f" font-family: {tab_idle_fam};"
                    f" font-size: {font_px}px;"
                    f" font-weight: 400;"
                    f"}}"
                    f"QPushButton:hover {{"
                    f" color: {t.text_primary};"
                    f" background: {t.tile_hover_bg};"
                    f" border: 1px solid {t.tile_edge};"
                    f"}}"
                    f"QPushButton:pressed {{"
                    f" background: {t.tile_pressed_bg};"
                    f"}}"
                )

        if hasattr(self, "btn_group_more"):
            self.btn_group_more.setVisible(has_overflow)
            if has_overflow:
                hidden_cnt = len(ordered_ids) - len(visible_ids)
                self.btn_group_more.setFixedSize(more_w, btn_h)
                self.btn_group_more.setIconSize(QSize(11 if wide else 10, 11 if wide else 10))
                self.btn_group_more.setIcon(create_chevron_icon(t, muted=muted))
                self.btn_group_more.setToolTip(
                    f"全部分组（共 {len(ordered_ids)} 个，已折叠 {hidden_cnt} 个）\n点击展开切换分组 / 顶栏滚轮也可快速切组"
                )
                self.btn_group_more.setStyleSheet(
                    f"QPushButton {{"
                    f" background: transparent;"
                    f" border: 1px solid transparent;"
                    f" border-radius: 4px;"
                    f" padding: 0px;"
                    f" margin: 0px;"
                    f"}}"
                    f"QPushButton:hover {{"
                    f" background: {t.tile_hover_bg};"
                    f" border: 1px solid {t.tile_edge};"
                    f"}}"
                    f"QPushButton:pressed {{"
                    f" background: {t.tile_pressed_bg};"
                    f"}}"
                )

    def _set_toolbar_muted(self, muted: bool) -> None:
        t = self._theme
        btn_font_px = self._header_metrics(max(self.MIN_WIDTH, self.width()))["tab_font"]
        pinned = bool(self.cfg.get("always_on_top", False))
        minimal = bool(self.cfg.get("minimal_mode", True))
        active_gid = str(self.cfg.get("active_group_id") or "")
        state = (muted, btn_font_px, pinned, minimal, active_gid, t.signature)
        if state == self._last_toolbar_state:
            return
        self._last_toolbar_state = state

        self._update_group_tab_styles(muted=muted)
        # Windows 11 原生无边框半透明悬浮磁贴按钮（与开始菜单/任务栏选中悬停一致）
        btn_style = (
            f"QPushButton {{"
            f" color: {t.text_muted_idle if muted else t.text_primary};"
            f" background: transparent;"
            f" border: 1px solid transparent;"
            f" border-radius: 4px;"
            f" padding: 0px;"
            f" margin: 0px;"
            f"}}"
            f"QPushButton:hover {{"
            f" color: {t.text_primary};"
            f" background: {t.tile_hover_bg};"
            f" border: 1px solid {t.tile_edge};"
            f"}}"
            f"QPushButton:pressed {{"
            f" background: {t.tile_pressed_bg};"
            f"}}"
        )
        for btn in (self.btn_add, self.btn_refresh, self.btn_menu, self.btn_hide):
            btn.setStyleSheet(btn_style)
        self.btn_add.setIcon(create_add_icon(t, muted=muted))
        self.btn_refresh.setIcon(create_refresh_icon(t, muted=muted))
        self.btn_menu.setIcon(create_gear_icon(t, muted=muted))
        self.btn_hide.setIcon(create_hide_icon(t, muted=muted))
        self._update_mode_button_style(muted=muted)
        self._update_pin_button_style(muted=muted)

    def _update_pin_button_style(self, muted: bool = False) -> None:
        t = self._theme
        pinned = bool(self.cfg.get("always_on_top", False))
        self.btn_pin.setChecked(pinned)
        pin_hk = self._get_hotkey("toggle_pin")
        hk_txt = f"（{pin_hk}）" if pin_hk else ""
        self.btn_pin.setIcon(create_pin_icon(t, pinned=pinned, muted=muted))
        self.btn_pin.setToolTip(
            f"窗口置顶：已固定在最前，贴边不自动隐藏{hk_txt}\n点击取消置顶"
            if pinned
            else f"窗口置顶：当前未置顶{hk_txt}\n点击固定在最前（贴边时不自动隐藏）"
        )
        if pinned:
            bg = t.tile_muted_selected_bg if muted else t.tile_selected_bg
            self.btn_pin.setStyleSheet(
                f"""
                QPushButton {{
                    background: {bg};
                    border: 1px solid transparent;
                    border-radius: 4px;
                    padding: 0px;
                    margin: 0px;
                }}
                QPushButton:hover {{
                    background: {t.tile_selected_hover_bg};
                }}
                QPushButton:pressed {{
                    background: {t.tile_pressed_bg};
                }}
                """
            )
        else:
            self.btn_pin.setStyleSheet(
                f"""
                QPushButton {{
                    background: transparent;
                    border: 1px solid transparent;
                    border-radius: 4px;
                    padding: 0px;
                    margin: 0px;
                }}
                QPushButton:hover {{
                    background: {t.tile_hover_bg};
                }}
                QPushButton:pressed {{
                    background: {t.tile_pressed_bg};
                }}
                """
            )

    def _update_mode_button_style(self, muted: bool = False) -> None:
        t = self._theme
        minimal = bool(self.cfg.get("minimal_mode", True))
        self.btn_mode.setChecked(minimal)
        self.btn_mode.setIcon(create_mode_icon(t, minimal=minimal, muted=muted))
        if minimal:
            bg = t.tile_muted_selected_bg if muted else t.tile_selected_bg
            self.btn_mode.setStyleSheet(
                f"""
                QPushButton {{
                    background: {bg};
                    border: 1px solid transparent;
                    border-radius: 4px;
                    padding: 0px;
                    margin: 0px;
                }}
                QPushButton:hover {{
                    background: {t.tile_selected_hover_bg};
                }}
                QPushButton:pressed {{
                    background: {t.tile_pressed_bg};
                }}
                """
            )
        else:
            self.btn_mode.setStyleSheet(
                f"""
                QPushButton {{
                    background: transparent;
                    border: 1px solid transparent;
                    border-radius: 4px;
                    padding: 0px;
                    margin: 0px;
                }}
                QPushButton:hover {{
                    background: {t.tile_hover_bg};
                }}
                QPushButton:pressed {{
                    background: {t.tile_pressed_bg};
                }}
                """
            )

    def _is_stealth_dimmed(self) -> bool:
        return bool(self.cfg.get("stealth_color", False)) and not self._hovered

    def _rebuild_rows(self, preserve_height: bool = False) -> None:
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._rows.clear()

        stocks = self.cfg.get("stocks", [])
        minimal = bool(self.cfg.get("minimal_mode", True))
        red_up = bool(self.cfg.get("red_up", True))
        full_day = bool(self.cfg.get("stock_full_day_scale", False))
        show_vwap = bool(self.cfg.get("show_vwap", True))
        soft_amp = bool(self.cfg.get("fixed_amplitude_scale", False))
        stealth_dimmed = self._is_stealth_dimmed()

        if not stocks:
            self.scroll_area.hide()
            cur_g = get_active_group(self.cfg)
            self.empty_label.setText(f"「{cur_g.get('name', '自选')}」暂无标的，点 + 添加")
            self.empty_label.show()
        else:
            self.empty_label.hide()
            self.scroll_area.show()
            for item in stocks:
                secid = item["secid"]
                row = StockRowWidget(
                    secid=secid,
                    name=item.get("name", secid),
                    code=item.get("code", ""),
                    market=item.get("market", "A"),
                    minimal_mode=minimal,
                    red_up=red_up,
                    full_day_scale=full_day,
                    stealth_dimmed=stealth_dimmed,
                    show_vwap=show_vwap,
                    soft_amplitude_scale=soft_amp,
                    groups_provider=self._other_groups_for_menu,
                    theme=self._theme,
                    parent=self.list_container,
                )
                row.move_up_requested.connect(self._move_stock_up)
                row.move_down_requested.connect(self._move_stock_down)
                row.pin_top_requested.connect(self._pin_stock_top)
                row.remove_requested.connect(self._remove_stock)
                row.move_to_group_requested.connect(self._move_stock_to_group)
                row.drag_moved.connect(self._on_row_drag_moved)
                row.drag_finished.connect(self._on_row_drag_finished)
                if secid in self._quote_cache:
                    row.update_quote(self._quote_cache[secid])
                self.rows_layout.addWidget(row)
                self._rows[secid] = row
            # 底部弹性占位，确保拉高窗口时所有行永远紧凑顶对齐、行间距保持恒定均匀
            self.rows_layout.addStretch(1)

        if not preserve_height:
            self._auto_fit_height()
        if not self._initializing:
            self._apply_responsive_layout()

    _BASE_WIDTH_MINIMAL = 205.0
    _BASE_WIDTH_FULL = 252.0

    def _row_scale(self, win_w: int) -> float:
        is_minimal = bool(self.cfg.get("minimal_mode", True))
        base = self._BASE_WIDTH_MINIMAL if is_minimal else self._BASE_WIDTH_FULL
        return max(0.88, min(1.45, win_w / base))

    def _row_height_for(self, win_w: int) -> int:
        """行高随宽度按 4px 栅格增长：极简 28→44，完整 32→48。"""
        is_minimal = bool(self.cfg.get("minimal_mode", True))
        w_scale = self._row_scale(win_w)
        if is_minimal:
            return max(28, min(44, int(round(28 * w_scale))))
        return max(32, min(48, int(round(32 * w_scale))))

    @staticmethod
    def _sse_height_for(win_w: int) -> int:
        """两市额栏高度：随窗口宽度按 4px 栅格增长（40 → 52）。"""
        w_scale = max(0.88, min(1.45, win_w / 205.0))
        return max(40, min(52, int(round(40 * w_scale))))

    def _auto_fit_height(self) -> None:
        count = len(self.cfg.get("stocks", []))
        w = int(self.cfg.get("window_width", 200))
        w = max(self.MIN_WIDTH, min(self.MAX_WIDTH, w))
        row_h = self._row_height_for(w)
        spacing = 2
        header_h = self._header_metrics(w)["bar_h"]
        show_sse = bool(self.cfg.get("show_sse_volume", True))
        sse_h = (self._sse_height_for(w) + self.ROOT_SPACING) if show_sse else 0
        outer_v = 0 if self._uses_dwm else 4
        # 顶栏与列表之间 1 个 ROOT_SPACING；若显示两市额栏，sse_h 已包含列表与两市额之间的第 2 个 ROOT_SPACING
        chrome_v = outer_v + self.ROOT_PAD_TOP + self.ROOT_PAD_BOTTOM + self.ROOT_SPACING
        if count == 0:
            target_h = chrome_v + header_h + sse_h + 44
        else:
            visible_rows = min(count, 10)
            # 2px QScrollArea 边框 + 6px rows_layout 上下内边距，保证首行与末行上下留白完全对称
            list_chrome = 2 + 6
            target_h = chrome_v + header_h + sse_h + list_chrome + visible_rows * row_h + max(0, visible_rows - 1) * spacing
        target_h = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, target_h))
        if self._edge_collapsed or self._edge_animating:
            if self._expanded_geom.isValid():
                self._expanded_geom.setHeight(target_h)
            return
        self.resize(w, target_h)

    def _apply_responsive_layout(self) -> None:
        """窗口缩放时，实时自适应顶栏、每只股票行高/字号/走势图与底部上证成交额走势栏"""
        if self._edge_collapsed or self._edge_animating:
            return
        win_w = max(self.MIN_WIDTH, self.width())
        win_h = max(self.MIN_HEIGHT, self.height())

        # 顶栏：按窗口宽度切换 WinUI 3 紧凑/标准密度档位
        hm = self._header_metrics(win_w)
        header_h = hm["bar_h"]
        btn_sz = hm["btn"]
        self.header_bar.setFixedHeight(header_h)
        for btn in (self.btn_pin, self.btn_add, self.btn_mode, self.btn_refresh, self.btn_menu, self.btn_hide):
            btn.setFixedSize(btn_sz, btn_sz)
        icon_sz = QSize(hm["icon"], hm["icon"])
        for btn in (self.btn_pin, self.btn_add, self.btn_mode, self.btn_refresh, self.btn_menu, self.btn_hide):
            btn.setIconSize(icon_sz)
        self._toolbar_cluster_gap.setFixedWidth(hm["cluster_gap"])
        self._toolbar_cluster_gap.setVisible(win_w >= 240)
        self._toolbar_divider.setVisible(win_w >= 240)
        self._toolbar_divider.setFixedHeight(max(12, header_h - 14))
        t = self._theme
        div_col = "rgba(255, 255, 255, 0.10)" if t.is_dark else "rgba(0, 0, 0, 0.09)"
        self._toolbar_divider.setStyleSheet(f"QFrame#ToolbarDivider {{ background: {div_col}; border: none; border-radius: 0px; }}")
        self._update_group_tab_styles(muted=not self._hovered)

        # 按窗口宽度柔和自适应行高与底部栏高度（拉高窗口只增加可容纳条数，不会拉散行间距！）
        w_scale = max(0.88, min(1.45, self._row_scale(win_w)))

        show_sse = bool(self.cfg.get("show_sse_volume", True))
        stocks_count = len(self._rows)
        outer_v = 0 if self._uses_dwm else 4
        fixed_chrome = (
            outer_v
            + self.ROOT_PAD_TOP
            + self.ROOT_PAD_BOTTOM
            + self.ROOT_SPACING * (2 if show_sse else 1)
            + header_h
            + 2
        )

        if show_sse:
            sse_h = self._sse_height_for(win_w)
            self.sse_bar.setFixedHeight(sse_h)
        else:
            sse_h = 0

        avail_list_h = max(24, win_h - fixed_chrome - sse_h)
        if stocks_count > 0:
            spacing = 2
            self.rows_layout.setSpacing(spacing)
            row_h = self._row_height_for(win_w)
            total_needed = stocks_count * row_h + max(0, stocks_count - 1) * spacing + 6
            self.scroll_area.setVerticalScrollBarPolicy(
                Qt.ScrollBarAsNeeded if total_needed > avail_list_h else Qt.ScrollBarAlwaysOff
            )
            # 按当前分组内真实名称与数字宽度统一列宽，既保持多行垂直对齐，又消除分时图前后多余空隙
            measured = [row.measure_preferred_widths(row_h, win_w) for row in self._rows.values()]
            shared_left_w = max((m[0] for m in measured), default=0)
            shared_quote_w = max((m[1] for m in measured), default=0)
            for row in self._rows.values():
                row.apply_scale(
                    row_height=row_h,
                    window_width=win_w,
                    shared_left_w=shared_left_w,
                    shared_quote_w=shared_quote_w,
                )
        else:
            self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        # 底部两市成交额栏内部字号/宽度自适应（Windows 11 Segoe UI Variable + tnum 等宽数字）
        if show_sse:
            s_factor = max(0.92, min(1.38, min(sse_h / 41.0, win_w / 205.0)))
            pad_x = 4 if win_w < 195 else 6
            pad_y = 2 if sse_h <= 42 else 3
            sse_spacing = 3 if win_w < 195 else 4
            self._sse_layout.setContentsMargins(pad_x, pad_y, pad_x, pad_y)
            self._sse_layout.setSpacing(sse_spacing)

            title_px = max(11, min(14, int(round(11.6 * s_factor))))
            self.sse_title_label.setFont(make_ui_font(title_px, QFont.Normal))

            if win_w >= 285:
                self.sse_title_label.setText("两市成交额")
            else:
                self.sse_title_label.setText("两市额")

            amt_px = max(11, min(15, int(round(12.2 * s_factor))))
            self.sse_amt_label.setFont(make_metric_font(amt_px, QFont.DemiBold))

            sub_px = max(10, min(13, int(round(10.8 * s_factor))))
            sub_font = make_metric_font(sub_px, QFont.Normal)
            self.sse_diff_label.setFont(sub_font)
            self.sse_pred_label.setFont(sub_font)
            self.sse_diff_label.setVisible(sse_h >= 34)
            self.sse_pred_label.setVisible(sse_h >= 34)

            self._fit_sse_box_widths(win_w, pad_x, sse_spacing)

        self._set_toolbar_muted(not self._hovered)

    def _fit_sse_box_widths(self, win_w: int | None = None, pad_x: int | None = None, spacing: int | None = None) -> None:
        """按当前字体和文案真实宽度精确分配底部两市额栏左右宽度，保证极窄尺寸也不裁切文字"""
        w = max(self.MIN_WIDTH, self.width()) if win_w is None else win_w
        if pad_x is None:
            pad_x = self._sse_layout.contentsMargins().left()
        if spacing is None:
            spacing = self._sse_layout.spacing()

        fm_title = QFontMetrics(self.sse_title_label.font())
        fm_diff = QFontMetrics(self.sse_diff_label.font())
        fm_amt = QFontMetrics(self.sse_amt_label.font())
        fm_pred = QFontMetrics(self.sse_pred_label.font())

        left_text_w = max(
            fm_title.horizontalAdvance(self.sse_title_label.text() or "两市额"),
            fm_diff.horizontalAdvance(self.sse_diff_label.text() or "-999亿"),
        )
        right_text_w = max(
            fm_amt.horizontalAdvance(self.sse_amt_label.text() or "1.00万亿"),
            fm_pred.horizontalAdvance(self.sse_pred_label.text() or "预1.00万亿"),
        )

        # 预留 3px 抗锯齿余量，确保最右侧字符（如“亿”）完整显示
        left_w = left_text_w + 3
        right_w = right_text_w + 4

        # sse_bar 可用内部宽度 = 窗口宽 - 卡片外边距 - sse边框(2) - sse左右内边距
        inner_w = max(80, w - self.ROOT_PAD_X * 2 - (0 if self._uses_dwm else 4) - 2 - pad_x * 2)
        avail_spark = inner_w - left_w - right_w - spacing * 2
        if avail_spark < 20:
            # 极窄或超大数值时隐藏曲线，并确保左右文字总宽不溢出 sse_bar
            max_sum = max(60, inner_w - spacing)
            if left_w + right_w > max_sum:
                right_w = min(right_w, max(44, max_sum - min(left_w, 46)))
                left_w = max(34, max_sum - right_w)

        self.sse_left_box.setFixedWidth(left_w)
        self.sse_right_box.setFixedWidth(right_w)
        self.sse_sparkline.setMinimumWidth(0)
        self.sse_sparkline.setVisible(avail_spark >= 20)

    def _apply_window_geometry(self) -> None:
        saved_w = self.cfg.get("window_width")
        saved_h = self.cfg.get("window_height")
        if isinstance(saved_w, int) and isinstance(saved_h, int):
            w = max(self.MIN_WIDTH, min(self.MAX_WIDTH, saved_w))
            h = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, saved_h))
            self.resize(w, h)
        else:
            self._auto_fit_height()

        x = self.cfg.get("window_x")
        y = self.cfg.get("window_y")
        screens = QApplication.screens()
        primary = QApplication.primaryScreen()
        if primary is None:
            return
        if isinstance(x, int) and isinstance(y, int):
            in_any_screen = any(
                s.availableGeometry().contains(x + self.width() // 2, y + 20)
                for s in screens
            )
            if in_any_screen:
                self.move(x, y)
                return
        avail = primary.availableGeometry()
        self._docked_edge = None
        self.move(avail.right() - self.width() - 16, avail.bottom() - self.height() - 16)

    def _apply_opacity(self) -> None:
        op = float(self.cfg.get("opacity", 1.0))
        op = max(0.30, min(1.0, op))
        self.cfg["opacity"] = round(op, 2)
        self.setWindowOpacity(self.cfg["opacity"])

    def _apply_click_through(self, enabled: bool, notify: bool = True) -> None:
        if enabled:
            self._cancel_anomaly_auto_expand()
        if enabled and (self._edge_collapsed or self._edge_animating):
            self._expand_from_edge(animate=False)
        self.cfg["click_through"] = enabled
        save_config(self.cfg)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, enabled)
        if sys.platform == "win32":
            from ctypes import wintypes

            hwnd = wintypes.HWND(int(self.winId()))
            GWL_EXSTYLE = -20
            WS_EX_TRANSPARENT = 0x00000020
            WS_EX_LAYERED = 0x00080000
            user32 = _get_user32()
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if enabled:
                style |= WS_EX_TRANSPARENT | WS_EX_LAYERED
            else:
                style &= ~WS_EX_TRANSPARENT
                # 仅在整窗透明度为 100% 且使用非逐像素 DWM 材质时移除残留 WS_EX_LAYERED
                if self._uses_dwm and float(self.cfg.get("opacity", 1.0)) >= 0.999:
                    style &= ~WS_EX_LAYERED
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            if not enabled and self._uses_dwm:
                self._apply_backdrop()
        if enabled and notify and hasattr(self, "tray_icon"):
            pt_hk = self._get_hotkey("toggle_click_through")
            hk_hint = f"按 {pt_hk} 或" if pt_hk else ""
            self.tray_icon.showMessage(
                "看盘小助手",
                f"已开启鼠标穿透模式，{hk_hint}右键系统托盘图标可随时解除。",
                QSystemTrayIcon.Information,
                2500,
            )
        self._sync_tray_menu()

    def toggle_click_through(self) -> None:
        self._apply_click_through(not bool(self.cfg.get("click_through", False)))

    def _get_hotkey(self, key_id: str) -> str:
        hotkeys = self.cfg.get("hotkeys")
        if isinstance(hotkeys, dict):
            return str(hotkeys.get(key_id, "") or "").strip()
        return DEFAULT_HOTKEYS.get(key_id, "")

    def _update_hotkey_tooltips(self) -> None:
        vis_hk = self._get_hotkey("toggle_visibility")
        pt_hk = self._get_hotkey("toggle_click_through")
        min_hk = self._get_hotkey("toggle_minimal")
        is_minimal = bool(self.cfg.get("minimal_mode", True))
        self.btn_hide.setToolTip(
            f"隐藏到托盘：老板键一键显隐（{vis_hk}）" if vis_hk else "隐藏到托盘"
        )
        mode_hk_txt = f"（{min_hk}）" if min_hk else ""
        self.btn_mode.setToolTip(
            f"显示模式：当前为「极简纯图」{mode_hk_txt}\n点击切换为带价格与涨跌幅模式"
            if is_minimal
            else f"显示模式：当前为「完整行情」{mode_hk_txt}\n点击切换为极简纯图模式"
        )
        self._update_pin_button_style(muted=not self._hovered)
        if hasattr(self, "tray_icon"):
            parts = []
            if vis_hk:
                parts.append(f"{vis_hk} 显隐")
            if pt_hk:
                parts.append(f"{pt_hk} 穿透开关")
            suffix = f"（{' / '.join(parts)}）" if parts else "（单击显隐）"
            self.tray_icon.setToolTip(f"看盘小助手{suffix}")

    def _setup_tray(self) -> None:
        self.tray_icon = QSystemTrayIcon(create_tray_icon(self._theme), self)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self._sync_tray_menu()
        self._update_hotkey_tooltips()
        self.tray_icon.show()

    def _setup_hotkey(self) -> None:
        self._hotkey_filter = WindowsHotkeyFilter()
        self._hotkey_filter.register_custom_message(
            "KanpanHelper_ActivateWindow_v1",
            self._activate_from_external,
        )
        app = QApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self._hotkey_filter)
        self._register_hotkeys(self.cfg.get("hotkeys", DEFAULT_HOTKEYS))

    def _hide_to_tray(self) -> None:
        QToolTip.hideText()
        self._hovered = False
        if hasattr(self, "_edge_hide_timer"):
            self._edge_hide_timer.stop()
        if hasattr(self, "_restore_topmost_release_timer"):
            self._restore_topmost_release_timer.stop()
        self.hide()

    def _release_temp_topmost_after_restore(self) -> None:
        """托盘唤起 180ms 后释放临时置顶，使非 Pin 窗口稳停在普通窗口最前而不残留置顶状态。"""
        if not self.isVisible():
            return
        if not self._should_stay_topmost():
            set_win32_topmost(int(self.winId()), False)

    def _watch_screen(self, screen) -> None:
        screen.geometryChanged.connect(self._schedule_screen_restore)
        screen.availableGeometryChanged.connect(self._schedule_screen_restore)

    def _schedule_screen_restore(self) -> None:
        self._screen_settle_timer.start()

    def _restore_after_screen_change(self) -> None:
        if not self.isVisible() or self.isMinimized():
            return
        if self._drag_pos is not None or self._resizing_edges or self._edge_animating:
            self._schedule_screen_restore()
            return
        if self._docked_edge and self._dock_anchor:
            target = self._dock_target(self._expanded_geom)
            self._expanded_geom = target
            if self._edge_collapsed:
                target = self._collapsed_rect_for(self._docked_edge, target)
            if self.geometry() != target:
                self.setGeometry(target)
        elif not self._edge_collapsed:
            self._ensure_expanded_on_screen()

    def _ensure_expanded_on_screen(self) -> None:
        """确保展开态窗口严格落在某块当前连接的屏幕可用区域内，防止副屏断开或缩放变化后跑出屏幕打不开。"""
        fg = self.frameGeometry()
        screens = QApplication.screens()
        if any(s.availableGeometry().intersects(fg.adjusted(10, 10, -10, -10)) for s in screens):
            return
        primary = QApplication.primaryScreen()
        if primary is None:
            return
        avail = primary.availableGeometry()
        w = max(self.MIN_WIDTH, min(self.MAX_WIDTH, self.width()))
        h = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, self.height()))
        self.resize(w, h)
        self.move(avail.right() - w - 16, avail.bottom() - h - 16)
        self._expanded_geom = QRect(self.geometry())

    def _activate_from_external(self, animate: bool = False) -> None:
        self._cancel_anomaly_auto_expand(clear_pending=True)
        if hasattr(self, "_edge_hide_timer"):
            self._edge_hide_timer.stop()
        if hasattr(self, "_restore_topmost_release_timer"):
            self._restore_topmost_release_timer.stop()
        hwnd = int(self.winId())
        was_qt_visible = self.isVisible()
        was_hidden = not was_qt_visible or not is_win32_window_actually_visible(hwnd)
        if self._edge_animating:
            self._edge_anim.stop()
        # 在 show 前还原贴边坐标，避免先显示 Windows 临时分配的位置再跳回去。
        if was_hidden and not self._edge_collapsed and not self._edge_animating and self._dock_anchor:
            self.setGeometry(self._dock_target(self._expanded_geom))
        if self.isMinimized() or (self.windowState() & Qt.WindowMinimized):
            self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
            self.showNormal()
        elif was_hidden:
            self.show()

        if sys.platform == "win32" and hwnd:
            try:
                from ctypes import wintypes

                SW_RESTORE = 9
                SW_SHOW = 5
                user32 = _get_user32()
                if user32.IsIconic(wintypes.HWND(hwnd)):
                    user32.ShowWindow(wintypes.HWND(hwnd), SW_RESTORE)
                elif not user32.IsWindowVisible(wintypes.HWND(hwnd)):
                    user32.ShowWindow(wintypes.HWND(hwnd), SW_SHOW)
            except Exception:
                pass

        # 从隐藏状态恢复、处于折叠态或几何异常缩小时，同步原子还原主卡片几何与可见性，杜绝卡在 5px 暗条或空白态
        needs_card_restore = (
            self._edge_collapsed
            or self._edge_animating
            or not self.card.isVisible()
            or self.width() < self.MIN_WIDTH
            or self.height() < self.MIN_HEIGHT
        )
        if needs_card_restore:
            self._expand_from_edge(animate=(animate and not was_hidden))
            if (
                not self.card.isVisible()
                or self.width() < self.MIN_WIDTH
                or self.height() < self.MIN_HEIGHT
            ) and not self._edge_animating:
                target = QRect(self._expanded_geom)
                if target.width() < self.MIN_WIDTH or target.height() < self.MIN_HEIGHT:
                    target = QRect(
                        self.x(),
                        self.y(),
                        max(self.MIN_WIDTH, int(self.cfg.get("window_width", 200))),
                        max(self.MIN_HEIGHT, int(self.cfg.get("window_height") or 220)),
                    )
                self._finish_expand_show_card(target)

        if not self._edge_animating:
            self._ensure_expanded_on_screen()
            # 也要清掉已失效的贴边标记，否则一秒后会从屏幕中间跳到旧边缘。
            if bool(self.cfg.get("edge_auto_hide", True)):
                detected = self._detect_dockable_edge(self.frameGeometry())
                if detected != self._docked_edge:
                    self._docked_edge = detected
                    self._remember_dock_position()

        if self._uses_dwm:
            prepare_backdrop_widget(self)
            self._apply_backdrop()

        self._expand_grace_until = time.monotonic() + 0.45
        self.raise_()
        self.activateWindow()

        # 托盘点击/老板键唤起时先短暂保顶 180ms，彻底跨越 Win11 托盘折叠弹窗关闭后焦点回弹把窗口盖住的问题
        hwnd = int(self.winId())
        set_win32_topmost(hwnd, True)
        if sys.platform == "win32" and hwnd:
            try:
                from ctypes import wintypes

                _get_user32().SetForegroundWindow(wintypes.HWND(hwnd))
            except Exception:
                pass
        if not self._should_stay_topmost() and hasattr(self, "_restore_topmost_release_timer"):
            self._restore_topmost_release_timer.start(180)
        self.repaint()

        # 若窗口贴靠在屏幕边缘且未置顶，弹出展示 1 秒后自动检测并收起至侧边栏（鼠标移入窗口则立即暂停收起）
        if (
            self._docked_edge
            and bool(self.cfg.get("edge_auto_hide", True))
            and not bool(self.cfg.get("always_on_top", False))
            and not self._edge_collapsed
            and not self._edge_animating
            and not self.frameGeometry().adjusted(-4, -4, 4, 4).contains(QCursor.pos())
        ):
            self._edge_hide_timer.start(1000)

        # Qt 仍标为可见时，贴边展开或 Windows 恢复隐藏窗口不一定触发 showEvent。
        if was_qt_visible:
            self._resume_market_refresh()

    def _register_hotkeys(self, hotkey_map: dict[str, str]) -> list[str]:
        """重新注册所有全局快捷键，返回注册失败（被系统占用）的 key_id 列表"""
        if not hasattr(self, "_hotkey_filter"):
            return []
        self._hotkey_filter.unregister_all()
        action_specs = [
            (1001, "toggle_visibility", self.toggle_visibility),
            (1002, "toggle_click_through", self.toggle_click_through),
            (1003, "toggle_minimal", self.toggle_minimal_mode),
            (1004, "toggle_pin", self.toggle_always_on_top),
        ]
        failed: list[str] = []
        for hid, key_id, cb in action_specs:
            sc = str(hotkey_map.get(key_id, "") or "").strip()
            if not sc:
                continue
            if not self._hotkey_filter.register_shortcut(hid, sc, cb):
                failed.append(key_id)
        return failed

    def open_hotkey_dialog(self) -> None:
        from widgets.hotkey_dialog import HotkeySettingsDialog

        self._cancel_anomaly_auto_expand()
        if self._edge_collapsed or self._edge_animating:
            self._expand_from_edge(animate=False)
        self._modal_open = True
        dlg = None
        try:
            # 打开录制窗口前先暂停全局热键，避免录制已绑定按键时误触老板键/穿透
            if hasattr(self, "_hotkey_filter"):
                self._hotkey_filter.unregister_all()

            saved_before = dict(self.cfg.get("hotkeys", DEFAULT_HOTKEYS))

            def _try_apply(new_map: dict[str, str]) -> list[str]:
                failed = self._register_hotkeys(new_map)
                if failed:
                    self._hotkey_filter.unregister_all()
                    return failed
                self.cfg["hotkeys"] = dict(new_map)
                save_config(self.cfg)
                self._update_hotkey_tooltips()
                self._sync_tray_menu()
                return []

            dlg = HotkeySettingsDialog(
                current_hotkeys=saved_before,
                apply_callback=_try_apply,
                theme=self._theme,
                parent=self,
            )
            self._active_dialog = dlg
            screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
            if screen:
                avail = screen.availableGeometry()
                if self.x() - dlg.width() - 10 >= avail.left():
                    dlg.move(self.x() - dlg.width() - 10, max(avail.top(), min(self.y(), avail.bottom() - dlg.height())))
                else:
                    dlg.move(
                        min(self.x() + self.width() + 10, avail.right() - dlg.width()),
                        max(avail.top(), min(self.y(), avail.bottom() - dlg.height())),
                    )

            if dlg.exec() != HotkeySettingsDialog.Accepted:
                # 用户取消，恢复原先的热键绑定
                self._register_hotkeys(saved_before)
        finally:
            self._active_dialog = None
            if dlg is not None:
                dlg.deleteLater()
            self._modal_open = False
            self._sync_hover_and_edge_after_popup()

    def _on_tray_activated(self, reason) -> None:
        now = time.monotonic()
        if reason == QSystemTrayIcon.DoubleClick:
            # 双击托盘图标始终确保展开并提到最前，绝不因 Trigger+DoubleClick 连发而误隐藏
            self._last_tray_action_ts = now
            self._activate_from_external(animate=False)
            return
        if reason == QSystemTrayIcon.Trigger:
            hwnd = int(self.winId())
            hidden_or_collapsed = (
                not self.isVisible()
                or not is_win32_window_actually_visible(hwnd)
                or self._edge_collapsed
                or self._edge_animating
                or not self.card.isVisible()
            )
            # 窗口处于隐藏/折叠态时绝不防抖拦截，保证点一下托盘 100% 立即弹出
            if not hidden_or_collapsed and now - self._last_tray_action_ts < 0.25:
                return
            self._last_tray_action_ts = now
            self._toggle_from_tray()

    def _toggle_from_tray(self) -> None:
        """托盘图标/菜单点击显隐：隐藏、最小化、贴边折叠或被其他窗口遮挡时一律提到最前显示，仅在完全可见且未被遮挡时隐藏。"""
        hwnd = int(self.winId())
        if (
            not self.isVisible()
            or not is_win32_window_actually_visible(hwnd)
            or self._edge_collapsed
            or self._edge_animating
            or not self.card.isVisible()
            or self.width() < self.MIN_WIDTH
            or is_win32_window_obscured(hwnd)
        ):
            self._activate_from_external(animate=False)
        else:
            self._hide_to_tray()

    def toggle_visibility(self) -> None:
        hwnd = int(self.winId())
        if (
            self.isVisible()
            and is_win32_window_actually_visible(hwnd)
            and not is_win32_window_obscured(hwnd)
        ):
            if self._edge_collapsed or self._edge_animating:
                self._expand_from_edge(animate=False)
            self._hide_to_tray()
        else:
            self._activate_from_external(animate=False)

    def _should_stay_topmost(self) -> bool:
        if bool(self.cfg.get("always_on_top", False)):
            return True
        # Pin 关闭但启用了贴边隐藏且当前已吸附边缘时，保持 5px 暗条与临时弹开卡片在最前，
        # 避免被最大化/置顶窗口盖住导致鼠标移到边缘也看不见、弹不出来
        return bool(self.cfg.get("edge_auto_hide", True)) and bool(self._docked_edge)

    def _sync_window_topmost(self) -> None:
        if not self.isVisible():
            return
        set_win32_topmost(int(self.winId()), self._should_stay_topmost())

    def _enforce_topmost(self) -> None:
        if not self.isVisible():
            return
        if self._should_stay_topmost():
            set_win32_topmost(int(self.winId()), True)

    def _build_context_menu(self, for_tray: bool = False) -> QMenu:
        menu = QMenu(self)
        style_win11_menu(menu, self._theme)

        vis_hk = self._get_hotkey("toggle_visibility")
        if for_tray:
            label = f"显示 / 隐藏 ({vis_hk})" if vis_hk else "显示 / 隐藏"
            act_toggle = QAction(label, menu)
            act_toggle.triggered.connect(self._toggle_from_tray)
            menu.addAction(act_toggle)

        act_add = QAction("添加 / 管理自选股…", menu)
        act_add.triggered.connect(self.open_search_dialog)
        menu.addAction(act_add)

        # 极简分组管理子菜单
        grp_menu = QMenu("分组管理", menu)
        style_win11_menu(grp_menu, self._theme)
        grp_action_group = QActionGroup(grp_menu)
        active_gid = str(self.cfg.get("active_group_id") or "")
        sched_tag = {"cn": "白天", "us": "夜间", "none": ""}
        for g in self.cfg.get("groups", []):
            gid = g["id"]
            gname = str(g.get("name") or "自选")
            st = sched_tag.get(g.get("schedule", "none"), "")
            suffix = f" ({len(g.get('stocks', []))} · {st})" if st else f" ({len(g.get('stocks', []))})"
            act_g = QAction(f"{gname}{suffix}", grp_menu)
            act_g.setCheckable(True)
            act_g.setChecked(gid == active_gid)
            act_g.triggered.connect(lambda checked=False, target_id=gid: self._switch_group(target_id, manual=True))
            grp_action_group.addAction(act_g)
            grp_menu.addAction(act_g)

        grp_menu.addSeparator()
        act_auto_grp = QAction("按交易时段自动切换分组（日A夜美）", grp_menu)
        act_auto_grp.setCheckable(True)
        act_auto_grp.setChecked(bool(self.cfg.get("auto_switch_group", True)))
        act_auto_grp.triggered.connect(self.toggle_auto_switch_group)
        grp_menu.addAction(act_auto_grp)

        act_new_grp = QAction("新建分组…", grp_menu)
        act_new_grp.triggered.connect(self._create_new_group)
        grp_menu.addAction(act_new_grp)

        cur_g = get_active_group(self.cfg)
        act_ren_grp = QAction(f"重命名当前分组「{cur_g.get('name', '')}」…", grp_menu)
        act_ren_grp.triggered.connect(lambda: self._rename_group(cur_g["id"]))
        grp_menu.addAction(act_ren_grp)

        sched_menu = QMenu("当前分组时段绑定", grp_menu)
        style_win11_menu(sched_menu, self._theme)
        sched_group = QActionGroup(sched_menu)
        cur_sched = cur_g.get("schedule", "none")
        for s_key, s_label in (
            ("cn", "白天 A/港股（08:45–16:30）"),
            ("us", "夜间 美股（20:00–06:00）"),
            ("none", "手动（不参与自动切换）"),
        ):
            act_s = QAction(s_label, sched_menu)
            act_s.setCheckable(True)
            act_s.setChecked(cur_sched == s_key)
            act_s.triggered.connect(
                lambda checked=False, gid=cur_g["id"], sk=s_key: self._set_group_schedule(gid, sk)
            )
            sched_group.addAction(act_s)
            sched_menu.addAction(act_s)
        grp_menu.addMenu(sched_menu)

        if len(self.cfg.get("groups", [])) > 1:
            act_del_grp = QAction(f"删除当前分组「{cur_g.get('name', '')}」", grp_menu)
            act_del_grp.triggered.connect(lambda: self._delete_group(cur_g["id"]))
            grp_menu.addAction(act_del_grp)

        menu.addMenu(grp_menu)

        act_refresh = QAction("立即刷新行情", menu)
        act_refresh.triggered.connect(lambda: self.refresh_quotes(force_full=True, manual=True))
        menu.addAction(act_refresh)

        menu.addSeparator()

        act_minimal = QAction("纯图极简模式（仅名称 + 走势图）", menu)
        act_minimal.setCheckable(True)
        act_minimal.setChecked(bool(self.cfg.get("minimal_mode", True)))
        act_minimal.triggered.connect(self.toggle_minimal_mode)
        menu.addAction(act_minimal)

        act_vwap = QAction("显示分时均价线 (VWAP)", menu)
        act_vwap.setCheckable(True)
        act_vwap.setChecked(bool(self.cfg.get("show_vwap", True)))
        act_vwap.triggered.connect(self.toggle_show_vwap)
        menu.addAction(act_vwap)

        anomaly_enabled = bool(self.cfg.get("anomaly_sweep", True))
        cur_sens = (
            "off"
            if not anomaly_enabled
            else str(self.cfg.get("anomaly_sensitivity", "medium") or "medium")
        )
        if cur_sens != "off" and cur_sens not in self.ANOMALY_SENSITIVITY_SPECS:
            cur_sens = "medium"
        sens_short = "无" if cur_sens == "off" else self.ANOMALY_SENSITIVITY_SPECS[cur_sens]["short"]
        anomaly_menu = QMenu(f"异动扫光提醒（{sens_short}）", menu)
        style_win11_menu(anomaly_menu, self._theme)

        sens_group = QActionGroup(anomaly_menu)
        act_off = QAction("无 · 关闭异动提醒", anomaly_menu)
        act_off.setCheckable(True)
        act_off.setChecked(cur_sens == "off")
        act_off.triggered.connect(lambda checked=False: self.set_anomaly_sensitivity("off"))
        sens_group.addAction(act_off)
        anomaly_menu.addAction(act_off)

        anomaly_menu.addSeparator()
        for level_key in ("ultra", "high", "medium", "low"):
            spec = self.ANOMALY_SENSITIVITY_SPECS[level_key]
            act_lv = QAction(spec["label"], anomaly_menu)
            act_lv.setCheckable(True)
            act_lv.setChecked(cur_sens == level_key)
            act_lv.triggered.connect(
                lambda checked=False, lv=level_key: self.set_anomaly_sensitivity(lv)
            )
            sens_group.addAction(act_lv)
            anomaly_menu.addAction(act_lv)
        menu.addMenu(anomaly_menu)

        act_soft_amp = QAction("固定振幅软刻度（按比例压平小波动）", menu)
        act_soft_amp.setCheckable(True)
        act_soft_amp.setChecked(bool(self.cfg.get("fixed_amplitude_scale", False)))
        act_soft_amp.triggered.connect(self.toggle_soft_amplitude_scale)
        menu.addAction(act_soft_amp)

        act_stealth = QAction("摸鱼伪装灰调（鼠标移入显色）", menu)
        act_stealth.setCheckable(True)
        act_stealth.setChecked(bool(self.cfg.get("stealth_color", False)))
        act_stealth.triggered.connect(self.toggle_stealth_color)
        menu.addAction(act_stealth)

        act_full_day = QAction("个股走势按全天进度留白绘制", menu)
        act_full_day.setCheckable(True)
        act_full_day.setChecked(bool(self.cfg.get("stock_full_day_scale", False)))
        act_full_day.triggered.connect(self.toggle_full_day_scale)
        menu.addAction(act_full_day)

        act_red_up = QAction("红涨绿跌（取消则为绿涨红跌）", menu)
        act_red_up.setCheckable(True)
        act_red_up.setChecked(bool(self.cfg.get("red_up", True)))
        act_red_up.triggered.connect(self.toggle_red_up)
        menu.addAction(act_red_up)

        act_sse_vol = QAction("显示底部两市成交额对比走势", menu)
        act_sse_vol.setCheckable(True)
        act_sse_vol.setChecked(bool(self.cfg.get("show_sse_volume", True)))
        act_sse_vol.triggered.connect(self.toggle_sse_volume)
        menu.addAction(act_sse_vol)

        act_edge_hide = QAction("靠边自动隐藏（贴边缩成极细暗条）", menu)
        act_edge_hide.setCheckable(True)
        act_edge_hide.setChecked(bool(self.cfg.get("edge_auto_hide", True)))
        act_edge_hide.triggered.connect(self.toggle_edge_auto_hide)
        menu.addAction(act_edge_hide)

        act_reset_size = QAction("恢复迷你默认尺寸", menu)
        act_reset_size.triggered.connect(self.reset_compact_size)
        menu.addAction(act_reset_size)

        menu.addSeparator()

        op_menu = QMenu("整窗不透明度（前景同步淡化）", menu)
        style_win11_menu(op_menu, self._theme)
        op_group = QActionGroup(op_menu)
        current_op = round(float(self.cfg.get("opacity", 1.0)), 2)
        for pct in (100, 92, 84, 72, 58, 44):
            val = pct / 100.0
            label_txt = "100%（原生清晰推荐）" if pct == 100 else f"{pct}%"
            act = QAction(label_txt, op_menu)
            act.setCheckable(True)
            act.setChecked(abs(current_op - val) < 0.04)
            act.triggered.connect(lambda checked=False, v=val: self.set_opacity(v))
            op_group.addAction(act)
            op_menu.addAction(act)
        menu.addMenu(op_menu)

        cur_theme_mode = str(self.cfg.get("theme_mode", "system"))
        theme_tag = {"system": "跟随系统", "light": "浅色", "dark": "深色"}.get(cur_theme_mode, "跟随系统")
        theme_menu = QMenu(f"外观主题（{theme_tag}）", menu)
        style_win11_menu(theme_menu, self._theme)
        theme_group = QActionGroup(theme_menu)
        for tm_key, tm_label in (
            ("system", "跟随 Windows 11 系统深浅色"),
            ("light", "浅色 (Windows 11 Light)"),
            ("dark", "深色 (Windows 11 Dark)"),
        ):
            act_tm = QAction(tm_label, theme_menu)
            act_tm.setCheckable(True)
            act_tm.setChecked(cur_theme_mode == tm_key)
            act_tm.triggered.connect(lambda checked=False, m=tm_key: self.set_theme_mode(m))
            theme_group.addAction(act_tm)
            theme_menu.addAction(act_tm)
        menu.addMenu(theme_menu)

        cur_mat = str(self.cfg.get("backdrop_material", "acrylic"))
        mat_tags = {
            "acrylic_clear": "亚克力·清透",
            "acrylic": "亚克力·标准",
            "acrylic_deep": "亚克力·浓郁",
            "mica": "云母 Mica",
            "mica_alt": "深层云母",
            "solid": "纯色",
        }
        mat_menu = QMenu(f"WinUI 3 材质（{mat_tags.get(cur_mat, '亚克力·标准')}）", menu)
        style_win11_menu(mat_menu, self._theme)
        mat_group = QActionGroup(mat_menu)
        for mk, ml in (
            ("acrylic_clear", "亚克力毛玻璃 · 清透 (Acrylic Clear)"),
            ("acrylic", "亚克力毛玻璃 · 标准 (Win11 Acrylic)"),
            ("acrylic_deep", "亚克力毛玻璃 · 浓郁 (Acrylic Deep)"),
        ):
            act_m = QAction(ml, mat_menu)
            act_m.setCheckable(True)
            act_m.setChecked(cur_mat == mk)
            act_m.triggered.connect(lambda checked=False, m=mk: self.set_backdrop_material(m))
            mat_group.addAction(act_m)
            mat_menu.addAction(act_m)
        mat_menu.addSeparator()
        for mk, ml in (
            ("mica", "云母材质 (Win11 Mica)"),
            ("mica_alt", "深层云母 (Win11 Mica Alt)"),
            ("solid", "纯色极简 (WinUI 3 Solid)"),
        ):
            act_m = QAction(ml, mat_menu)
            act_m.setCheckable(True)
            act_m.setChecked(cur_mat == mk)
            act_m.triggered.connect(lambda checked=False, m=mk: self.set_backdrop_material(m))
            mat_group.addAction(act_m)
            mat_menu.addAction(act_m)
        mat_menu.addSeparator()
        act_sys_trans = QAction("跟随系统透明效果开关（关闭透明时自动降级纯色）", mat_menu)
        act_sys_trans.setCheckable(True)
        act_sys_trans.setChecked(bool(self.cfg.get("follow_system_transparency", True)))
        act_sys_trans.triggered.connect(self.toggle_follow_system_transparency)
        mat_menu.addAction(act_sys_trans)
        menu.addMenu(mat_menu)

        rf_menu = QMenu("刷新频率", menu)
        style_win11_menu(rf_menu, self._theme)
        rf_group = QActionGroup(rf_menu)
        current_rf = int(self.cfg.get("refresh_seconds", 5))
        for sec in (3, 5, 10, 30):
            act = QAction(f"每 {sec} 秒", rf_menu)
            act.setCheckable(True)
            act.setChecked(current_rf == sec)
            act.triggered.connect(lambda checked=False, s=sec: self.set_refresh_seconds(s))
            rf_group.addAction(act)
            rf_menu.addAction(act)
        menu.addMenu(rf_menu)

        menu.addSeparator()

        pin_hk = self._get_hotkey("toggle_pin")
        pin_label = f"强制置顶 Pin ({pin_hk})" if pin_hk else "强制置顶 (Pin)"
        act_top = QAction(pin_label, menu)
        act_top.setCheckable(True)
        act_top.setChecked(bool(self.cfg.get("always_on_top", False)))
        act_top.triggered.connect(self.toggle_always_on_top)
        menu.addAction(act_top)

        pt_hk = self._get_hotkey("toggle_click_through")
        pt_label = f"鼠标穿透 ({pt_hk} 一键开关/解除)" if pt_hk else "鼠标穿透（右键托盘解除）"
        act_pass = QAction(pt_label, menu)
        act_pass.setCheckable(True)
        act_pass.setChecked(bool(self.cfg.get("click_through", False)))
        act_pass.triggered.connect(lambda checked: self._apply_click_through(checked))
        menu.addAction(act_pass)

        act_hotkeys = QAction("快捷键设置…", menu)
        act_hotkeys.triggered.connect(self.open_hotkey_dialog)
        menu.addAction(act_hotkeys)

        if sys.platform == "win32":
            act_autostart = QAction("开机自动启动", menu)
            act_autostart.setCheckable(True)
            act_autostart.setChecked(is_autostart_enabled())
            act_autostart.triggered.connect(self.toggle_autostart)
            menu.addAction(act_autostart)

        menu.addSeparator()

        act_quit = QAction("退出看盘小助手", menu)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)

        return menu

    def _show_main_menu_from_button(self) -> None:
        menu = self._build_context_menu(for_tray=False)
        pos = self.btn_menu.mapToGlobal(QPoint(0, self.btn_menu.height() + 4))
        menu.exec(pos)
        menu.deleteLater()
        self._sync_tray_menu()
        self._sync_hover_and_edge_after_popup()

    def toggle_autostart(self) -> None:
        target = not is_autostart_enabled()
        ok = set_autostart_enabled(target)
        if not ok and hasattr(self, "tray_icon"):
            self.tray_icon.showMessage(
                "看盘小助手",
                "修改开机自启动失败，请检查系统权限或安全软件拦截。",
                QSystemTrayIcon.Warning,
                2500,
            )
        self._sync_tray_menu()

    def _sync_tray_menu(self) -> None:
        if hasattr(self, "tray_icon"):
            old_menu = self._tray_menu
            new_menu = self._build_context_menu(for_tray=True)
            self._tray_menu = new_menu
            self.tray_icon.setContextMenu(new_menu)
            if old_menu is not None:
                old_menu.deleteLater()

    def reset_compact_size(self) -> None:
        if self._edge_collapsed or self._edge_animating:
            self._expand_from_edge(animate=False)
        self._manual_height = False
        self.cfg["window_width"] = 200 if bool(self.cfg.get("minimal_mode", True)) else 252
        self.cfg["window_height"] = None
        self._auto_fit_height()
        if self._docked_edge:
            self._snap_to_edge(self._docked_edge)
        self._expanded_geom = QRect(self.geometry())
        self._save_window_geom_to_cfg()
        save_config(self.cfg)
        self._apply_responsive_layout()

    def toggle_minimal_mode(self) -> None:
        if self._edge_collapsed or self._edge_animating:
            self._expand_from_edge(animate=False)
        new_val = not bool(self.cfg.get("minimal_mode", True))
        self.cfg["minimal_mode"] = new_val
        cur_w = self.width()
        if new_val and cur_w > 220:
            new_w = max(self.MIN_WIDTH, cur_w - 52)
        elif not new_val and cur_w < 235:
            new_w = min(self.MAX_WIDTH, cur_w + 52)
        else:
            new_w = cur_w
        self.resize(new_w, self.height())
        if self._docked_edge:
            self._snap_to_edge(self._docked_edge)
        self._expanded_geom = QRect(self.geometry())
        self._save_window_geom_to_cfg()
        save_config(self.cfg)
        self._apply_row_styles()
        self._apply_responsive_layout()
        self._update_hotkey_tooltips()
        self._sync_tray_menu()

    def toggle_stealth_color(self) -> None:
        self.cfg["stealth_color"] = not bool(self.cfg.get("stealth_color", False))
        save_config(self.cfg)
        self._apply_row_styles()
        if self._turnover_cache is not None:
            self._update_sse_bar(self._turnover_cache)
        self._sync_tray_menu()

    def toggle_full_day_scale(self) -> None:
        self.cfg["stock_full_day_scale"] = not bool(self.cfg.get("stock_full_day_scale", False))
        save_config(self.cfg)
        self._apply_row_styles()
        self._sync_tray_menu()

    def toggle_red_up(self) -> None:
        self.cfg["red_up"] = not bool(self.cfg.get("red_up", True))
        save_config(self.cfg)
        self._apply_row_styles()
        if self._turnover_cache is not None:
            self._update_sse_bar(self._turnover_cache)
        self._sync_tray_menu()

    def toggle_show_vwap(self) -> None:
        self.cfg["show_vwap"] = not bool(self.cfg.get("show_vwap", True))
        save_config(self.cfg)
        self._apply_row_styles()
        self._sync_tray_menu()

    def toggle_anomaly_sweep(self) -> None:
        new_val = not bool(self.cfg.get("anomaly_sweep", True))
        self.cfg["anomaly_sweep"] = new_val
        save_config(self.cfg)
        if not new_val:
            self._pending_anomaly_sweeps.clear()
            for row in self._rows.values():
                row.stop_anomaly_sweep()
            if self._anomaly_auto_expand_active:
                self._try_retract_after_anomaly()
        self._sync_tray_menu()

    def set_anomaly_sensitivity(self, level: str) -> None:
        if level == "off":
            self.cfg["anomaly_sensitivity"] = "off"
            self.cfg["anomaly_sweep"] = False
            save_config(self.cfg)
            self._pending_anomaly_sweeps.clear()
            for row in self._rows.values():
                row.stop_anomaly_sweep()
            if self._anomaly_auto_expand_active:
                self._try_retract_after_anomaly()
            self._sync_tray_menu()
            return
        if level not in self.ANOMALY_SENSITIVITY_SPECS:
            return
        self.cfg["anomaly_sensitivity"] = level
        self.cfg["anomaly_sweep"] = True
        save_config(self.cfg)
        self._sync_tray_menu()

    def toggle_soft_amplitude_scale(self) -> None:
        self.cfg["fixed_amplitude_scale"] = not bool(self.cfg.get("fixed_amplitude_scale", False))
        save_config(self.cfg)
        self._apply_row_styles()
        self._sync_tray_menu()

    def toggle_edge_auto_hide(self) -> None:
        new_val = not bool(self.cfg.get("edge_auto_hide", True))
        self.cfg["edge_auto_hide"] = new_val
        if not new_val:
            self._cancel_anomaly_auto_expand()
            self._edge_hide_timer.stop()
            if self._edge_collapsed or self._edge_animating:
                self._expand_from_edge(animate=False)
            self._docked_edge = None
            self.cfg["docked_edge"] = None
        else:
            edge = self._detect_dockable_edge(self.frameGeometry())
            self._docked_edge = edge
            self.cfg["docked_edge"] = edge
            if edge:
                self._snap_to_edge(edge)
        self._remember_dock_position()
        self._sync_window_topmost()
        save_config(self.cfg)
        self._sync_tray_menu()

    def toggle_auto_switch_group(self) -> None:
        new_val = not bool(self.cfg.get("auto_switch_group", True))
        self.cfg["auto_switch_group"] = new_val
        self._manual_group_override_key = None
        save_config(self.cfg)
        if new_val:
            if self._check_auto_group_switch(is_startup=False):
                self._rebuild_group_tabs()
                self._rebuild_rows(preserve_height=self._manual_height)
                self._restart_timer()
                self.refresh_quotes(force_full=False)
        self._sync_tray_menu()

    # ---- 极简分组管理 & 按交易时段自动切换 ----

    def _other_groups_for_menu(self) -> list[tuple[str, str]]:
        active_gid = str(self.cfg.get("active_group_id") or "")
        return [
            (g["id"], str(g.get("name") or "自选"))
            for g in self.cfg.get("groups", [])
            if g["id"] != active_gid
        ]

    @staticmethod
    def _current_schedule_slot() -> str | None:
        now = datetime.now()
        wd = now.weekday()  # 0=Mon .. 5=Sat, 6=Sun
        hm = now.hour * 60 + now.minute
        # 白天 A/港股时段：周一至周五 08:45 - 16:30
        if wd <= 4 and 525 <= hm <= 990:
            return "cn"
        # 夜间美股时段：周一至周五 20:00 后，或周二至周六 06:00 前
        if (wd <= 4 and hm >= 1200) or (1 <= wd <= 5 and hm <= 360):
            return "us"
        return None

    def _check_auto_group_switch(self, is_startup: bool = False) -> bool:
        """若开启时段自动切换且目标分组非空，则在白天自动切 A股组、夜间自动切美股组（尊重手动临时覆盖）。"""
        if self._modal_open or not bool(self.cfg.get("auto_switch_group", True)):
            return False
        slot = self._current_schedule_slot()
        if slot is None:
            return False
        today_key = (datetime.now().strftime("%Y%m%d"), slot)
        if not is_startup and self._manual_group_override_key == today_key:
            return False

        cur_g = get_active_group(self.cfg)
        if cur_g.get("schedule") == slot:
            return False

        for g in self.cfg.get("groups", []):
            if g.get("schedule") == slot and len(g.get("stocks", [])) > 0:
                self.cfg["active_group_id"] = g["id"]
                sync_active_stocks(self.cfg)
                if not is_startup:
                    save_config(self.cfg)
                return True
        return False

    def _switch_group(self, group_id: str, manual: bool = False) -> None:
        if group_id == self.cfg.get("active_group_id"):
            return
        if not any(g["id"] == group_id for g in self.cfg.get("groups", [])):
            return
        if manual:
            slot = self._current_schedule_slot()
            if slot is not None:
                self._manual_group_override_key = (datetime.now().strftime("%Y%m%d"), slot)
        self.cfg["active_group_id"] = group_id
        sync_active_stocks(self.cfg)
        save_config(self.cfg)
        self._rebuild_group_tabs()
        self._rebuild_rows(preserve_height=self._manual_height)
        self._restart_timer()
        self._sync_tray_menu()
        missing = any(s["secid"] not in self._quote_cache for s in self.cfg.get("stocks", []))
        self.refresh_quotes(force_full=missing)

    def _cycle_group(self, step: int) -> None:
        groups = self.cfg.get("groups", [])
        if len(groups) < 2:
            return
        active_id = self.cfg.get("active_group_id")
        idx = next((i for i, g in enumerate(groups) if g["id"] == active_id), 0)
        next_id = groups[(idx + step) % len(groups)]["id"]
        self._switch_group(next_id, manual=True)

    def _show_group_overflow_menu(self) -> None:
        """窄窗多分组时，点击下拉按钮展开全部分组快速切换与管理菜单"""
        groups = self.cfg.get("groups", [])
        if not groups:
            return
        active_id = str(self.cfg.get("active_group_id") or "")
        sched_tags = {"cn": "白天", "us": "夜间"}

        menu = QMenu(self)
        style_win11_menu(menu, self._theme)
        for g in groups:
            gid = g["id"]
            gname = str(g.get("name") or "自选")
            cnt = len(g.get("stocks", []))
            tag = sched_tags.get(str(g.get("schedule", "none")), "")
            suffix = f"（{cnt}只 · {tag}）" if tag else f"（{cnt}只）"
            act = QAction(f"{gname}{suffix}", menu)
            act.setCheckable(True)
            act.setChecked(gid == active_id)
            act.triggered.connect(lambda checked=False, target_id=gid: self._switch_group(target_id, manual=True))
            menu.addAction(act)

        menu.addSeparator()
        act_new = QAction("＋ 新建分组…", menu)
        act_new.triggered.connect(self._create_new_group)
        menu.addAction(act_new)

        pos = self.btn_group_more.mapToGlobal(QPoint(0, self.btn_group_more.height() + 3))
        menu.exec(pos)
        menu.deleteLater()
        QTimer.singleShot(0, self._sync_hover_and_edge_after_popup)

    def _show_group_context_menu(self, group_id: str, global_pos: QPoint) -> None:
        target = next((g for g in self.cfg.get("groups", []) if g["id"] == group_id), None)
        if target is None:
            return
        menu = QMenu(self)
        style_win11_menu(menu, self._theme)
        act_ren = QAction(f"重命名「{target.get('name', '')}」…", menu)
        act_ren.triggered.connect(lambda: self._rename_group(group_id))
        menu.addAction(act_ren)

        sched_menu = QMenu("定时段自动切换", menu)
        style_win11_menu(sched_menu, self._theme)
        sched_group = QActionGroup(sched_menu)
        cur_sched = target.get("schedule", "none")
        for s_key, s_label in (
            ("cn", "白天 A/港股（08:45–16:30）"),
            ("us", "夜间 美股（20:00–06:00）"),
            ("none", "不参与自动切换"),
        ):
            act_s = QAction(s_label, sched_menu)
            act_s.setCheckable(True)
            act_s.setChecked(cur_sched == s_key)
            act_s.triggered.connect(lambda checked=False, sk=s_key: self._set_group_schedule(group_id, sk))
            sched_group.addAction(act_s)
            sched_menu.addAction(act_s)
        menu.addMenu(sched_menu)

        menu.addSeparator()
        act_new = QAction("新建分组…", menu)
        act_new.triggered.connect(self._create_new_group)
        menu.addAction(act_new)

        if len(self.cfg.get("groups", [])) > 1:
            act_del = QAction(f"删除分组「{target.get('name', '')}」", menu)
            act_del.triggered.connect(lambda: self._delete_group(group_id))
            menu.addAction(act_del)

        menu.exec(global_pos)
        menu.deleteLater()
        self._sync_hover_and_edge_after_popup()

    def _place_centered_dialog(self, dlg: QDialog) -> None:
        """将紧凑弹窗居中于主窗并约束在当前屏幕可用区内，防止贴边状态下弹窗跑出屏幕外。"""
        dlg.adjustSize()
        center = self.frameGeometry().center()
        x = center.x() - dlg.width() // 2
        y = center.y() - dlg.height() // 2
        screen = QApplication.screenAt(center) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 8, min(x, avail.right() - dlg.width() - 8))
            y = max(avail.top() + 8, min(y, avail.bottom() - dlg.height() - 8))
        dlg.move(x, y)

    def _create_new_group(self) -> None:
        self._modal_open = True
        dlg = None
        try:
            dlg = GroupNameDialog("新建分组", "", theme=self._theme, parent=self)
            self._active_dialog = dlg
            self._place_centered_dialog(dlg)
            if dlg.exec() == QDialog.Accepted:
                name = dlg.group_name()
                if not name:
                    return
                gid = new_group_id()
                self.cfg["groups"].append({"id": gid, "name": name, "schedule": "none", "stocks": []})
                self._switch_group(gid, manual=True)
        finally:
            self._active_dialog = None
            if dlg is not None:
                dlg.deleteLater()
            self._modal_open = False
            self._sync_hover_and_edge_after_popup()

    def _rename_group(self, group_id: str) -> None:
        target = next((g for g in self.cfg.get("groups", []) if g["id"] == group_id), None)
        if target is None:
            return
        self._modal_open = True
        dlg = None
        try:
            dlg = GroupNameDialog("重命名分组", str(target.get("name") or ""), theme=self._theme, parent=self)
            self._active_dialog = dlg
            self._place_centered_dialog(dlg)
            if dlg.exec() == QDialog.Accepted:
                name = dlg.group_name()
                if not name:
                    return
                target["name"] = name
                save_config(self.cfg)
                self._rebuild_group_tabs()
                self._sync_tray_menu()
        finally:
            self._active_dialog = None
            if dlg is not None:
                dlg.deleteLater()
            self._modal_open = False
            self._sync_hover_and_edge_after_popup()

    def _set_group_schedule(self, group_id: str, schedule: str) -> None:
        for g in self.cfg.get("groups", []):
            if g["id"] == group_id:
                g["schedule"] = schedule
        save_config(self.cfg)
        self._rebuild_group_tabs()
        self._sync_tray_menu()

    def _delete_group(self, group_id: str) -> None:
        groups = self.cfg.get("groups", [])
        if len(groups) <= 1:
            return
        groups = [g for g in groups if g["id"] != group_id]
        self.cfg["groups"] = groups
        if self.cfg.get("active_group_id") == group_id:
            self.cfg["active_group_id"] = groups[0]["id"]
        sync_active_stocks(self.cfg)
        save_config(self.cfg)
        self._rebuild_group_tabs()
        self._rebuild_rows(preserve_height=self._manual_height)
        self._restart_timer()
        self._sync_tray_menu()
        self.refresh_quotes(force_full=False)

    def _move_stock_to_group(self, secid: str, target_gid: str) -> None:
        cur_stocks = self.cfg.get("stocks", [])
        target_g = next((g for g in self.cfg.get("groups", []) if g["id"] == target_gid), None)
        if target_g is None:
            return
        moving = next((s for s in cur_stocks if s["secid"] == secid), None)
        if moving is None:
            return
        if not any(s["secid"] == secid for s in target_g["stocks"]):
            target_g["stocks"].append(moving)
        self._remove_stock(secid, purge_cache=False)
        self._rebuild_group_tabs()
        self._sync_tray_menu()

    # ---- 靠边自动隐藏（类似 QQ 贴边缩成 4px 极细暗条） ----

    def _detect_dockable_edge(self, rect: QRect) -> str | None:
        """检测窗口是否贴近当前屏幕的外侧左/右/上边缘（多屏共享内边不强行吸附，兼容 125%/150% DPI 物理坐标）。"""
        screen = QApplication.screenAt(rect.center()) or QApplication.primaryScreen()
        if screen is None:
            return None
        geo = screen.geometry()
        other_screens = [s for s in QApplication.screens() if s is not screen]
        cy = rect.center().y()
        cx = rect.center().x()
        hwnd = int(self.winId()) if self.isVisible() else 0

        def _has_neighbor(edge: str, qt_px: int, qt_py: int) -> bool:
            win32_res = _win32_has_adjacent_monitor(hwnd, edge)
            if win32_res is not None:
                return win32_res
            return any(s.geometry().contains(qt_px, qt_py) for s in other_screens)

        if rect.left() - geo.left() <= self.EDGE_SNAP_MARGIN:
            if not _has_neighbor("left", geo.left() - 10, cy):
                return "left"
        if geo.right() - rect.right() <= self.EDGE_SNAP_MARGIN:
            if not _has_neighbor("right", geo.right() + 10, cy):
                return "right"
        if rect.top() - geo.top() <= self.EDGE_SNAP_MARGIN:
            if not _has_neighbor("top", cx, geo.top() - 10):
                return "top"
        return None

    def _remember_dock_position(self) -> None:
        self._dock_anchor = None
        if self._docked_edge:
            screen = QApplication.screenAt(self.frameGeometry().center())
            if screen is not None:
                self._dock_anchor = (screen.name(), self.pos() - screen.geometry().topLeft())

    def _dock_target(self, expanded: QRect) -> QRect:
        if not self._docked_edge or not self._dock_anchor:
            return QRect(expanded)
        name, offset = self._dock_anchor
        screen = next((s for s in QApplication.screens() if s.name() == name), None)
        screen = screen or QApplication.primaryScreen()
        if screen is None:
            return QRect(expanded)
        target = QRect(screen.geometry().topLeft() + offset, expanded.size())
        return self._aligned_to_edge(self._docked_edge, target, screen)

    @staticmethod
    def _aligned_to_edge(edge: str, rect: QRect, screen) -> QRect:
        geo = screen.geometry()
        avail = screen.availableGeometry()
        x, y, w, h = rect.getRect()
        if edge == "top":
            y = geo.top()
            x = max(avail.left(), min(x, avail.right() - w))
        else:
            x = geo.left() if edge == "left" else geo.right() - w + 1
            y = max(avail.top(), min(y, avail.bottom() - h))
        return QRect(x, y, w, h)

    def _snap_to_edge(self, edge: str) -> None:
        screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
        if screen is None:
            return
        self._expanded_geom = self._aligned_to_edge(edge, self.geometry(), screen)
        self.move(self._expanded_geom.topLeft())

    def _collapsed_rect_for(self, edge: str, expanded: QRect) -> QRect:
        t = self.EDGE_STRIP_THICKNESS
        screen = QApplication.screenAt(expanded.center()) or QApplication.primaryScreen()
        geo = screen.geometry() if screen is not None else expanded
        if edge == "left":
            return QRect(geo.left(), expanded.y(), t, expanded.height())
        if edge == "right":
            return QRect(geo.right() - t + 1, expanded.y(), t, expanded.height())
        return QRect(expanded.x(), geo.top(), expanded.width(), t)

    def _can_edge_collapse(self) -> bool:
        if self._initializing or self._edge_collapsed or self._edge_animating:
            return False
        if time.monotonic() < self._expand_grace_until:
            return False
        if not self.isVisible() or not bool(self.cfg.get("edge_auto_hide", True)):
            return False
        if not self._docked_edge:
            return False
        if bool(self.cfg.get("click_through", False)):
            return False
        if bool(self.cfg.get("always_on_top", False)):
            return False
        if self._drag_pos is not None or self._resizing_edges or self._modal_open:
            return False
        if QApplication.activePopupWidget() is not None:
            return False
        if self.frameGeometry().adjusted(-4, -4, 4, 4).contains(QCursor.pos()):
            return False
        return True

    def _try_collapse_to_edge(self) -> None:
        if bool(self.cfg.get("always_on_top", False)):
            return
        now = time.monotonic()
        if now < self._expand_grace_until and not self._edge_collapsed and self._docked_edge:
            remain_ms = int((self._expand_grace_until - now) * 1000) + 30
            self._edge_hide_timer.start(max(50, remain_ms))
            return
        if not self._can_edge_collapse():
            return
        if self._docked_edge is None:
            return
        if self._screen_settle_timer.isActive():
            self._edge_hide_timer.start(self._screen_settle_timer.remainingTime() + 50)
            return
        if self._detect_dockable_edge(self.frameGeometry()) != self._docked_edge:
            self._docked_edge = None
            self._dock_anchor = None
            self._sync_window_topmost()
            return
        self._edge_anim.stop()
        self._snap_to_edge(self._docked_edge)
        start_rect = QRect(self.geometry())
        self._expanded_geom = QRect(start_rect)
        end_rect = self._collapsed_rect_for(self._docked_edge, start_rect)

        self._edge_collapsed = True
        self._edge_animating = True
        self.card.hide()
        self._outer_layout.setContentsMargins(0, 0, 0, 0)
        self.edge_strip.set_edge(self._docked_edge)
        self.edge_strip.show()
        self.setMinimumSize(self.EDGE_STRIP_THICKNESS, self.EDGE_STRIP_THICKNESS)
        # 立即开启高频边缘光标检测（不等动画结束），避免任何动画中断导致无法唤醒
        self._edge_cursor_poll.start()

        self._edge_anim.setStartValue(start_rect)
        self._edge_anim.setEndValue(end_rect)
        self._edge_anim.start()
        self._apply_backdrop()
        set_win32_topmost(int(self.winId()), True)

    def _expand_from_edge(self, animate: bool = True) -> None:
        self._edge_hide_timer.stop()
        self._edge_cursor_poll.stop()
        self._edge_anim.stop()
        if not self._edge_collapsed and not self._edge_animating:
            return
        target = self._dock_target(self._expanded_geom)
        if target.width() < self.MIN_WIDTH or target.height() < self.MIN_HEIGHT:
            target = QRect(
                self.x(),
                self.y(),
                max(self.MIN_WIDTH, int(self.cfg.get("window_width", 200))),
                max(self.MIN_HEIGHT, int(self.cfg.get("window_height") or 220)),
            )
            # 确保展开目标严格位于屏幕可见区域内
            screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                if self._docked_edge == "right":
                    target.moveLeft(screen.geometry().right() - target.width() + 1)
                elif self._docked_edge == "left":
                    target.moveLeft(screen.geometry().left())
                elif self._docked_edge == "top":
                    target.moveTop(screen.geometry().top())
                target.moveTop(max(avail.top(), min(target.top(), avail.bottom() - target.height())))

        self._expanded_geom = QRect(target)
        self._edge_collapsed = False
        self._expand_grace_until = time.monotonic() + 0.25

        # 动画期间保持 card 隐藏、edge_strip 过渡伸展，彻底避免 Qt 子布局最小宽度把窗口挤出屏幕
        # 暗条被系统挪走时直接恢复，不能从旧屏幕横跨桌面播放展开动画。
        if animate and target.adjusted(-1, -1, 1, 1).contains(self.geometry()):
            self._edge_animating = True
            self.card.hide()
            self.edge_strip.show()
            self._edge_anim.setStartValue(QRect(self.geometry()))
            self._edge_anim.setEndValue(target)
            self._edge_anim.start()
        else:
            self._finish_expand_show_card(target)

    def _cancel_anomaly_auto_expand(self, clear_pending: bool = False) -> None:
        self._anomaly_auto_expand_active = False
        if hasattr(self, "_anomaly_retract_timer"):
            self._anomaly_retract_timer.stop()
        if clear_pending:
            self._pending_anomaly_sweeps.clear()

    def _try_retract_after_anomaly(self) -> None:
        if not self._anomaly_auto_expand_active:
            return
        self._anomaly_auto_expand_active = False
        self._pending_anomaly_sweeps.clear()
        self._expand_grace_until = 0.0
        self._try_collapse_to_edge()

    def _play_anomaly_sweeps_now(self, sweeps: list[tuple[str, str]]) -> None:
        scrolled = False
        for secid, direction in sweeps:
            row = self._rows.get(secid)
            if row is None:
                continue
            if not scrolled and self.scroll_area.isVisible():
                self.scroll_area.ensureWidgetVisible(row, 0, 4)
                scrolled = True
            row.trigger_anomaly_sweep(direction)

    def _handle_anomaly_sweeps(self, sweeps: list[tuple[str, str]]) -> None:
        if not sweeps or not bool(self.cfg.get("anomaly_sweep", True)) or not self.isVisible():
            return
        if self._edge_collapsed:
            if (
                self._modal_open
                or self._drag_pos is not None
                or self._resizing_edges
                or bool(self.cfg.get("click_through", False))
            ):
                return
            existing = dict(self._pending_anomaly_sweeps)
            for secid, direction in sweeps:
                existing[secid] = direction
            self._pending_anomaly_sweeps = list(existing.items())
            self._anomaly_auto_expand_active = True
            self._expand_from_edge(animate=True)
            return

        if self._edge_animating:
            existing = dict(self._pending_anomaly_sweeps)
            for secid, direction in sweeps:
                existing[secid] = direction
            self._pending_anomaly_sweeps = list(existing.items())
            return

        self._play_anomaly_sweeps_now(sweeps)
        if self._anomaly_auto_expand_active and hasattr(self, "_anomaly_retract_timer"):
            self._anomaly_retract_timer.start(self.ANOMALY_RETRACT_DELAY_MS)

    def _finish_expand_show_card(self, target: QRect) -> None:
        self._edge_animating = False
        self._edge_collapsed = False
        self.edge_strip.hide()
        if self._uses_dwm:
            self._outer_layout.setContentsMargins(0, 0, 0, 0)
        else:
            self._outer_layout.setContentsMargins(2, 2, 2, 2)
        self.setGeometry(target)
        self.setMinimumSize(self.MIN_WIDTH, self.MIN_HEIGHT)
        self.card.show()
        self._apply_backdrop()
        self._expanded_geom = QRect(self.geometry())
        self._apply_responsive_layout()
        self.raise_()
        raise_win32_window(int(self.winId()), self._should_stay_topmost())

        pending = self._pending_anomaly_sweeps
        self._pending_anomaly_sweeps = []
        if pending and bool(self.cfg.get("anomaly_sweep", True)) and self.isVisible():
            self._play_anomaly_sweeps_now(pending)
        if self._anomaly_auto_expand_active and hasattr(self, "_anomaly_retract_timer"):
            self._anomaly_retract_timer.start(self.ANOMALY_RETRACT_DELAY_MS)

    def _on_edge_anim_value(self, value) -> None:
        # 设置起止值也会同步触发 valueChanged，此时可能仍处于上一段动画的末帧。
        if self._edge_anim.state() == QVariantAnimation.Running and isinstance(value, QRect):
            self.setGeometry(value)

    def _on_edge_anim_finished(self) -> None:
        self._edge_animating = False
        if not self.isVisible():
            return
        if self._edge_collapsed:
            if not self._edge_cursor_poll.isActive():
                self._edge_cursor_poll.start()
            # 若收起动画期间鼠标已迅速移回边缘，立即重新展开
            if self._is_cursor_in_edge_hotzone():
                self._expand_from_edge(animate=True)
        else:
            target = QRect(self._expanded_geom) if self._expanded_geom.width() >= self.MIN_WIDTH else QRect(self.geometry())
            self._finish_expand_show_card(target)

    def _ensure_collapsed_on_screen(self) -> None:
        # 解锁时系统可能仅搬动了暗条，没有发出屏幕变化信号。等待布局稳定后再校正。
        if self._edge_animating or self._screen_settle_timer.isActive() or not self._docked_edge:
            return
        strip = self._collapsed_rect_for(self._docked_edge, self._expanded_geom)
        if self.geometry() != strip:
            self._schedule_screen_restore()

    def _is_cursor_in_edge_hotzone(self) -> bool:
        """判断鼠标是否触及侧边暗条热区（10px 宽容度，兼容 125%/150% HiDPI 与快速滑边）。"""
        cur = QCursor.pos()
        fg = self.frameGeometry()
        if self._docked_edge == "top":
            return fg.adjusted(-6, -10, 6, 10).contains(cur)
        return fg.adjusted(-10, -6, 10, 6).contains(cur)

    def _poll_cursor_for_edge_expand(self) -> None:
        if not self._edge_collapsed or not self.isVisible():
            self._edge_cursor_poll.stop()
            return
        if self._edge_animating and self._edge_anim.state() != QVariantAnimation.Running:
            self._edge_animating = False
        self._ensure_collapsed_on_screen()
        if self._is_cursor_in_edge_hotzone():
            self._expand_from_edge(animate=True)
            return
        # 仅在系统意外降级窗口层级时轻柔恢复 TOPMOST，避免暗条被其他窗口遮死
        if sys.platform == "win32" and not is_win32_topmost(int(self.winId())):
            set_win32_topmost(int(self.winId()), True)

    def _save_window_geom_to_cfg(self) -> None:
        g = self._expanded_geom if self._edge_collapsed or self._edge_animating else self.geometry()
        self.cfg["window_x"] = g.x()
        self.cfg["window_y"] = g.y()
        self.cfg["window_width"] = max(self.MIN_WIDTH, min(self.MAX_WIDTH, g.width()))
        if self._manual_height:
            self.cfg["window_height"] = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, g.height()))
        self.cfg["docked_edge"] = self._docked_edge

    def toggle_sse_volume(self) -> None:
        new_val = not bool(self.cfg.get("show_sse_volume", True))
        self.cfg["show_sse_volume"] = new_val
        save_config(self.cfg)
        self.sse_bar.setVisible(new_val)
        self._restart_timer()
        if not self._manual_height:
            self._auto_fit_height()
        self._apply_responsive_layout()
        if new_val:
            if self._turnover_cache is not None:
                self._update_sse_bar(self._turnover_cache)
            else:
                self.refresh_quotes(force_full=True)
        self._sync_tray_menu()

    def set_opacity(self, value: float, debounce: bool = False) -> None:
        self.cfg["opacity"] = value
        self._apply_opacity()
        if debounce:
            self._opacity_save_timer.start()
        else:
            self._opacity_save_timer.stop()
            save_config(self.cfg)
            self._sync_tray_menu()

    def _commit_opacity_change(self) -> None:
        save_config(self.cfg)
        self._sync_tray_menu()

    def set_refresh_seconds(self, sec: int) -> None:
        self.cfg["refresh_seconds"] = sec
        save_config(self.cfg)
        self._restart_timer()
        self._sync_tray_menu()

    def toggle_always_on_top(self) -> None:
        was_visible = self.isVisible()
        new_val = not bool(self.cfg.get("always_on_top", False))
        self.cfg["always_on_top"] = new_val
        save_config(self.cfg)

        if new_val:
            self._cancel_anomaly_auto_expand()
            self._edge_hide_timer.stop()
            if was_visible and (self._edge_collapsed or self._edge_animating):
                self._expand_from_edge(animate=False)

        pos = self.pos()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, new_val)
        self.move(pos)
        if was_visible:
            self.show()
            self._apply_backdrop()
            self._sync_window_topmost()
            if new_val:
                self.raise_()
                self._pin_timer.start()
            else:
                self._pin_timer.stop()
        else:
            self._pin_timer.stop()

        if self.cfg.get("click_through", False):
            self._apply_click_through(True, notify=False)
        self._last_toolbar_state = None
        self._update_pin_button_style(muted=not self._hovered)
        self._sync_tray_menu()
        if (
            was_visible
            and not new_val
            and bool(self.cfg.get("edge_auto_hide", True))
            and self._docked_edge
            and not self._edge_collapsed
            and not self.frameGeometry().adjusted(-4, -4, 4, 4).contains(QCursor.pos())
        ):
            self._edge_hide_timer.start(self.EDGE_HIDE_DELAY_MS)

    def _apply_sse_label_colors(self, amt_color: str, pred_color: str, diff_color: str | None = None) -> None:
        prev_amt, prev_pred, prev_diff = self._last_sse_colors
        if amt_color != prev_amt:
            self.sse_amt_label.setStyleSheet(f"QLabel#SseAmt {{ color: {amt_color}; background: transparent; }}")
        if pred_color != prev_pred:
            self.sse_pred_label.setStyleSheet(f"QLabel#SsePred {{ color: {pred_color}; background: transparent; }}")
        next_diff = prev_diff
        if diff_color is not None and diff_color != prev_diff:
            self.sse_diff_label.setStyleSheet(f"QLabel#SseDiff {{ color: {diff_color}; background: transparent; }}")
            next_diff = diff_color
        self._last_sse_colors = (amt_color, pred_color, next_diff)

    def _apply_row_styles(self) -> None:
        minimal = bool(self.cfg.get("minimal_mode", True))
        red_up = bool(self.cfg.get("red_up", True))
        full_day = bool(self.cfg.get("stock_full_day_scale", False))
        show_vwap = bool(self.cfg.get("show_vwap", True))
        soft_amp = bool(self.cfg.get("fixed_amplitude_scale", False))
        stealth_dimmed = self._is_stealth_dimmed()
        for row in self._rows.values():
            row.apply_mode(
                minimal_mode=minimal,
                red_up=red_up,
                full_day_scale=full_day,
                stealth_dimmed=stealth_dimmed,
                show_vwap=show_vwap,
                soft_amplitude_scale=soft_amp,
            )
        self.sse_sparkline.set_style_options(
            red_up=red_up,
            full_day_scale=True,
            stealth_dimmed=stealth_dimmed,
        )
        t = self._theme
        amt_color = t.sse_amt_stealth_hex if stealth_dimmed else t.sse_amt_hex
        pred_color = t.sse_pred_stealth_hex if stealth_dimmed else t.sse_pred_hex
        self._apply_sse_label_colors(amt_color, pred_color)

    def _refresh_targets(self, manual: bool = False) -> tuple[list[dict], bool]:
        stocks = list(self.cfg.get("stocks", []))
        turnover = bool(self.cfg.get("show_sse_volume", True))
        if manual:
            return stocks, turnover
        opened = _open_markets(QDateTime.currentDateTime())
        # 指数、ETF 和板块等沿用 A 股时段。
        active = [s for s in stocks if (s.get("market") if s.get("market") in ("港", "美") else "A") in opened]
        return active, turnover and "A" in opened

    def _effective_refresh_ms(self) -> int:
        stocks, turnover = self._refresh_targets()
        if stocks or turnover:
            return max(2, int(self.cfg.get("refresh_seconds", 5))) * 1000
        # 休市时仅在下一整分钟检查本地时间和分组，开盘时立即恢复。
        return 60_000 - QDateTime.currentMSecsSinceEpoch() % 60_000

    def _restart_timer(self) -> None:
        if not self.isVisible() and not self._initializing:
            self._timer.stop()
            return
        self._timer.start(self._effective_refresh_ms())

    def _sync_market_context(self) -> bool:
        """先对齐日期和分组，再决定刷新哪些市场。返回是否需要全量刷新。"""
        today_ymd = datetime.now().strftime("%Y%m%d")
        force_rollover = False
        if today_ymd != self._last_calendar_date:
            self._last_calendar_date = today_ymd
            self._manual_group_override_key = None
            self._last_full_refresh_ts = 0.0
            # 休市时保留最后一次成功的行情用于重建列表，开盘后由全量数据替换。
            self._anomaly_state.clear()
            force_rollover = True

        # 按交易时段自动切换分组（白天 A股 / 夜间 美股）
        if self._check_auto_group_switch(is_startup=False):
            self._rebuild_group_tabs()
            self._rebuild_rows(preserve_height=self._manual_height)
            self._sync_tray_menu()
            force_rollover = True
        return force_rollover

    def _resume_market_refresh(self) -> None:
        force_full = self._sync_market_context()
        self._restart_timer()
        stale = not self._last_refresh_ts or time.monotonic() - self._last_refresh_ts >= 3.0
        if force_full or (self._worker is None and stale):
            self.refresh_quotes(force_full=force_full)

    def _on_refresh_timer(self) -> None:
        if not self.isVisible():
            self._timer.stop()
            return

        force_rollover = self._sync_market_context()
        # 若交易状态切换（开盘/午休/休市），动态同步轮询周期
        desired_ms = self._effective_refresh_ms()
        if self._timer.interval() != desired_ms:
            self._timer.setInterval(desired_ms)
        self.refresh_quotes(force_full=force_rollover)

    def open_search_dialog(self) -> None:
        from widgets.search_dialog import SearchStockDialog

        self._cancel_anomaly_auto_expand()
        if self._edge_collapsed or self._edge_animating:
            self._expand_from_edge(animate=False)
        self._modal_open = True
        dlg = None
        try:
            cur_stocks = self.cfg.get("stocks", [])
            existing = {s["secid"] for s in cur_stocks}
            board_names = {
                s.get("name", ""): s["secid"]
                for s in cur_stocks
                if s.get("market") == "板" and s.get("name")
            }
            cur_g = get_active_group(self.cfg)
            dlg = SearchStockDialog(
                existing_secids=existing,
                existing_board_names=board_names,
                group_name=str(cur_g.get("name") or ""),
                theme=self._theme,
                parent=self,
            )
            self._active_dialog = dlg
            dlg.stock_added.connect(self._on_stock_added)
            dlg.stock_removed.connect(self._remove_stock)
            screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
            if screen:
                avail = screen.availableGeometry()
                if self.x() - dlg.width() - 10 >= avail.left():
                    dlg.move(self.x() - dlg.width() - 10, max(avail.top(), min(self.y(), avail.bottom() - dlg.height())))
                else:
                    dlg.move(
                        min(self.x() + self.width() + 10, avail.right() - dlg.width()),
                        max(avail.top(), min(self.y(), avail.bottom() - dlg.height())),
                    )
            dlg.exec()
        finally:
            self._active_dialog = None
            if dlg is not None:
                dlg.deleteLater()
            self._modal_open = False
            if self._sync_market_context():
                self._restart_timer()
                self.refresh_quotes(force_full=True)
            else:
                self._rebuild_group_tabs()
                self._sync_tray_menu()
            self._sync_hover_and_edge_after_popup()

    def _on_stock_added(self, stock_info: dict) -> None:
        stocks = get_active_group(self.cfg)["stocks"]
        if any(s["secid"] == stock_info["secid"] for s in stocks):
            return
        stocks.append(stock_info)
        sync_active_stocks(self.cfg)
        save_config(self.cfg)
        self._rebuild_rows(preserve_height=self._manual_height)
        self._rebuild_group_tabs()
        self._restart_timer()
        # 已有缓存时走增量刷新（自动并发拉取新增标的完整分时，不重刷已有标的，速度更快）
        self.refresh_quotes(force_full=(self._last_full_refresh_ts <= 0))

    def _move_row_in_layout(self, from_idx: int, to_idx: int) -> None:
        if from_idx == to_idx:
            return
        layout_item = self.rows_layout.takeAt(from_idx)
        if layout_item is not None:
            w = layout_item.widget()
            if w is not None:
                self.rows_layout.insertWidget(to_idx, w)

    def _move_stock_up(self, secid: str) -> None:
        stocks = self.cfg.get("stocks", [])
        for i, s in enumerate(stocks):
            if s["secid"] == secid and i > 0:
                stocks[i - 1], stocks[i] = stocks[i], stocks[i - 1]
                save_config(self.cfg)
                self._move_row_in_layout(i, i - 1)
                return

    def _move_stock_down(self, secid: str) -> None:
        stocks = self.cfg.get("stocks", [])
        for i, s in enumerate(stocks):
            if s["secid"] == secid and i < len(stocks) - 1:
                stocks[i + 1], stocks[i] = stocks[i], stocks[i + 1]
                save_config(self.cfg)
                self._move_row_in_layout(i, i + 1)
                return

    def _pin_stock_top(self, secid: str) -> None:
        stocks = self.cfg.get("stocks", [])
        for i, s in enumerate(stocks):
            if s["secid"] == secid and i > 0:
                item = stocks.pop(i)
                stocks.insert(0, item)
                save_config(self.cfg)
                self._move_row_in_layout(i, 0)
                return

    def _on_row_drag_moved(self, secid: str, global_y: int) -> None:
        stocks = self.cfg.get("stocks", [])
        if len(stocks) < 2:
            return
        cur_idx = next((i for i, s in enumerate(stocks) if s["secid"] == secid), -1)
        if cur_idx < 0:
            return

        # 若滚轮区可滚动且拖到上下边缘，自动温和滚动
        vp_y = self.scroll_area.viewport().mapFromGlobal(QPoint(0, global_y)).y()
        vbar = self.scroll_area.verticalScrollBar()
        if vbar.maximum() > 0:
            if vp_y < 14:
                vbar.setValue(max(0, vbar.value() - 8))
            elif vp_y > self.scroll_area.viewport().height() - 14:
                vbar.setValue(min(vbar.maximum(), vbar.value() + 8))

        local_y = self.list_container.mapFromGlobal(QPoint(0, global_y)).y()
        target_idx = cur_idx
        for i, s in enumerate(stocks):
            w = self._rows.get(s["secid"])
            if w is None:
                continue
            mid_y = w.y() + w.height() // 2
            if cur_idx < i and local_y > mid_y:
                target_idx = i
            elif cur_idx > i and local_y < mid_y:
                target_idx = i
                break

        if target_idx != cur_idx:
            # 直接在布局里原地换位，走势图零闪烁、拖拽不断手
            item_data = stocks.pop(cur_idx)
            stocks.insert(target_idx, item_data)
            layout_item = self.rows_layout.takeAt(cur_idx)
            if layout_item is not None:
                w = layout_item.widget()
                if w is not None:
                    self.rows_layout.insertWidget(target_idx, w)
                    w.raise_()

    def _on_row_drag_finished(self, secid: str) -> None:
        save_config(self.cfg)

    def _remove_stock(self, secid: str, purge_cache: bool = True) -> None:
        cur_g = get_active_group(self.cfg)
        stocks = [s for s in cur_g.get("stocks", []) if s["secid"] != secid]
        cur_g["stocks"] = stocks
        sync_active_stocks(self.cfg)
        still_used = any(
            s["secid"] == secid
            for g in self.cfg.get("groups", [])
            for s in g.get("stocks", [])
        )
        if purge_cache and secid != SSE_SECID and not still_used:
            self._quote_cache.pop(secid, None)
            self._anomaly_state.pop(secid, None)
        save_config(self.cfg)

        row = self._rows.pop(secid, None)
        if row is not None:
            self.rows_layout.removeWidget(row)
            row.hide()
            row.setParent(None)
            row.deleteLater()

        if not stocks:
            self.scroll_area.hide()
            self.empty_label.setText(f"「{cur_g.get('name', '自选')}」暂无标的，点 + 添加")
            self.empty_label.show()
        if not self._manual_height:
            self._auto_fit_height()
        self._apply_responsive_layout()
        self._rebuild_group_tabs()
        self._restart_timer()

    def _should_full_trend_refresh(self, stocks: list[dict], fetch_turnover: bool) -> bool:
        now = time.monotonic()
        if self._last_full_refresh_ts <= 0:
            return True
        if fetch_turnover and (self._turnover_cache is None or not self._turnover_cache.today_cum):
            return True
        elapsed = now - self._last_full_refresh_ts
        if elapsed >= 45.0:
            return True
        cur_min = datetime.now().strftime("%Y%m%d%H%M")
        if cur_min != self._last_full_refresh_minute and elapsed >= 15.0:
            return True
        return False

    def refresh_quotes(self, force_full: bool = False, *, manual: bool = False) -> None:
        if not manual and not self.isVisible():
            return
        stocks, fetch_turnover = self._refresh_targets(manual)
        if not stocks and not fetch_turnover:
            return
        if self._worker is not None:
            # 只要已有未完成清理的 worker（含刚结束但 finished 信号尚在队列中的过渡态），统一排队等其清理完再补刷，
            # 彻底杜绝旧 worker 的 finished 信号误删正在运行的新 worker（QThread crash）
            self._pending_refresh = True
            self._pending_manual |= manual
            self._pending_force_full = self._pending_force_full or force_full
            return
        full_trend = force_full or self._should_full_trend_refresh(stocks, fetch_turnover)
        worker = QuoteFetchWorker(
            stocks,
            fetch_turnover=fetch_turnover,
            cached_quotes=self._quote_cache,
            cached_turnover=self._turnover_cache,
            full_trend_refresh=full_trend,
            parent=self,
        )
        worker.quotes_ready.connect(self._on_quotes_ready)
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        self._worker = worker
        worker.start()

    def _update_sse_bar(self, turnover: MarketTurnover) -> None:
        if turnover.error and self.sse_amt_label.text() != "--":
            return
        full_day = bool(self.cfg.get("full_day_scale", True))
        stealth_dimmed = self._is_stealth_dimmed()
        red_up = bool(self.cfg.get("red_up", True))

        if turnover.today_total <= 0 and not turnover.today_cum:
            self.sse_amt_label.setText("--")
            self.sse_pred_label.setText("预--")
            self.sse_diff_label.setText("--")
            self.sse_sparkline.set_data(
                prices=[],
                compare_series=turnover.yest_cum,
                full_day_scale=full_day,
                stealth_dimmed=stealth_dimmed,
            )
            wait_tip = "两市市场成交额\n等待行情数据…"
            self.sse_bar.setToolTip("")
            self.sse_left_box.setToolTip(wait_tip)
            self.sse_right_box.setToolTip(wait_tip)
            return

        def _compact_amt(val: float) -> str:
            if val >= 1e12:
                return f"{val / 1e12:.2f}万亿"
            if val >= 1e11:
                return f"{val / 1e8:.0f}亿"
            return format_amount(val)

        t = self._theme
        amt_str = format_amount(turnover.today_total)
        pred_str = format_amount(turnover.pred_full)
        self.sse_amt_label.setText(_compact_amt(turnover.today_total))
        self.sse_pred_label.setText(f"预{_compact_amt(turnover.pred_full)}")
        amt_color = t.sse_amt_stealth_hex if stealth_dimmed else t.sse_amt_hex
        pred_color = t.sse_pred_stealth_hex if stealth_dimmed else t.sse_pred_hex

        # 较昨日同期增减（如 -279亿 / +310亿）
        diff = turnover.diff_same_time
        diff_yi = diff / 1e8
        sign = "+" if diff_yi > 0 else ""
        if abs(diff_yi) >= 100:
            diff_str = f"{sign}{diff_yi:.0f}亿"
        else:
            diff_str = f"{sign}{diff_yi:.1f}亿"
        self.sse_diff_label.setText(diff_str)

        if stealth_dimmed:
            diff_color = t.sse_pred_stealth_hex
        elif abs(diff) < 1e-6:
            diff_color = t.market_flat
        elif diff > 0:
            diff_color = t.market_red if red_up else t.market_green
        else:
            diff_color = t.market_green if red_up else t.market_red
        self._apply_sse_label_colors(amt_color, pred_color, diff_color)
        self._fit_sse_box_widths()

        self.sse_sparkline.set_data(
            prices=turnover.today_cum,
            compare_series=turnover.yest_cum,
            pred_value=turnover.pred_full,
            red_up=red_up,
            full_day_scale=full_day,
            stealth_dimmed=stealth_dimmed,
            times=turnover.today_times,
        )

        p_sign = "+" if turnover.pred_diff > 0 else ""
        bj_line = (
            f"（含北证约 {format_amount(turnover.today_total + turnover.bj_amount)}）"
            if turnover.bj_amount > 0
            else ""
        )
        pred_basis = "昨日同期同比" if turnover.yest_same_time > 0 else "历史分时节奏"
        sse_tip = (
            f"市场成交额（沪深两市）：{amt_str} {bj_line}\n"
            f"  上证：{format_amount(turnover.sh_amount)}   深证：{format_amount(turnover.sz_amount)}\n"
            f"较昨日同期增减：{diff_str}（昨日同期 {format_amount(turnover.yest_same_time)}）\n"
            f"预测全天成交额：{pred_str}（{p_sign}{turnover.pred_diff / 1e8:.0f}亿 / {p_sign}{turnover.pred_pct:.2f}% · {pred_basis}）\n"
            f"昨日全天成交额：{format_amount(turnover.yest_full)}\n"
            f"图例：亮白线=今日累计  灰线=昨日累计  灰白虚线=全天预计\n"
            f"更新时间：{turnover.updated_at}"
        )
        self.sse_bar.setToolTip("")
        self.sse_left_box.setToolTip(sse_tip)
        self.sse_right_box.setToolTip(sse_tip)

    ANOMALY_SENSITIVITY_SPECS: dict[str, dict] = {
        "ultra": {
            "short": "极高",
            "label": "极高 · 超敏（个股 0.12% / 指数 0.04%）",
            "index": (0.04, 0.08, 5.0),
            "etf": (0.08, 0.16, 5.0),
            "stock": (0.12, 0.25, 5.0),
        },
        "high": {
            "short": "高",
            "label": "高 · 灵敏（个股 0.20% / 指数 0.06%）",
            "index": (0.06, 0.13, 7.0),
            "etf": (0.12, 0.25, 7.0),
            "stock": (0.20, 0.40, 7.0),
        },
        "medium": {
            "short": "中",
            "label": "中 · 标准（个股 0.28% / 指数 0.10%）",
            "index": (0.10, 0.20, 9.0),
            "etf": (0.18, 0.36, 9.0),
            "stock": (0.28, 0.55, 9.0),
        },
        "low": {
            "short": "低",
            "label": "低 · 稳健（个股 0.45% / 指数 0.16%）",
            "index": (0.16, 0.32, 12.0),
            "etf": (0.30, 0.60, 12.0),
            "stock": (0.45, 0.90, 12.0),
        },
    }

    def _anomaly_thresholds(self, secid: str, market: str, code: str) -> tuple[float, float, float]:
        """按当前灵敏度档位返回 (单次刷新异动阈值%, 90秒累计异动阈值%, 同向冷却秒数)。"""
        level = str(self.cfg.get("anomaly_sensitivity", "medium") or "medium")
        spec = self.ANOMALY_SENSITIVITY_SPECS.get(level, self.ANOMALY_SENSITIVITY_SPECS["medium"])
        if is_index_secid(secid, market, code):
            return spec["index"]
        if market in ("基", "板"):
            return spec["etf"]
        return spec["stock"]

    def _detect_price_anomaly(
        self,
        secid: str,
        quote: StockQuote,
        prev_quote: StockQuote | None,
    ) -> str | None:
        """
        检测单只标的股价是否出现上涨/下跌异动，返回 'up' | 'down' | None。
        采用「单次刷新脉冲 + 90 秒滑动窗口累计急涨急跌」双判据，并带冷却与防误触保护：
        - 首次加载、跨交易日、长时间休眠/隐藏后恢复均只重置基线，不误报扫光。
        - 同向冷却 12s，但遇反向急拉/急跌可立即触发。
        """
        if quote.price <= 0:
            return None
        now_ts = time.monotonic()
        cur_pct = float(quote.change_pct)
        cur_price = float(quote.price)
        trade_date = quote.trade_date or ""

        state = self._anomaly_state.get(secid)
        refresh_sec = max(2, int(self.cfg.get("refresh_seconds", 5)))
        max_gap = 75.0 if quote.market == "板" else max(30.0, refresh_sec * 3.0)

        if (
            state is None
            or prev_quote is None
            or prev_quote.price <= 0
            or (trade_date and state.get("date") and trade_date != state["date"])
            or (now_ts - float(state.get("last_ts", 0.0))) > max_gap
        ):
            self._anomaly_state[secid] = {
                "date": trade_date,
                "last_ts": now_ts,
                "history": [(now_ts, cur_price, cur_pct)],
                "last_dir": None,
                "last_trigger_ts": 0.0,
            }
            return None

        history: list[tuple[float, float, float]] = state["history"]
        prev_price = float(prev_quote.price)
        prev_pct = float(prev_quote.change_pct)
        if quote.pre_close > 0:
            delta_pct = cur_pct - prev_pct
        else:
            delta_pct = ((cur_price - prev_price) / prev_price * 100.0) if prev_price > 0 else 0.0

        window_sec = 90.0
        cutoff = now_ts - window_sec
        history = [pt for pt in history if pt[0] >= cutoff]
        history.append((now_ts, cur_price, cur_pct))
        state["history"] = history
        state["last_ts"] = now_ts
        if trade_date:
            state["date"] = trade_date

        if abs(delta_pct) < 1e-6:
            return None

        tick_thresh, win_thresh, cooldown = self._anomaly_thresholds(secid, quote.market, quote.code)

        # 滑动窗口内相对起点或极值的急涨/急跌幅度
        min_ref_pct = min(pt[2] for pt in history[:-1]) if len(history) > 1 else prev_pct
        max_ref_pct = max(pt[2] for pt in history[:-1]) if len(history) > 1 else prev_pct
        min_ref_price = min(pt[1] for pt in history[:-1]) if len(history) > 1 else prev_price
        max_ref_price = max(pt[1] for pt in history[:-1]) if len(history) > 1 else prev_price

        if quote.pre_close > 0:
            win_up = cur_pct - min_ref_pct
            win_down = cur_pct - max_ref_pct
        else:
            win_up = ((cur_price - min_ref_price) / min_ref_price * 100.0) if min_ref_price > 0 else 0.0
            win_down = ((cur_price - max_ref_price) / max_ref_price * 100.0) if max_ref_price > 0 else 0.0

        direction: str | None = None
        if delta_pct >= tick_thresh or (delta_pct > 0 and win_up >= win_thresh):
            direction = "up"
        elif delta_pct <= -tick_thresh or (delta_pct < 0 and win_down <= -win_thresh):
            direction = "down"

        if direction is None:
            return None

        last_dir = state.get("last_dir")
        last_trigger_ts = float(state.get("last_trigger_ts", 0.0))
        if direction == last_dir and (now_ts - last_trigger_ts) < cooldown:
            return None

        # 触发后重置窗口基线为当前点，避免同一波拉升在 90s 内连续重复刷屏
        state["history"] = [(now_ts, cur_price, cur_pct)]
        state["last_dir"] = direction
        state["last_trigger_ts"] = now_ts
        return direction

    def _on_quotes_ready(
        self,
        data: dict[str, StockQuote],
        turnover: MarketTurnover | None,
        is_full: bool = True,
    ) -> None:
        self._last_refresh_ts = time.monotonic()
        if is_full:
            self._last_full_refresh_ts = self._last_refresh_ts
            self._last_full_refresh_minute = datetime.now().strftime("%Y%m%d%H%M")
        name_updated = False
        triggered_sweeps: list[tuple[str, str]] = []
        can_sweep = bool(self.cfg.get("anomaly_sweep", True)) and self.isVisible()
        for secid, quote in data.items():
            sweep_dir: str | None = None
            if not quote.error:
                prev_quote = self._quote_cache.get(secid)
                if (
                    not quote.trends
                    and prev_quote is not None
                    and prev_quote.trends
                    and (not quote.trade_date or not prev_quote.trade_date or quote.trade_date == prev_quote.trade_date)
                ):
                    quote.trends = list(prev_quote.trends)
                    quote.times = list(prev_quote.times)
                    quote.avg_prices = list(prev_quote.avg_prices)
                    quote.volumes = list(prev_quote.volumes)
                sweep_dir = self._detect_price_anomaly(secid, quote, prev_quote)
                self._quote_cache[secid] = quote
                for item in self.cfg.get("stocks", []):
                    if item["secid"] == secid and quote.name and item.get("name") != quote.name:
                        item["name"] = quote.name
                        name_updated = True
            row = self._rows.get(secid)
            if row is not None:
                row.update_quote(quote)
                if can_sweep and sweep_dir:
                    triggered_sweeps.append((secid, sweep_dir))
        if triggered_sweeps:
            self._handle_anomaly_sweeps(triggered_sweeps)
        if not self._initializing and self._rows:
            self._apply_responsive_layout()
        if turnover is not None:
            if not turnover.error:
                self._turnover_cache = turnover
            self._update_sse_bar(turnover)
        if name_updated:
            save_config(self.cfg)

    def _on_worker_finished(self, worker: QuoteFetchWorker | None = None) -> None:
        target = worker if worker is not None else self._worker
        if target is not None:
            target.deleteLater()
        if target is self._worker:
            self._worker = None
        if self._pending_refresh and self._worker is None:
            pending_full = self._pending_force_full
            manual = self._pending_manual
            self._pending_refresh = False
            self._pending_force_full = False
            self._pending_manual = False
            self.refresh_quotes(force_full=pending_full, manual=manual)

    # ---- 8 方向自由缩放边框 + 拖拽移动 + 响应式 resizeEvent ----

    def _detect_resize_edges(self, pos: QPoint) -> set[str]:
        edges: set[str] = set()
        w, h = self.width(), self.height()
        m = self.RESIZE_MARGIN
        # 右下角略微放宽判定区，拉动更轻松
        if pos.x() >= w - self.CORNER_MARGIN and pos.y() >= h - self.CORNER_MARGIN:
            return {"right", "bottom"}
        if pos.x() <= m:
            edges.add("left")
        elif pos.x() >= w - m:
            edges.add("right")
        if pos.y() <= m:
            edges.add("top")
        elif pos.y() >= h - m:
            edges.add("bottom")
        return edges

    @staticmethod
    def _cursor_for_edges(edges: set[str]):
        if not edges:
            return None
        if edges in ({"left", "top"}, {"right", "bottom"}):
            return Qt.SizeFDiagCursor
        if edges in ({"right", "top"}, {"left", "bottom"}):
            return Qt.SizeBDiagCursor
        if "left" in edges or "right" in edges:
            return Qt.SizeHorCursor
        return Qt.SizeVerCursor

    def _apply_edge_resize(self, global_pos: QPoint) -> None:
        dx = global_pos.x() - self._resize_start_global.x()
        dy = global_pos.y() - self._resize_start_global.y()
        g = QRect(self._resize_start_geom)

        if "right" in self._resizing_edges:
            new_w = max(self.MIN_WIDTH, min(self.MAX_WIDTH, g.width() + dx))
            g.setWidth(new_w)
        if "left" in self._resizing_edges:
            new_w = max(self.MIN_WIDTH, min(self.MAX_WIDTH, g.width() - dx))
            g.setLeft(g.right() - new_w + 1)
        if "bottom" in self._resizing_edges:
            new_h = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, g.height() + dy))
            g.setHeight(new_h)
        if "top" in self._resizing_edges:
            new_h = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, g.height() - dy))
            g.setTop(g.bottom() - new_h + 1)

        self.setGeometry(g)
        self._manual_height = True

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        etype = event.type()
        if etype not in (QEvent.MouseMove, QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            return super().eventFilter(watched, event)
        if not self.isVisible() or bool(self.cfg.get("click_through", False)) or self._edge_collapsed or self._edge_animating:
            return super().eventFilter(watched, event)

        # 只关注发生在主窗口及其内部子控件上的鼠标事件
        if isinstance(watched, QWidget) and (watched is self or self.isAncestorOf(watched)):
            if etype == QEvent.MouseMove:
                global_pos = event.globalPosition().toPoint()
                if self._resizing_edges and event.buttons() & Qt.LeftButton:
                    self._apply_edge_resize(global_pos)
                    return True
                if not event.buttons():
                    local_pos = self.mapFromGlobal(global_pos)
                    edges = self._detect_resize_edges(local_pos)
                    cur = self._cursor_for_edges(edges)
                    if cur is not None:
                        self.setCursor(cur)
                    elif not isinstance(watched, QPushButton):
                        self.unsetCursor()
            elif etype == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                global_pos = event.globalPosition().toPoint()
                local_pos = self.mapFromGlobal(global_pos)
                edges = self._detect_resize_edges(local_pos)
                if edges and not isinstance(watched, QPushButton):
                    self._resizing_edges = edges
                    self._resize_start_global = global_pos
                    self._resize_start_geom = self.geometry()
                    return True
            elif etype == QEvent.MouseButtonRelease and self._resizing_edges:
                self._resizing_edges.clear()
                self.unsetCursor()
                self._expanded_geom = QRect(self.geometry())
                if bool(self.cfg.get("edge_auto_hide", True)):
                    self._docked_edge = self._detect_dockable_edge(self.frameGeometry())
                self._remember_dock_position()
                self._sync_window_topmost()
                self._save_window_geom_to_cfg()
                save_config(self.cfg)
                return True

        return super().eventFilter(watched, event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._apply_backdrop()
        if not self._initializing:
            if hasattr(self, "_theme_poll_timer") and not self._theme_poll_timer.isActive():
                self._poll_system_theme()
                self._theme_poll_timer.start()
            self._resume_market_refresh()
            if bool(self.cfg.get("always_on_top", False)) and hasattr(self, "_pin_timer"):
                self._pin_timer.start()
            if self._edge_collapsed and hasattr(self, "_edge_cursor_poll"):
                self._edge_cursor_poll.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        if hasattr(self, "_timer"):
            self._timer.stop()
        if hasattr(self, "_pin_timer"):
            self._pin_timer.stop()
        if hasattr(self, "_theme_poll_timer"):
            self._theme_poll_timer.stop()
        if hasattr(self, "_edge_hide_timer"):
            self._edge_hide_timer.stop()
        if hasattr(self, "_restore_topmost_release_timer"):
            self._restore_topmost_release_timer.stop()
        if hasattr(self, "_edge_cursor_poll"):
            self._edge_cursor_poll.stop()
        if hasattr(self, "_edge_anim") and self._edge_anim.state() == QVariantAnimation.Running:
            self._edge_anim.stop()
            self._edge_animating = False
            if self._edge_collapsed and self._docked_edge and self._expanded_geom.width() >= self.MIN_WIDTH:
                self.setGeometry(self._collapsed_rect_for(self._docked_edge, self._expanded_geom))
            elif not self._edge_collapsed:
                target = QRect(self._expanded_geom) if self._expanded_geom.width() >= self.MIN_WIDTH else QRect(self.geometry())
                self.edge_strip.hide()
                if self._uses_dwm:
                    self._outer_layout.setContentsMargins(0, 0, 0, 0)
                else:
                    self._outer_layout.setContentsMargins(2, 2, 2, 2)
                self.setMinimumSize(self.MIN_WIDTH, self.MIN_HEIGHT)
                self.setGeometry(target)
                self.card.show()
        self._cancel_anomaly_auto_expand(clear_pending=True)
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if not self._initializing and not self._edge_collapsed and not self._edge_animating:
            self._expanded_geom = QRect(self.geometry())
            self._apply_responsive_layout()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self._cancel_anomaly_auto_expand()
        if hasattr(self, "_edge_hide_timer"):
            self._edge_hide_timer.stop()
        if self._edge_collapsed:
            self._expand_from_edge(animate=True)
        self._set_toolbar_muted(False)
        if bool(self.cfg.get("stealth_color", False)):
            self._apply_row_styles()
            if self._turnover_cache is not None:
                self._update_sse_bar(self._turnover_cache)
        super().enterEvent(event)

    def _sync_hover_and_edge_after_popup(self) -> None:
        """菜单或弹窗关闭后同步鼠标真实位置：若光标已离开窗口，立即恢复顶栏静默态并触发贴边收起。"""
        if not self.isVisible() or self._edge_collapsed or self._edge_animating:
            return
        if self._modal_open or QApplication.activePopupWidget() is not None:
            return
        if self.frameGeometry().adjusted(-4, -4, 4, 4).contains(QCursor.pos()):
            if not self._hovered:
                self._hovered = True
                self._set_toolbar_muted(False)
            return
        self._hovered = False
        self._set_toolbar_muted(True)
        if bool(self.cfg.get("stealth_color", False)):
            self._apply_row_styles()
            if self._turnover_cache is not None:
                self._update_sse_bar(self._turnover_cache)
        if not self._resizing_edges:
            self.unsetCursor()
        if (
            hasattr(self, "_edge_hide_timer")
            and bool(self.cfg.get("edge_auto_hide", True))
            and not bool(self.cfg.get("always_on_top", False))
            and self._docked_edge
        ):
            self._edge_hide_timer.start(self.EDGE_HIDE_DELAY_MS)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._set_toolbar_muted(True)
        if bool(self.cfg.get("stealth_color", False)):
            self._apply_row_styles()
            if self._turnover_cache is not None:
                self._update_sse_bar(self._turnover_cache)
        if not self._resizing_edges:
            self.unsetCursor()
        if (
            self.isVisible()
            and hasattr(self, "_edge_hide_timer")
            and bool(self.cfg.get("edge_auto_hide", True))
            and not bool(self.cfg.get("always_on_top", False))
            and self._docked_edge
            and not self._edge_collapsed
        ):
            self._edge_hide_timer.start(self.EDGE_HIDE_DELAY_MS)
        super().leaveEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if event.modifiers() & Qt.ControlModifier:
            delta = 0.05 if event.angleDelta().y() > 0 else -0.05
            self.set_opacity(float(self.cfg.get("opacity", 0.82)) + delta, debounce=True)
            event.accept()
            return
        # 鼠标在顶栏区域滚轮快速切换分组
        if self.header_bar.geometry().contains(self.card.mapFromParent(event.position().toPoint())):
            step = -1 if event.angleDelta().y() > 0 else 1
            self._cycle_group(step)
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._cancel_anomaly_auto_expand()
        if self._edge_collapsed or self._edge_animating:
            self._expand_from_edge(animate=False)
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            edges = self._detect_resize_edges(pos)
            if edges:
                self._resizing_edges = edges
                self._resize_start_global = event.globalPosition().toPoint()
                self._resize_start_geom = self.geometry()
            else:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
        elif event.button() == Qt.RightButton:
            menu = self._build_context_menu(for_tray=False)
            menu.exec(QCursor.pos())
            menu.deleteLater()
            self._sync_tray_menu()
            self._sync_hover_and_edge_after_popup()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._resizing_edges and event.buttons() & Qt.LeftButton:
            self._apply_edge_resize(event.globalPosition().toPoint())
            event.accept()
            return
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None or self._resizing_edges:
            was_dragging = self._drag_pos is not None
            self._drag_pos = None
            self._resizing_edges.clear()
            if was_dragging and bool(self.cfg.get("edge_auto_hide", True)):
                edge = self._detect_dockable_edge(self.frameGeometry())
                self._docked_edge = edge
                if edge:
                    self._snap_to_edge(edge)
                else:
                    self._expanded_geom = QRect(self.geometry())
            else:
                self._expanded_geom = QRect(self.geometry())
            self._remember_dock_position()
            self._sync_window_topmost()
            self._save_window_geom_to_cfg()
            save_config(self.cfg)
            self.unsetCursor()

    def quit_app(self) -> None:
        self._timer.stop()
        if hasattr(self, "_opacity_save_timer"):
            self._opacity_save_timer.stop()
        if hasattr(self, "_pin_timer"):
            self._pin_timer.stop()
        if hasattr(self, "_theme_poll_timer"):
            self._theme_poll_timer.stop()
        if hasattr(self, "_edge_hide_timer"):
            self._edge_hide_timer.stop()
        if hasattr(self, "_restore_topmost_release_timer"):
            self._restore_topmost_release_timer.stop()
        if hasattr(self, "_edge_cursor_poll"):
            self._edge_cursor_poll.stop()
        self._cancel_anomaly_auto_expand(clear_pending=True)
        if hasattr(self, "_hotkey_filter"):
            self._hotkey_filter.unregister_all()
        if self._worker is not None and self._worker.isRunning():
            if not self._worker.wait(1500):
                # 防止慢网络请求尚未结束时 Qt 随父对象析构强杀运行中的 QThread
                self._worker.setParent(None)
        self._save_window_geom_to_cfg()
        save_config(self.cfg)
        if hasattr(self, "tray_icon"):
            self.tray_icon.hide()
        QApplication.quit()
