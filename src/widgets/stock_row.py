from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QRectF,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from market_api import StockQuote, format_amount, format_volume, is_index_secid
from widgets.sparkline import SparklineWidget


# 纯粹黑白灰系徽章：无色偏、高对比银白字 + 暗炭灰胶囊
MARKET_BADGE_COLORS = {
    "A": ("#F0F0F3", "rgba(255, 255, 255, 0.18)"),
    "板": ("#E4E4E7", "rgba(255, 255, 255, 0.16)"),
    "基": ("#E4E4E7", "rgba(255, 255, 255, 0.16)"),
    "港": ("#E4E4E7", "rgba(255, 255, 255, 0.16)"),
    "美": ("#E4E4E7", "rgba(255, 255, 255, 0.16)"),
    "指": ("#E4E4E7", "rgba(255, 255, 255, 0.16)"),
}


class _AnomalySweepOverlay(QWidget):
    """异动扫光覆盖层：无焦点、鼠标穿透，仅在触发异动时显示，静止零开销"""

    COLOR_RED = QColor("#FF2E43")
    COLOR_GREEN = QColor("#00E07A")

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._progress: float = 0.0
        self._base_color: QColor = QColor(self.COLOR_RED)
        self._bright_color: QColor = QColor("#FF6B78")
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.hide()

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(1100)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Linear)
        self._anim.valueChanged.connect(self._on_anim_value)
        self._anim.finished.connect(self._on_anim_finished)

    def start(self, is_red: bool) -> None:
        self._base_color = QColor(self.COLOR_RED if is_red else self.COLOR_GREEN)
        self._bright_color = QColor("#FF6B78" if is_red else "#4DFFB0")
        self._anim.stop()
        self._progress = 0.0
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self.show()
        self.raise_()
        self._anim.start()

    def stop(self) -> None:
        if self._anim.state() == QVariantAnimation.Running:
            self._anim.stop()
        if self.isVisible():
            self.hide()
        self._progress = 0.0

    def _on_anim_value(self, val) -> None:
        self._progress = float(val)
        self.update()

    def _on_anim_finished(self) -> None:
        self._progress = 0.0
        self.hide()

    def paintEvent(self, event) -> None:  # noqa: N802
        w, h = float(self.width()), float(self.height())
        if w <= 2.0 or h <= 2.0:
            return
        t = max(0.0, min(1.0, self._progress))
        if t <= 0.0 or t >= 1.0:
            return

        # 柔和底色微光与边框脉冲：快速亮起，饱满停留后优雅消退
        if t < 0.12:
            env = t / 0.12
        else:
            env = max(0.0, 1.0 - (t - 0.12) / 0.88) ** 1.15

        rect = QRectF(0.7, 0.7, w - 1.4, h - 1.4)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 6.0, 6.0)

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setClipPath(clip)

        # 1. 全行饱满底色泛光（余光也能秒定位红/绿异动标的）
        wash = QColor(self._base_color)
        wash.setAlpha(int(round(78 * env)))
        p.fillRect(rect, wash)

        # 2. 高饱和斜向扫光光带：左 -> 右强烈划过整个标的区域
        sweep_t = min(1.0, t / 0.92)
        eased_x = 1.0 - (1.0 - sweep_t) ** 1.65
        band_w = max(66.0, w * 0.48)
        center_x = -band_w * 0.55 + (w + band_w * 1.1) * eased_x
        skew = h * 0.48
        beam_fade = 1.0 if t < 0.78 else max(0.0, (1.0 - t) / 0.22)

        grad = QLinearGradient(center_x - band_w * 0.5, 0.0, center_x + band_w * 0.5, skew)
        c_edge = QColor(self._base_color)
        c_edge.setAlpha(0)
        c_mid = QColor(self._base_color)
        c_mid.setAlpha(int(round(112 * beam_fade)))
        c_core = QColor(self._bright_color)
        c_core.setAlpha(int(round(178 * beam_fade)))
        grad.setColorAt(0.00, c_edge)
        grad.setColorAt(0.24, c_mid)
        grad.setColorAt(0.46, c_core)
        grad.setColorAt(0.50, c_core)
        grad.setColorAt(0.54, c_core)
        grad.setColorAt(0.76, c_mid)
        grad.setColorAt(1.00, c_edge)
        p.fillRect(rect, grad)

        # 3. 醒目红/绿霓虹描边强化视觉边界
        p.setClipping(False)
        border = QColor(self._base_color)
        border.setAlpha(int(round(225 * env)))
        p.setPen(QPen(border, 1.4))
        p.setBrush(Qt.NoBrush)
        p.drawPath(clip)
        p.end()


class StockRowWidget(QWidget):
    """单只股票悬浮展示行：自适应尺寸 + 走势缩略图 + 悬停快捷删除"""

    move_up_requested = Signal(str)
    move_down_requested = Signal(str)
    pin_top_requested = Signal(str)
    remove_requested = Signal(str)
    move_to_group_requested = Signal(str, str)  # (secid, target_group_id)
    drag_started = Signal(str)
    drag_moved = Signal(str, int)
    drag_finished = Signal(str)

    def __init__(
        self,
        secid: str,
        name: str,
        code: str,
        market: str,
        minimal_mode: bool = True,
        red_up: bool = True,
        full_day_scale: bool = True,
        stealth_dimmed: bool = False,
        show_vwap: bool = True,
        soft_amplitude_scale: bool = False,
        groups_provider=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.secid = secid
        self._name = name
        self._code = code
        self._market = market
        self._minimal_mode = minimal_mode
        self._red_up = red_up
        self._full_day_scale = full_day_scale
        self._stealth_dimmed = stealth_dimmed
        self._show_vwap = show_vwap
        self._soft_amplitude_scale = soft_amplitude_scale
        self._groups_provider = groups_provider
        self._last_quote: StockQuote | None = None
        self._max_name_chars = 4
        self._row_height = 25
        self._badge_font_px = 8
        self._last_scale_key: tuple[int, int, bool] | None = None
        self._last_badge_style_key: tuple[int, bool, str] | None = None
        self._last_pct_color: str = ""
        self._press_global_pos: QPoint | None = None
        self._is_dragging: bool = False

        self.setObjectName("StockRow")
        self.setFixedHeight(self._row_height)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

        self._build_ui()
        self.apply_mode(
            minimal_mode,
            red_up,
            full_day_scale,
            stealth_dimmed,
            show_vwap=show_vwap,
            soft_amplitude_scale=soft_amplitude_scale,
        )

    def _build_ui(self) -> None:
        self._row_layout = QHBoxLayout(self)
        self._row_layout.setContentsMargins(6, 1, 6, 1)
        self._row_layout.setSpacing(5)

        # 左侧：名称 + 极简市场微标（悬停左侧区时，微标原地切换为 × 删除按钮，零遮挡走势与价格）
        self.left_box = QWidget(self)
        self.left_box.setFixedWidth(68)
        self.left_box.installEventFilter(self)
        left_layout = QHBoxLayout(self.left_box)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(3)

        self.badge_label = QLabel(self._market, self.left_box)
        self.badge_label.setAlignment(Qt.AlignCenter)
        self.badge_label.setFixedSize(15, 15)
        self._apply_badge_style(font_px=8)

        self.name_label = QLabel(self._name, self.left_box)
        self.name_label.setFont(QFont("Microsoft YaHei UI", 8))
        self.name_label.setStyleSheet("color: #ECEEF6; background: transparent;")

        left_layout.addWidget(self.badge_label, 0, Qt.AlignVCenter)
        left_layout.addWidget(self.name_label, 1, Qt.AlignVCenter)

        # 中间主角：分时走势缩略图（自适应拉伸）
        self.sparkline = SparklineWidget(self, series_mode="price")

        # 右侧：涨跌幅 & 现价（纯图模式下隐藏）
        self.quote_box = QWidget(self)
        self.quote_box.setFixedWidth(52)
        quote_layout = QVBoxLayout(self.quote_box)
        quote_layout.setContentsMargins(0, 0, 0, 0)
        quote_layout.setSpacing(0)

        self.pct_label = QLabel("--", self.quote_box)
        self.pct_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        pct_font = QFont("Consolas", 8)
        pct_font.setBold(True)
        self.pct_label.setFont(pct_font)
        self.pct_label.setStyleSheet("color: #8B949E; background: transparent;")

        self.price_label = QLabel("--", self.quote_box)
        self.price_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.price_label.setFont(QFont("Consolas", 7))
        self.price_label.setStyleSheet("color: #B4B4BC; background: transparent;")

        quote_layout.addWidget(self.pct_label)
        quote_layout.addWidget(self.price_label)

        self._row_layout.addWidget(self.left_box)
        self._row_layout.addWidget(self.sparkline, 1)
        self._row_layout.addWidget(self.quote_box)

        # 原地替换左侧市场微标的快捷删除按钮（仅悬停左侧区显现，悬停按钮本身才亮红防误触）
        self.btn_delete = QPushButton("×", self.left_box)
        self.btn_delete.setFixedSize(15, 15)
        self.btn_delete.setCursor(Qt.PointingHandCursor)
        self.btn_delete.setToolTip(f"删除 {self._name}")
        self._apply_delete_btn_style(font_px=10)
        self.btn_delete.clicked.connect(lambda: self.remove_requested.emit(self.secid))
        self.btn_delete.hide()

        self._sweep_overlay = _AnomalySweepOverlay(self)
        self._apply_row_stylesheet(dragging=False)

    def _apply_delete_btn_style(self, font_px: int = 10) -> None:
        self.btn_delete.setStyleSheet(
            f"""
            QPushButton {{
                color: rgba(229, 229, 231, 0.78);
                background-color: rgba(26, 26, 30, 245);
                border: 1px solid rgba(255, 255, 255, 0.20);
                border-radius: 4px;
                font-size: {font_px}px;
                font-weight: 700;
                padding-bottom: 1px;
            }}
            QPushButton:hover {{
                color: #FFFFFF;
                background-color: #E53935;
                border-color: #E53935;
            }}
            """
        )

    def _apply_row_stylesheet(self, dragging: bool = False) -> None:
        if dragging:
            self.setStyleSheet(
                """
                QWidget#StockRow {
                    background-color: rgba(34, 34, 38, 230);
                    border: 1px solid rgba(255, 255, 255, 0.24);
                    border-radius: 6px;
                }
                """
            )
        else:
            self.setStyleSheet(
                """
                QWidget#StockRow {
                    background-color: transparent;
                    border: 1px solid transparent;
                    border-radius: 6px;
                }
                QWidget#StockRow:hover {
                    background-color: rgba(255, 255, 255, 0.055);
                }
                """
            )

    def trigger_anomaly_sweep(self, direction: str) -> None:
        """触发单行异动扫光动效：direction 为 'up' 或 'down'（颜色跟随红涨绿跌设置）"""
        if self._is_dragging or direction not in ("up", "down"):
            return
        is_up = direction == "up"
        is_red = is_up if self._red_up else (not is_up)
        self._sweep_overlay.start(is_red=is_red)

    def stop_anomaly_sweep(self) -> None:
        self._sweep_overlay.stop()

    def set_dragging(self, active: bool) -> None:
        self._is_dragging = active
        self._apply_row_stylesheet(dragging=active)
        if active:
            self._sweep_overlay.stop()
            self.sparkline.clear_hover()
            self.btn_delete.hide()
            self.setCursor(Qt.ClosedHandCursor)
            self.raise_()
        else:
            self.unsetCursor()

    def _apply_badge_style(self, font_px: int | None = None) -> None:
        if font_px is not None:
            self._badge_font_px = font_px
        px = self._badge_font_px
        key = (px, self._stealth_dimmed, self._market)
        if key == self._last_badge_style_key:
            return
        self._last_badge_style_key = key
        if self._stealth_dimmed:
            fg, border = "#7A7A80", "rgba(255, 255, 255, 0.09)"
        else:
            fg, border = MARKET_BADGE_COLORS.get(self._market, ("#EBEBEF", "rgba(255, 255, 255, 0.16)"))
        self.badge_label.setStyleSheet(
            f"color: {fg}; background-color: rgba(26, 26, 30, 235); "
            f"border: 1px solid {border}; border-radius: 4px; "
            f"font-size: {px}px; font-weight: 600; font-family: 'Microsoft YaHei UI';"
        )
        if hasattr(self, "name_label"):
            self.name_label.setStyleSheet("color: #F2F2F5; background: transparent;")

    def apply_scale(self, row_height: int, window_width: int) -> None:
        """根据窗口当前宽高响应式调整行高、字号、徽标与名称宽度"""
        clamped_h = max(22, min(68, row_height))
        scale_key = (clamped_h, window_width, self._minimal_mode)
        if scale_key == self._last_scale_key:
            return
        self._last_scale_key = scale_key
        self._row_height = clamped_h
        self.setFixedHeight(self._row_height)

        # 结合行高与宽度计算柔和缩放因子（1.0 为迷你默认基准）
        h_factor = self._row_height / 25.0
        w_factor = window_width / (200.0 if self._minimal_mode else 252.0)
        scale = max(0.76, min(1.55, min(h_factor, max(0.76, w_factor))))

        pad_x = 4 if window_width < 195 else max(5, int(6 * scale))
        pad_y = max(1, int(2 * scale))
        spacing = 3 if window_width < 195 else max(4, int(5 * scale))
        self._row_layout.setContentsMargins(pad_x, pad_y, pad_x, pad_y)
        self._row_layout.setSpacing(spacing)

        # 徽标、原地删除按钮与名称字号自适应
        badge_sz = max(13, min(20, int(15 * scale)))
        self.badge_label.setFixedSize(badge_sz, badge_sz)
        self.btn_delete.setFixedSize(badge_sz, badge_sz)
        self._apply_badge_style(font_px=max(7, min(11, int(8 * scale))))
        self._apply_delete_btn_style(font_px=max(9, min(13, int(10 * scale))))

        name_pt = max(6.8, min(11.5, 8.0 * scale))
        name_font = QFont("Microsoft YaHei UI")
        name_font.setPointSizeF(name_pt)
        name_font.setWeight(QFont.Medium if scale >= 1.15 else QFont.Normal)
        self.name_label.setFont(name_font)

        # 宽度足够时显示更多汉字；完整模式极窄时略收紧名称留出右侧现价/涨跌幅空间
        if window_width >= 330:
            self._max_name_chars = 7
        elif window_width >= 260:
            self._max_name_chars = 5
        elif not self._minimal_mode and window_width < 205:
            self._max_name_chars = 3
        else:
            self._max_name_chars = 4

        # 右侧价格/涨跌幅字号自适应，按真实字体宽度保底，避免右端数字被截断
        pct_pt = max(6.8, min(11.0, 8.0 * scale))
        pct_font = QFont("Consolas")
        pct_font.setPointSizeF(pct_pt)
        pct_font.setBold(True)
        self.pct_label.setFont(pct_font)

        price_pt = max(6.2, min(9.5, 7.0 * scale))
        price_font = QFont("Consolas")
        price_font.setPointSizeF(price_pt)
        self.price_label.setFont(price_font)
        self.price_label.setVisible(self._row_height >= 24)

        fm_pct = QFontMetrics(pct_font)
        fm_price = QFontMetrics(price_font)
        quote_w = max(
            int(48 * scale),
            fm_pct.horizontalAdvance(self.pct_label.text() if self.pct_label.text() != "--" else "+10.00%") + 3,
            fm_price.horizontalAdvance(self.price_label.text() if self.price_label.text() != "--" else "19999.99") + 3,
        )
        self.quote_box.setFixedWidth(quote_w)

        left_w = int(badge_sz + 8 + ((self._max_name_chars + 0.6) * name_pt * 1.38))
        max_left = int(window_width * (0.46 if self._minimal_mode else 0.36))
        min_left = 48 if (not self._minimal_mode and window_width < 205) else 58
        self.left_box.setFixedWidth(max(min_left, min(left_w, max_left)))
        self.sparkline.setMinimumWidth(20 if window_width < 210 else 44)

        self.name_label.setText(self._elide_name(self._name))
        self._position_delete_button()

    def _position_delete_button(self) -> None:
        g = self.badge_label.geometry()
        if g.width() > 0 and g.height() > 0:
            self.btn_delete.move(g.topLeft())
        else:
            y = max(0, (self.left_box.height() - self.btn_delete.height()) // 2)
            self.btn_delete.move(0, y)
        self.btn_delete.raise_()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.left_box:
            etype = event.type()
            if etype == QEvent.Enter and not self._is_dragging:
                self._position_delete_button()
                self.btn_delete.show()
            elif etype == QEvent.Leave:
                self.btn_delete.hide()
            elif etype == QEvent.Resize:
                self._position_delete_button()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_delete_button()
        if hasattr(self, "_sweep_overlay"):
            self._sweep_overlay.setGeometry(self.rect())

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.btn_delete.hide()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._press_global_pos = event.globalPosition().toPoint()
            self._is_dragging = False
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_global_pos is not None and event.buttons() & Qt.LeftButton:
            cur_global = event.globalPosition().toPoint()
            if not self._is_dragging:
                if abs(cur_global.y() - self._press_global_pos.y()) >= 5:
                    self.set_dragging(True)
                    self.drag_started.emit(self.secid)
            if self._is_dragging:
                self.drag_moved.emit(self.secid, cur_global.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self._press_global_pos is not None:
            was_dragging = self._is_dragging
            self._press_global_pos = None
            if was_dragging:
                self.set_dragging(False)
                self.drag_finished.emit(self.secid)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _elide_name(self, text: str) -> str:
        if len(text) > self._max_name_chars:
            return text[: self._max_name_chars] + "…"
        return text

    def _color_for_change(self, change: float) -> str:
        if abs(change) < 1e-9:
            return "#8B949E"
        if self._stealth_dimmed:
            return "#94A3B8" if change > 0 else "#6E7681"
        is_up = change > 0
        if self._red_up:
            return "#FF4D5A" if is_up else "#00C48C"
        return "#00C48C" if is_up else "#FF4D5A"

    def update_quote(self, quote: StockQuote) -> None:
        if quote.error and self._last_quote is not None:
            return

        self._last_quote = quote
        if quote.name:
            self._name = quote.name
            self.name_label.setText(self._elide_name(quote.name))
            self.btn_delete.setToolTip(f"删除 {quote.name}")
        if quote.code:
            self._code = quote.code

        dec = 3 if (quote.decimal >= 3 and quote.price < 10) else 2
        soft_floor = 0.008 if is_index_secid(self.secid, self._market, self._code) else 0.015
        self.sparkline.set_data(
            prices=quote.trends,
            pre_close=quote.pre_close,
            trends_total=quote.trends_total,
            red_up=self._red_up,
            full_day_scale=self._full_day_scale,
            volumes=quote.volumes,
            stealth_dimmed=self._stealth_dimmed,
            avg_prices=quote.avg_prices,
            show_vwap=self._show_vwap,
            soft_amplitude_scale=self._soft_amplitude_scale,
            soft_floor_pct=soft_floor,
            times=quote.times,
            decimal=dec,
        )
        self._refresh_quote_labels()

    def _refresh_quote_labels(self) -> None:
        self.name_label.setText(self._elide_name(self._name))
        q = self._last_quote
        if not q or q.price <= 0:
            self.pct_label.setText("--")
            self.price_label.setText("--")
            wait_tip = f"{self._name} ({self._code})\n等待行情数据…"
            self.left_box.setToolTip(wait_tip)
            self.quote_box.setToolTip(wait_tip)
            return

        dec = 3 if (q.decimal >= 3 and q.price < 10) else 2
        sign = "+" if q.change > 0 else ""
        color = self._color_for_change(q.change)

        self.pct_label.setText(f"{sign}{q.change_pct:.2f}%")
        if color != self._last_pct_color:
            self._last_pct_color = color
            self.pct_label.setStyleSheet(f"color: {color}; background: transparent;")

        self.price_label.setText(f"{q.price:.{dec}f}")

        avg_line = ""
        if q.avg_prices and q.avg_prices[-1] > 0:
            avg_line = f"   均价：{q.avg_prices[-1]:.{dec}f}"
        tip_lines = [
            f"{q.name} ({q.code}) [{q.market}]",
            f"现价：{q.price:.{dec}f}   涨跌：{sign}{q.change:.{dec}f} ({sign}{q.change_pct:.2f}%)",
            f"昨收：{q.pre_close:.{dec}f}{avg_line}",
        ]
        if q.high > 0 and q.low > 0:
            tip_lines.append(f"最高：{q.high:.{dec}f}   最低：{q.low:.{dec}f}")
        if q.total_amount > 0:
            amt_txt = format_amount(q.total_amount)
            vol_txt = format_volume(q.total_volume, q.market)
            tip_lines.append(f"成交额：{amt_txt}   成交量：{vol_txt}")
        if q.last_time:
            tip_lines.append(f"分时：{q.last_time}")
        summary_tip = "\n".join(tip_lines)
        # 静态摘要放左/右信息区，中间走势图留给零延迟十字查价微标，互不遮挡
        self.left_box.setToolTip(summary_tip)
        self.quote_box.setToolTip(summary_tip)

    def apply_mode(
        self,
        minimal_mode: bool,
        red_up: bool,
        full_day_scale: bool,
        stealth_dimmed: bool = False,
        show_vwap: bool | None = None,
        soft_amplitude_scale: bool | None = None,
    ) -> None:
        self._minimal_mode = minimal_mode
        self._red_up = red_up
        self._full_day_scale = full_day_scale
        self._stealth_dimmed = stealth_dimmed
        if show_vwap is not None:
            self._show_vwap = show_vwap
        if soft_amplitude_scale is not None:
            self._soft_amplitude_scale = soft_amplitude_scale
        self.quote_box.setVisible(not minimal_mode)
        self._apply_row_stylesheet(dragging=self._is_dragging)
        self._apply_badge_style()
        self.sparkline.set_style_options(
            red_up=red_up,
            full_day_scale=full_day_scale,
            stealth_dimmed=stealth_dimmed,
            show_vwap=self._show_vwap,
            soft_amplitude_scale=self._soft_amplitude_scale,
        )
        self._refresh_quote_labels()

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            """
            QMenu {
                background-color: #141416;
                color: #E5E5E7;
                border: 1px solid #2A2A2E;
                border-radius: 8px;
                padding: 4px;
                font-family: 'Microsoft YaHei UI';
                font-size: 12px;
            }
            QMenu::item {
                padding: 5px 16px;
                border-radius: 5px;
            }
            QMenu::item:selected {
                background-color: #242428;
            }
            QMenu::separator {
                height: 1px;
                background: rgba(255, 255, 255, 0.08);
                margin: 4px 8px;
            }
            """
        )

        act_pin = QAction("置顶此股票", menu)
        act_up = QAction("上移一位", menu)
        act_down = QAction("下移一位", menu)
        act_remove = QAction(f"删除 {self._name}", menu)

        act_pin.triggered.connect(lambda: self.pin_top_requested.emit(self.secid))
        act_up.triggered.connect(lambda: self.move_up_requested.emit(self.secid))
        act_down.triggered.connect(lambda: self.move_down_requested.emit(self.secid))
        act_remove.triggered.connect(lambda: self.remove_requested.emit(self.secid))

        menu.addAction(act_pin)
        menu.addAction(act_up)
        menu.addAction(act_down)

        if callable(self._groups_provider):
            other_groups = self._groups_provider()
            if other_groups:
                mv_menu = QMenu("移动到分组", menu)
                mv_menu.setStyleSheet(menu.styleSheet())
                for gid, gname in other_groups:
                    act_mv = QAction(gname, mv_menu)
                    act_mv.triggered.connect(
                        lambda checked=False, target_gid=gid: self.move_to_group_requested.emit(self.secid, target_gid)
                    )
                    mv_menu.addAction(act_mv)
                menu.addMenu(mv_menu)

        menu.addSeparator()
        menu.addAction(act_remove)
        menu.exec(self.mapToGlobal(pos))
        menu.deleteLater()
        win = self.window()
        if hasattr(win, "_sync_hover_and_edge_after_popup"):
            win._sync_hover_and_edge_after_popup()
