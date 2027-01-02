from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication, QLabel, QSizePolicy, QVBoxLayout, QWidget

from win11_theme import FluentTheme, build_fluent_theme, make_metric_font


class _CrosshairHud(QWidget):
    """全局复用的极简十字查价悬浮微标（无焦点、鼠标穿透、零延迟跟随，支持 Win11 深浅双色）"""

    _instance: "_CrosshairHud | None" = None
    _active_theme: FluentTheme | None = None

    @classmethod
    def get(cls) -> "_CrosshairHud":
        if cls._instance is None:
            cls._instance = cls()
            if cls._active_theme is not None:
                cls._instance.apply_theme(cls._active_theme)
        return cls._instance

    @classmethod
    def set_global_theme(cls, theme: FluentTheme) -> None:
        cls._active_theme = theme
        if cls._instance is not None:
            cls._instance.apply_theme(theme)

    @classmethod
    def hide_global(cls) -> None:
        if cls._instance is not None and cls._instance.isVisible():
            cls._instance.hide()

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self._label = QLabel("", self)
        self._label.setTextFormat(Qt.RichText)
        hud_font = make_metric_font(12, QFont.Normal)
        hud_font.setFamilies(["Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI"])
        self._label.setFont(hud_font)
        lay.addWidget(self._label)
        self.apply_theme(self._active_theme or build_fluent_theme("system"))

    def apply_theme(self, theme: FluentTheme) -> None:
        self._label.setStyleSheet(
            f"""
            QLabel {{
                background-color: {theme.hud_bg};
                color: {theme.text_primary};
                border: 1px solid {theme.hud_border};
                border-radius: 4px;
                padding: 4px 8px;
            }}
            """
        )

    def show_at(self, html: str, anchor_global: QPoint, row_height: int) -> None:
        self._label.setText(html)
        self._label.adjustSize()
        self.adjustSize()
        w, h = self.width(), self.height()

        screen = QApplication.screenAt(anchor_global) or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 4, min(anchor_global.x() - w // 2, avail.right() - w - 4))
            y = anchor_global.y() - h - 5
            if y < avail.top() + 4:
                y = anchor_global.y() + row_height + 5
        else:
            x = anchor_global.x() - w // 2
            y = anchor_global.y() - h - 5

        self.move(x, y)
        if not self.isVisible():
            self.show()
        self.raise_()


def _snap_px(val: float, dpr: float) -> float:
    """将坐标对齐到物理像素中心，防止 1px 水平/垂直参考线发虚"""
    return (round(val * dpr - 0.5) + 0.5) / dpr


def _downsample_minmax(points: list[QPointF], max_points: int) -> list[QPointF]:
    """
    分桶极值保留降采样：
    在保持首尾点及每个像素桶内波峰/波谷的前提下，去除同像素列内反复折返的亚像素冗余点，
    避免抗锯齿重叠发糊，使微缩折线锐利分明。
    """
    n = len(points)
    if n <= max_points or max_points < 4:
        return points

    inner = points[1:-1]
    num_buckets = max(1, (max_points - 2) // 2)
    bucket_size = len(inner) / num_buckets

    result: list[QPointF] = [points[0]]
    for b in range(num_buckets):
        start = int(b * bucket_size)
        end = int((b + 1) * bucket_size) if b < num_buckets - 1 else len(inner)
        if start >= end:
            continue
        seg = inner[start:end]
        if len(seg) == 1:
            result.append(seg[0])
            continue
        min_idx = 0
        max_idx = 0
        min_y = seg[0].y()
        max_y = seg[0].y()
        for i in range(1, len(seg)):
            y = seg[i].y()
            if y < min_y:
                min_y = y
                min_idx = i
            if y > max_y:
                max_y = y
                max_idx = i
        if min_idx == max_idx:
            result.append(seg[min_idx])
        elif min_idx < max_idx:
            result.append(seg[min_idx])
            result.append(seg[max_idx])
        else:
            result.append(seg[max_idx])
            result.append(seg[min_idx])

    result.append(points[-1])
    return result


class SparklineWidget(QWidget):
    """高清锐利分时走势缩略图控件（支持股价分时 & 成交额分时两种模式，自适应尺寸）"""

    COLOR_RED = QColor("#FF5263")
    COLOR_GREEN = QColor("#00D296")
    COLOR_FLAT = QColor("#8B949E")
    COLOR_VWAP = QColor("#F5C469")
    COLOR_VWAP_STEALTH = QColor("#CBD5E1")
    COLOR_TURNOVER_TODAY = QColor("#F8FAFC")
    COLOR_TURNOVER_YEST = QColor("#9CA3AF")
    COLOR_TURNOVER_PRED = QColor("#D4D4D8")
    COLOR_STEALTH_UP = QColor("#94A3B8")
    COLOR_STEALTH_DOWN = QColor("#64748B")

    def __init__(
        self,
        parent: QWidget | None = None,
        series_mode: str = "price",
        theme: FluentTheme | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
        self._series_mode = series_mode  # "price" | "turnover"
        self._prices: list[float] = []
        self._times: list[str] = []
        self._avg_prices: list[float] = []  # 分时均价线（VWAP）
        self._compare_series: list[float] = []  # 昨日全天累计成交额曲线
        self._pred_value: float = 0.0  # 预测全天成交额水平线
        self._volumes: list[float] = []
        self._pre_close: float = 0.0
        self._decimal: int = 2
        self._trends_total: int = 241
        self._red_up: bool = True
        self._full_day_scale: bool = True
        self._stealth_dimmed: bool = False
        self._show_vwap: bool = True
        self._soft_amplitude_scale: bool = False
        self._soft_floor_pct: float = 0.015
        self._hover_idx: int = -1
        self._plot_geom: tuple[float, float, float, float, float, float, int] | None = None
        self._cache_pixmap: QPixmap | None = None
        self._cache_key: tuple[int, int, float] | None = None

        self.setMinimumHeight(16)
        self.setMinimumWidth(48)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)

    def set_data(
        self,
        prices: list[float],
        pre_close: float = 0.0,
        trends_total: int = 241,
        red_up: bool = True,
        full_day_scale: bool = True,
        volumes: list[float] | None = None,
        stealth_dimmed: bool = False,
        compare_series: list[float] | None = None,
        pred_value: float = 0.0,
        avg_prices: list[float] | None = None,
        show_vwap: bool | None = None,
        soft_amplitude_scale: bool | None = None,
        soft_floor_pct: float | None = None,
        times: list[str] | None = None,
        decimal: int | None = None,
    ) -> None:
        self._prices = prices
        self._times = times or []
        self._avg_prices = avg_prices or []
        self._compare_series = compare_series or []
        self._pred_value = pred_value
        self._volumes = volumes or []
        self._pre_close = pre_close
        if decimal is not None:
            self._decimal = decimal
        self._trends_total = max(trends_total, len(prices), len(self._compare_series), 2)
        self._red_up = red_up
        self._full_day_scale = full_day_scale
        self._stealth_dimmed = stealth_dimmed
        if show_vwap is not None:
            self._show_vwap = show_vwap
        if soft_amplitude_scale is not None:
            self._soft_amplitude_scale = soft_amplitude_scale
        if soft_floor_pct is not None:
            self._soft_floor_pct = soft_floor_pct
        if self._hover_idx >= len(prices):
            self._hover_idx = -1
        self._cache_pixmap = None
        self.update()

    def set_style_options(
        self,
        red_up: bool,
        full_day_scale: bool,
        stealth_dimmed: bool = False,
        show_vwap: bool | None = None,
        soft_amplitude_scale: bool | None = None,
    ) -> None:
        next_vwap = self._show_vwap if show_vwap is None else show_vwap
        next_soft = self._soft_amplitude_scale if soft_amplitude_scale is None else soft_amplitude_scale
        if (
            self._red_up == red_up
            and self._full_day_scale == full_day_scale
            and self._stealth_dimmed == stealth_dimmed
            and self._show_vwap == next_vwap
            and self._soft_amplitude_scale == next_soft
        ):
            return
        self._red_up = red_up
        self._full_day_scale = full_day_scale
        self._stealth_dimmed = stealth_dimmed
        self._show_vwap = next_vwap
        self._soft_amplitude_scale = next_soft
        self._cache_pixmap = None
        self.update()

    def set_theme(self, theme: FluentTheme) -> None:
        if self._theme.signature == theme.signature:
            return
        self._theme = theme
        self._cache_pixmap = None
        self.update()

    def _trend_color(self) -> QColor:
        t = self._theme
        if self._series_mode == "turnover":
            return QColor(t.stealth_up if self._stealth_dimmed else t.turnover_today_hex)
        if not self._prices or self._pre_close <= 0:
            return QColor(t.market_flat)
        diff = self._prices[-1] - self._pre_close
        if abs(diff) < 1e-9:
            return QColor(t.market_flat)
        is_up = diff > 0
        if self._stealth_dimmed:
            return QColor(t.stealth_up if is_up else t.stealth_down)
        if self._red_up:
            return QColor(t.market_red if is_up else t.market_green)
        return QColor(t.market_green if is_up else t.market_red)

    def paintEvent(self, event) -> None:  # noqa: N802
        rect = self.rect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        dpr = self.devicePixelRatioF() or 1.0
        cache_key = (rect.width(), rect.height(), round(dpr, 2))

        if self._cache_pixmap is None or self._cache_key != cache_key:
            pm = QPixmap(max(1, int(round(rect.width() * dpr))), max(1, int(round(rect.height() * dpr))))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing, True)

            pad_x = 2.0
            pad_y = max(2.5, min(5.5, rect.height() * 0.13))
            w = max(1.0, rect.width() - pad_x * 2)
            h = max(1.0, rect.height() - pad_y * 2)

            if not self._prices:
                mid_y = _snap_px(pad_y + h / 2.0, dpr)
                pen = QPen(self._theme.spark_ref_line, max(0.75, 1.0 / dpr))
                pen.setDashPattern([2.5, 2.5])
                p.setPen(pen)
                p.drawLine(QPointF(pad_x, mid_y), QPointF(pad_x + w, mid_y))
            elif self._series_mode == "turnover":
                self._paint_turnover(p, pad_x, pad_y, w, h, dpr)
            else:
                self._paint_price(p, pad_x, pad_y, w, h, dpr)
            p.end()
            self._cache_pixmap = pm
            self._cache_key = cache_key

        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._cache_pixmap)
        if self._hover_idx >= 0 and self._plot_geom is not None and self._prices:
            self._paint_crosshair(painter, dpr)
        painter.end()

    def _paint_crosshair(self, painter: QPainter, dpr: float) -> None:
        if self._plot_geom is None:
            return
        pad_x, pad_y, w, h, low_v, span, denom = self._plot_geom
        idx = min(max(0, self._hover_idx), len(self._prices) - 1)
        val = self._prices[idx]
        hx = pad_x + (idx / max(denom, 1)) * w
        ratio = max(0.0, min(1.0, (val - low_v) / max(span, 1e-6)))
        hy = pad_y + h * (1.0 - ratio)

        painter.setRenderHint(QPainter.Antialiasing, True)
        hairline = max(0.75, 1.0 / dpr)
        sx = _snap_px(hx, dpr)

        v_pen = QPen(self._theme.crosshair_line, hairline)
        v_pen.setDashPattern([2.0, 2.0])
        painter.setPen(v_pen)
        painter.drawLine(QPointF(sx, pad_y), QPointF(sx, pad_y + h))

        dot_c = self._trend_color()
        painter.setPen(QPen(self._theme.crosshair_dot_ring, 1.1))
        painter.setBrush(dot_c)
        r = 2.4
        painter.drawEllipse(QRectF(hx - r, hy - r, r * 2.0, r * 2.0))

    @staticmethod
    def _fmt_turnover_short(val: float) -> str:
        if val >= 1e12:
            return f"{val / 1e12:.2f}万亿"
        if val >= 1e8:
            return f"{val / 1e8:.0f}亿"
        return f"{val / 1e4:.0f}万"

    def _update_crosshair_hud(self, idx: int) -> None:
        if not self._prices or idx < 0 or idx >= len(self._prices) or self._plot_geom is None:
            _CrosshairHud.hide_global()
            return
        pad_x, _pad_y, w, _h, _low_v, _span, denom = self._plot_geom
        hx = pad_x + (idx / max(denom, 1)) * w
        anchor = self.mapToGlobal(QPoint(int(round(hx)), 0))
        t_txt = self._times[idx] if idx < len(self._times) else ""

        t = self._theme
        if self._series_mode == "turnover":
            cur_v = self._prices[idx]
            cur_txt = self._fmt_turnover_short(cur_v)
            diff_html = ""
            if idx < len(self._compare_series) and self._compare_series[idx] > 0:
                diff_yi = (cur_v - self._compare_series[idx]) / 1e8
                sign = "+" if diff_yi > 0 else ""
                if diff_yi > 0:
                    dc = t.market_red if self._red_up else t.market_green
                elif diff_yi < 0:
                    dc = t.market_green if self._red_up else t.market_red
                else:
                    dc = t.market_flat
                diff_html = f'&nbsp;<span style="color:{dc};font-weight:600">{sign}{diff_yi:.0f}亿</span>'
            time_html = f'<span style="color:{t.hud_time_hex}">{t_txt}</span>&nbsp;&nbsp;' if t_txt else ""
            html = f'{time_html}<span style="color:{t.hud_val_hex};font-weight:600">今{cur_txt}</span>{diff_html}'
        else:
            p = self._prices[idx]
            pre = self._pre_close if self._pre_close > 0 else self._prices[0]
            pct = ((p - pre) / pre * 100.0) if pre > 0 else 0.0
            sign = "+" if pct > 0 else ""
            if abs(pct) < 1e-6:
                pc = t.market_flat
            elif pct > 0:
                pc = t.market_red if self._red_up else t.market_green
            else:
                pc = t.market_green if self._red_up else t.market_red
            dec = 3 if (self._decimal >= 3 and p < 10) else 2
            time_html = f'<span style="color:{t.hud_time_hex}">{t_txt}</span>&nbsp;&nbsp;' if t_txt else ""
            html = (
                f'{time_html}'
                f'<span style="color:{t.hud_val_hex};font-weight:600">{p:.{dec}f}</span>&nbsp;&nbsp;'
                f'<span style="color:{pc};font-weight:600">{sign}{pct:.2f}%</span>'
            )

        _CrosshairHud.set_global_theme(t)
        _CrosshairHud.get().show_at(html, anchor, self.height())

    def clear_hover(self) -> None:
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        _CrosshairHud.hide_global()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not event.buttons() and self._prices and self._plot_geom is not None:
            pad_x, _pad_y, w, _h, _low_v, _span, denom = self._plot_geom
            mx = event.position().x()
            if w > 1.0:
                frac = max(0.0, min(1.0, (mx - pad_x) / w))
                idx = min(len(self._prices) - 1, max(0, int(round(frac * max(denom, 1)))))
                if idx != self._hover_idx:
                    self._hover_idx = idx
                    self.update()
                self._update_crosshair_hud(idx)
        elif event.buttons():
            self.clear_hover()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.clear_hover()
        super().mousePressEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.clear_hover()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.clear_hover()
        super().hideEvent(event)

    def _paint_turnover(
        self,
        painter: QPainter,
        pad_x: float,
        pad_y: float,
        w: float,
        h: float,
        dpr: float,
    ) -> None:
        """绘制今日累计成交额（锐利亮白线 + 克制渐变）vs 昨日全天累计成交额（细灰线）+ 预测全天虚线"""
        today = self._prices
        yest = self._compare_series
        bottom_y = pad_y + h
        hairline = max(0.75, 1.0 / dpr)

        max_candidates = [v for v in today if v > 0] + [v for v in yest if v > 0]
        if self._pred_value > 0:
            max_candidates.append(self._pred_value)
        if not max_candidates:
            mid_y = _snap_px(pad_y + h / 2.0, dpr)
            pen = QPen(self._theme.spark_ref_line, hairline)
            pen.setDashPattern([2.5, 2.5])
            painter.setPen(pen)
            painter.drawLine(QPointF(pad_x, mid_y), QPointF(pad_x + w, mid_y))
            return

        max_v = max(max_candidates) * 1.08
        total_slots = max(len(yest) - 1, len(today) - 1, 240)
        t = self._theme

        def map_y(val: float) -> float:
            ratio = max(0.0, min(1.0, val / max_v))
            return pad_y + h * (1.0 - ratio)

        # 1. 预测全天成交额参考虚线（物理像素对齐）
        if self._pred_value > 0:
            pred_y = _snap_px(map_y(self._pred_value), dpr)
            pred_c = QColor(t.stealth_down if self._stealth_dimmed else t.turnover_pred_hex)
            pred_c.setAlpha(118 if t.is_dark else 135)
            pred_pen = QPen(pred_c, hairline)
            pred_pen.setDashPattern([2.5, 2.5])
            painter.setPen(pred_pen)
            painter.drawLine(QPointF(pad_x, pred_y), QPointF(pad_x + w, pred_y))

        # 2. 昨日全天累计成交额曲线（降采样防重叠）
        if yest:
            yest_c = QColor(t.stealth_down if self._stealth_dimmed else t.turnover_yest_hex)
            yest_c.setAlpha(170 if t.is_dark else 160)
            yest_pts = [
                QPointF(pad_x + (idx / max(len(yest) - 1, 1)) * w, map_y(val))
                for idx, val in enumerate(yest)
            ]
            yest_pts = _downsample_minmax(yest_pts, max(16, int(w / 1.5)))
            yest_path = QPainterPath()
            yest_path.moveTo(yest_pts[0])
            for pt in yest_pts[1:]:
                yest_path.lineTo(pt)
            yest_stroke = max(0.95, min(1.3, h * 0.045))
            painter.setPen(QPen(yest_c, yest_stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(yest_path)

        # 3. 今日实时累计成交额曲线（锐利主线 + 通透底部渐变）
        if today:
            today_c = QColor(t.stealth_up if self._stealth_dimmed else t.turnover_today_hex)
            denom = total_slots if self._full_day_scale else max(len(today) - 1, 1)
            self._plot_geom = (pad_x, pad_y, w, h, 0.0, max_v, denom)
            pts = [
                QPointF(pad_x + (idx / max(denom, 1)) * w, map_y(val))
                for idx, val in enumerate(today)
            ]
            if len(pts) == 1:
                pts.append(QPointF(pts[0].x() + 2.5, pts[0].y()))
            else:
                draw_span = max(8.0, pts[-1].x() - pts[0].x())
                pts = _downsample_minmax(pts, max(12, int(draw_span / 1.5)))

            line_path = QPainterPath()
            line_path.moveTo(pts[0])
            for pt in pts[1:]:
                line_path.lineTo(pt)

            fill_path = QPainterPath(line_path)
            fill_path.lineTo(QPointF(pts[-1].x(), bottom_y))
            fill_path.lineTo(QPointF(pts[0].x(), bottom_y))
            fill_path.closeSubpath()

            gradient = QLinearGradient(0, pad_y, 0, bottom_y)
            top_c = QColor(today_c)
            top_c.setAlpha(42)
            bot_c = QColor(today_c)
            bot_c.setAlpha(0)
            gradient.setColorAt(0.0, top_c)
            gradient.setColorAt(1.0, bot_c)

            painter.setPen(Qt.NoPen)
            painter.setBrush(gradient)
            painter.drawPath(fill_path)

            today_stroke = max(1.15, min(1.65, h * 0.056))
            painter.setPen(QPen(today_c, today_stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(line_path)

            # 末端精致亮点（紧致光环，不糊线条）
            last_pt = pts[-1]
            dot_r = max(1.3, min(2.0, h * 0.072))
            halo = QColor(today_c)
            halo.setAlpha(48)
            painter.setPen(Qt.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QRectF(last_pt.x() - dot_r * 1.55, last_pt.y() - dot_r * 1.55, dot_r * 3.1, dot_r * 3.1))
            painter.setBrush(today_c)
            painter.drawEllipse(QRectF(last_pt.x() - dot_r, last_pt.y() - dot_r, dot_r * 2, dot_r * 2))

    def _paint_price(
        self,
        painter: QPainter,
        pad_x: float,
        pad_y: float,
        w: float,
        h: float,
        dpr: float,
    ) -> None:
        pre_close = self._pre_close if self._pre_close > 0 else self._prices[0]
        has_vwap = self._show_vwap and len(self._avg_prices) == len(self._prices) and len(self._avg_prices) >= 2
        all_vals = list(self._prices) + [pre_close]
        if has_vwap:
            all_vals.extend(v for v in self._avg_prices if v > 0)
        min_v = min(all_vals)
        max_v = max(all_vals)

        max_dev = max(abs(max_v - pre_close), abs(pre_close - min_v))
        if self._soft_amplitude_scale and pre_close > 0:
            # 固定对称软刻度模式：以昨收为中轴，按幅度比例呈现强弱
            floor_dev = pre_close * self._soft_floor_pct
            half_span = max(max_dev * 1.12, floor_dev)
            low_v = pre_close - half_span
            high_v = pre_close + half_span
        else:
            # 默认高清晰自适应模式：充分利用纵向空间，±0.2% 也能清晰看清每次波峰波谷与均线交叉
            min_dev = pre_close * 0.0015 if pre_close > 0 else 0.01
            if max_dev < min_dev:
                low_v = pre_close - min_dev
                high_v = pre_close + min_dev
            else:
                margin = (max_v - min_v) * 0.08
                low_v = min_v - margin
                high_v = max_v + margin

        span = max(high_v - low_v, 1e-6)
        hairline = max(0.75, 1.0 / dpr)
        abs_pct = abs(self._prices[-1] - pre_close) / pre_close if pre_close > 0 else 0.0

        def map_y(val: float) -> float:
            ratio = (val - low_v) / span
            return pad_y + h * (1.0 - ratio)

        # 1. 昨收参考虚线（物理像素中心对齐，杜绝跨像素发虚）
        base_y = _snap_px(map_y(pre_close), dpr)
        base_pen = QPen(self._theme.spark_ref_line, hairline)
        base_pen.setDashPattern([2.0, 2.5])
        painter.setPen(base_pen)
        painter.drawLine(QPointF(pad_x, base_y), QPointF(pad_x + w, base_y))

        n = len(self._prices)
        denom = max(self._trends_total - 1, n - 1, 1) if self._full_day_scale else max(n - 1, 1)
        self._plot_geom = (pad_x, pad_y, w, h, low_v, span, denom)

        raw_points: list[QPointF] = []
        if n == 1:
            y0 = map_y(self._prices[0])
            raw_points = [QPointF(pad_x, y0), QPointF(pad_x + 3.0, y0)]
        else:
            for idx, val in enumerate(self._prices):
                x = pad_x + (idx / denom) * w
                y = map_y(val)
                raw_points.append(QPointF(x, y))

        color = self._trend_color()
        bottom_y = pad_y + h

        # 2. 底层克制微缩量能柱（物理像素对齐 + 稀疏间距，不干扰折线锐度）
        if self._volumes and len(self._volumes) == n:
            max_vol = max(self._volumes)
            if max_vol > 0:
                vol_max_h = h * 0.20
                bar_color = QColor(color)
                bar_color.setAlpha(30)
                painter.setPen(QPen(bar_color, hairline))
                draw_span_vol = max(1.0, raw_points[-1].x() - raw_points[0].x())
                step = max(1, int(n / max(1.0, draw_span_vol / 2.5)))
                for idx in range(0, n, step):
                    v = self._volumes[idx]
                    if v <= 0:
                        continue
                    bh = (v / max_vol) * vol_max_h
                    bx = _snap_px(raw_points[idx].x(), dpr)
                    painter.drawLine(QPointF(bx, bottom_y), QPointF(bx, bottom_y - bh))

        # 3. 按实际绘制宽度做极值保留降采样（约每 1.5px 一个关键转折点，消除亚像素堆叠）
        if len(raw_points) > 2:
            draw_span = max(8.0, raw_points[-1].x() - raw_points[0].x())
            points = _downsample_minmax(raw_points, max(12, int(draw_span / 1.5)))
        else:
            points = raw_points

        line_path = QPainterPath()
        line_path.moveTo(points[0])
        for pt in points[1:]:
            line_path.lineTo(pt)

        fill_path = QPainterPath(line_path)
        fill_path.lineTo(QPointF(points[-1].x(), bottom_y))
        fill_path.lineTo(QPointF(points[0].x(), bottom_y))
        fill_path.closeSubpath()

        # 4. 通透克制的渐变填充（随涨跌幅强弱微调饱和层次，不压平波动也能感知强弱）
        top_y = min(pt.y() for pt in points)
        gradient = QLinearGradient(0, top_y, 0, bottom_y)
        top_alpha = 36
        if not self._stealth_dimmed:
            if abs_pct >= 0.05:
                top_alpha = 56
            elif abs_pct >= 0.02:
                top_alpha = 46
            elif abs_pct < 0.005:
                top_alpha = 26
        top_color = QColor(color)
        top_color.setAlpha(top_alpha)
        mid_color = QColor(color)
        mid_color.setAlpha(max(8, top_alpha // 4))
        bottom_color = QColor(color)
        bottom_color.setAlpha(0)
        gradient.setColorAt(0.0, top_color)
        gradient.setColorAt(0.6, mid_color)
        gradient.setColorAt(1.0, bottom_color)

        painter.setPen(Qt.NoPen)
        painter.setBrush(gradient)
        painter.drawPath(fill_path)

        # 4.5 分时均价线（VWAP）：极细克制的暖金/银灰均线，直观判断股价在均线上（强势）还是下（弱势）
        if has_vwap:
            vwap_raw = [
                QPointF(pad_x + (idx / denom) * w, map_y(val))
                for idx, val in enumerate(self._avg_prices)
                if val > 0
            ]
            if len(vwap_raw) >= 2:
                v_span = max(8.0, vwap_raw[-1].x() - vwap_raw[0].x())
                vwap_pts = _downsample_minmax(vwap_raw, max(12, int(v_span / 1.8)))
                vwap_path = QPainterPath()
                vwap_path.moveTo(vwap_pts[0])
                for pt in vwap_pts[1:]:
                    vwap_path.lineTo(pt)
                vwap_c = QColor(self._theme.vwap_stealth_hex if self._stealth_dimmed else self._theme.vwap_hex)
                vwap_c.setAlpha(98 if self._stealth_dimmed else (172 if self._theme.is_dark else 198))
                vwap_w = max(0.88, min(1.18, h * 0.039))
                painter.setPen(QPen(vwap_c, vwap_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(vwap_path)

        # 5. 锐利高对比主折线（移除模糊粗光晕，精细线宽）
        stroke_w = max(1.05, min(1.55, h * 0.055))
        line_pen = QPen(color, stroke_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(line_pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(line_path)

        # 6. 末端精致高光点
        last_pt = points[-1]
        dot_r = max(1.25, min(2.0, h * 0.072))
        halo_alpha = 68 if (self._soft_amplitude_scale and not self._stealth_dimmed and abs_pct >= 0.03) else 46
        halo = QColor(color)
        halo.setAlpha(halo_alpha)
        painter.setPen(Qt.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QRectF(last_pt.x() - dot_r * 1.6, last_pt.y() - dot_r * 1.6, dot_r * 3.2, dot_r * 3.2))

        painter.setBrush(color)
        painter.drawEllipse(QRectF(last_pt.x() - dot_r, last_pt.y() - dot_r, dot_r * 2, dot_r * 2))
