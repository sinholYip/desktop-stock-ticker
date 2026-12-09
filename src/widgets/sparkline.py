from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QSizePolicy, QWidget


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
    COLOR_TURNOVER_TODAY = QColor("#F8FAFC")
    COLOR_TURNOVER_YEST = QColor("#9CA3AF")
    COLOR_TURNOVER_PRED = QColor("#D4D4D8")
    COLOR_STEALTH_UP = QColor("#94A3B8")
    COLOR_STEALTH_DOWN = QColor("#64748B")

    def __init__(
        self,
        parent: QWidget | None = None,
        series_mode: str = "price",
    ) -> None:
        super().__init__(parent)
        self._series_mode = series_mode  # "price" | "turnover"
        self._prices: list[float] = []
        self._compare_series: list[float] = []  # 昨日全天累计成交额曲线
        self._pred_value: float = 0.0  # 预测全天成交额水平线
        self._volumes: list[float] = []
        self._pre_close: float = 0.0
        self._trends_total: int = 241
        self._red_up: bool = True
        self._full_day_scale: bool = True
        self._stealth_dimmed: bool = False
        self._cache_pixmap: QPixmap | None = None
        self._cache_key: tuple[int, int, float] | None = None

        self.setMinimumHeight(16)
        self.setMinimumWidth(48)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAttribute(Qt.WA_TranslucentBackground)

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
    ) -> None:
        self._prices = prices
        self._compare_series = compare_series or []
        self._pred_value = pred_value
        self._volumes = volumes or []
        self._pre_close = pre_close
        self._trends_total = max(trends_total, len(prices), len(self._compare_series), 2)
        self._red_up = red_up
        self._full_day_scale = full_day_scale
        self._stealth_dimmed = stealth_dimmed
        self._cache_pixmap = None
        self.update()

    def set_style_options(
        self,
        red_up: bool,
        full_day_scale: bool,
        stealth_dimmed: bool = False,
    ) -> None:
        if (
            self._red_up == red_up
            and self._full_day_scale == full_day_scale
            and self._stealth_dimmed == stealth_dimmed
        ):
            return
        self._red_up = red_up
        self._full_day_scale = full_day_scale
        self._stealth_dimmed = stealth_dimmed
        self._cache_pixmap = None
        self.update()

    def _trend_color(self) -> QColor:
        if self._series_mode == "turnover":
            return self.COLOR_STEALTH_UP if self._stealth_dimmed else self.COLOR_TURNOVER_TODAY
        if not self._prices or self._pre_close <= 0:
            return self.COLOR_FLAT
        diff = self._prices[-1] - self._pre_close
        if abs(diff) < 1e-9:
            return self.COLOR_FLAT
        is_up = diff > 0
        if self._stealth_dimmed:
            return self.COLOR_STEALTH_UP if is_up else self.COLOR_STEALTH_DOWN
        if self._red_up:
            return self.COLOR_RED if is_up else self.COLOR_GREEN
        return self.COLOR_GREEN if is_up else self.COLOR_RED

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

            pad_x = 3.5
            pad_y = max(2.5, min(5.5, rect.height() * 0.13))
            w = max(1.0, rect.width() - pad_x * 2)
            h = max(1.0, rect.height() - pad_y * 2)

            if not self._prices:
                mid_y = _snap_px(pad_y + h / 2.0, dpr)
                pen = QPen(QColor(255, 255, 255, 42), max(0.75, 1.0 / dpr))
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
        painter.end()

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
            pen = QPen(QColor(255, 255, 255, 42), hairline)
            pen.setDashPattern([2.5, 2.5])
            painter.setPen(pen)
            painter.drawLine(QPointF(pad_x, mid_y), QPointF(pad_x + w, mid_y))
            return

        max_v = max(max_candidates) * 1.08
        total_slots = max(len(yest) - 1, len(today) - 1, 240)

        def map_y(val: float) -> float:
            ratio = max(0.0, min(1.0, val / max_v))
            return pad_y + h * (1.0 - ratio)

        # 1. 预测全天成交额参考虚线（物理像素对齐）
        if self._pred_value > 0:
            pred_y = _snap_px(map_y(self._pred_value), dpr)
            pred_c = QColor(self.COLOR_STEALTH_DOWN if self._stealth_dimmed else self.COLOR_TURNOVER_PRED)
            pred_c.setAlpha(110)
            pred_pen = QPen(pred_c, hairline)
            pred_pen.setDashPattern([2.5, 2.5])
            painter.setPen(pred_pen)
            painter.drawLine(QPointF(pad_x, pred_y), QPointF(pad_x + w, pred_y))

        # 2. 昨日全天累计成交额曲线（降采样防重叠）
        if yest:
            yest_c = QColor(self.COLOR_STEALTH_DOWN if self._stealth_dimmed else self.COLOR_TURNOVER_YEST)
            yest_c.setAlpha(170)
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
            today_c = QColor(self.COLOR_STEALTH_UP if self._stealth_dimmed else self.COLOR_TURNOVER_TODAY)
            denom = total_slots if self._full_day_scale else max(len(today) - 1, 1)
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
        all_vals = list(self._prices) + [pre_close]
        min_v = min(all_vals)
        max_v = max(all_vals)

        max_dev = max(abs(max_v - pre_close), abs(pre_close - min_v))
        min_dev = pre_close * 0.003 if pre_close > 0 else 0.01
        if max_dev < min_dev:
            low_v = pre_close - min_dev
            high_v = pre_close + min_dev
        else:
            margin = (max_v - min_v) * 0.10
            low_v = min_v - margin
            high_v = max_v + margin

        span = max(high_v - low_v, 1e-6)
        hairline = max(0.75, 1.0 / dpr)

        def map_y(val: float) -> float:
            ratio = (val - low_v) / span
            return pad_y + h * (1.0 - ratio)

        # 1. 昨收参考虚线（物理像素中心对齐，杜绝跨像素发虚）
        base_y = _snap_px(map_y(pre_close), dpr)
        base_pen = QPen(QColor(255, 255, 255, 52), hairline)
        base_pen.setDashPattern([2.0, 2.5])
        painter.setPen(base_pen)
        painter.drawLine(QPointF(pad_x, base_y), QPointF(pad_x + w, base_y))

        n = len(self._prices)
        denom = max(self._trends_total - 1, n - 1, 1) if self._full_day_scale else max(n - 1, 1)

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

        # 4. 通透克制的渐变填充（突出主体折线对比度）
        top_y = min(pt.y() for pt in points)
        gradient = QLinearGradient(0, top_y, 0, bottom_y)
        top_color = QColor(color)
        top_color.setAlpha(36)
        mid_color = QColor(color)
        mid_color.setAlpha(10)
        bottom_color = QColor(color)
        bottom_color.setAlpha(0)
        gradient.setColorAt(0.0, top_color)
        gradient.setColorAt(0.6, mid_color)
        gradient.setColorAt(1.0, bottom_color)

        painter.setPen(Qt.NoPen)
        painter.setBrush(gradient)
        painter.drawPath(fill_path)

        # 5. 锐利高对比主折线（移除模糊粗光晕，精细线宽）
        stroke_w = max(1.05, min(1.55, h * 0.055))
        line_pen = QPen(color, stroke_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(line_pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(line_path)

        # 6. 末端精致高光点
        last_pt = points[-1]
        dot_r = max(1.25, min(2.0, h * 0.072))
        halo = QColor(color)
        halo.setAlpha(46)
        painter.setPen(Qt.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QRectF(last_pt.x() - dot_r * 1.6, last_pt.y() - dot_r * 1.6, dot_r * 3.2, dot_r * 3.2))

        painter.setBrush(color)
        painter.drawEllipse(QRectF(last_pt.x() - dot_r, last_pt.y() - dot_r, dot_r * 2, dot_r * 2))
