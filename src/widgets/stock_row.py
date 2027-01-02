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
from win11_theme import (
    FONT_MONO_FAMILY,
    FONT_UI_FAMILY,
    FONT_UI_PRIMARY,
    FONT_UI_SMALL_SEMIBOLD_FAMILY,
    FluentTheme,
    build_fluent_theme,
    make_metric_font,
    make_ui_font,
    style_win11_menu,
)


class _AnomalySweepOverlay(QWidget):
    """异动扫光覆盖层：无焦点、鼠标穿透，仅在触发异动时显示，静止零开销"""

    def __init__(self, parent: QWidget, theme: FluentTheme | None = None) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
        self._progress: float = 0.0
        self._is_red: bool = True
        self._base_color: QColor = QColor(self._theme.sweep_red)
        self._bright_color: QColor = QColor(self._theme.sweep_red_bright)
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

    def apply_theme(self, theme: FluentTheme) -> None:
        self._theme = theme
        self._sync_colors()

    def _sync_colors(self) -> None:
        if self._is_red:
            self._base_color = QColor(self._theme.sweep_red)
            self._bright_color = QColor(self._theme.sweep_red_bright)
        else:
            self._base_color = QColor(self._theme.sweep_green)
            self._bright_color = QColor(self._theme.sweep_green_bright)

    def start(self, is_red: bool) -> None:
        self._is_red = is_red
        self._sync_colors()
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
        clip.addRoundedRect(rect, 4.0, 4.0)

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setClipPath(clip)

        a_scale = self._theme.sweep_alpha_scale
        # 1. 全行饱满底色泛光（余光也能秒定位红/绿异动标的）
        wash = QColor(self._base_color)
        wash.setAlpha(int(round(74 * env * a_scale)))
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
        c_mid.setAlpha(int(round(108 * beam_fade * a_scale)))
        c_core = QColor(self._bright_color)
        c_core.setAlpha(int(round(170 * beam_fade * a_scale)))
        grad.setColorAt(0.00, c_edge)
        grad.setColorAt(0.24, c_mid)
        grad.setColorAt(0.46, c_core)
        grad.setColorAt(0.50, c_core)
        grad.setColorAt(0.54, c_core)
        grad.setColorAt(0.76, c_mid)
        grad.setColorAt(1.00, c_edge)
        p.fillRect(rect, grad)

        # 3. 醒目红/绿描边强化视觉边界
        p.setClipping(False)
        border = QColor(self._base_color)
        border.setAlpha(int(round(215 * env * a_scale)))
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
        theme: FluentTheme | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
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
        self._avail_name_w = 48
        self._row_height = 26
        self._badge_font_px = 9
        self._delete_font_px = 10
        self._last_scale_key: tuple[int, int, bool, int, int] | None = None
        self._last_badge_style_key: tuple[int, bool, str, bool, str] | None = None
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
        left_layout.setSpacing(4)

        self.badge_label = QLabel(self._market, self.left_box)
        self.badge_label.setObjectName("MarketBadge")
        self.badge_label.setAlignment(Qt.AlignCenter)
        self.badge_label.setFixedSize(15, 15)
        self._apply_badge_style(font_px=9)

        self.name_label = QLabel(self._name, self.left_box)
        self.name_label.setObjectName("StockName")
        self.name_label.setFont(make_ui_font(11))
        self.name_label.setStyleSheet(f"QLabel#StockName {{ color: {self._theme.text_primary}; background: transparent; }}")

        left_layout.addWidget(self.badge_label, 0, Qt.AlignVCenter)
        left_layout.addWidget(self.name_label, 1, Qt.AlignVCenter)

        # 中间主角：分时走势缩略图（自适应拉伸）
        self.sparkline = SparklineWidget(self, series_mode="price", theme=self._theme)

        # 右侧：涨跌幅 & 现价（纯图模式下隐藏）
        self.quote_box = QWidget(self)
        self.quote_box.setFixedWidth(52)
        quote_layout = QVBoxLayout(self.quote_box)
        quote_layout.setContentsMargins(0, 0, 0, 0)
        quote_layout.setSpacing(0)

        self.pct_label = QLabel("--", self.quote_box)
        self.pct_label.setObjectName("StockPct")
        self.pct_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.pct_label.setFont(make_metric_font(12, QFont.DemiBold))
        self.pct_label.setStyleSheet(f"QLabel#StockPct {{ color: {self._theme.market_flat}; background: transparent; }}")

        self.price_label = QLabel("--", self.quote_box)
        self.price_label.setObjectName("StockPrice")
        self.price_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.price_label.setFont(make_metric_font(11))
        self.price_label.setStyleSheet(f"QLabel#StockPrice {{ color: {self._theme.text_secondary}; background: transparent; }}")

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

        self._sweep_overlay = _AnomalySweepOverlay(self, theme=self._theme)
        self._apply_row_stylesheet(dragging=False)

    def apply_theme(self, theme: FluentTheme) -> None:
        self._theme = theme
        self._last_badge_style_key = None
        self._last_pct_color = ""
        self._apply_row_stylesheet(dragging=self._is_dragging)
        self._apply_badge_style()
        self._apply_delete_btn_style(font_px=self._delete_font_px)
        self.price_label.setStyleSheet(f"QLabel#StockPrice {{ color: {theme.text_secondary}; background: transparent; }}")
        self.sparkline.set_theme(theme)
        self._sweep_overlay.apply_theme(theme)
        self._refresh_quote_labels()

    def _apply_delete_btn_style(self, font_px: int = 10) -> None:
        self._delete_font_px = font_px
        t = self._theme
        self.btn_delete.setStyleSheet(
            f"""
            QPushButton {{
                color: {t.delete_fg};
                background-color: {t.delete_bg};
                border: 1px solid {t.delete_border};
                border-radius: 4px;
                font-family: {FONT_UI_SMALL_SEMIBOLD_FAMILY};
                font-size: {font_px}px;
                font-weight: 600;
                padding-bottom: 1px;
            }}
            QPushButton:hover {{
                color: #FFFFFF;
                background-color: {t.danger_hover_bg};
                border-color: {t.danger_hover_bg};
            }}
            """
        )

    def _apply_row_stylesheet(self, dragging: bool = False) -> None:
        t = self._theme
        if dragging:
            self.setStyleSheet(
                f"""
                QWidget#StockRow {{
                    background-color: {t.row_drag_bg};
                    border: 1px solid {t.row_drag_border};
                    border-radius: 4px;
                }}
                """
            )
        else:
            self.setStyleSheet(
                f"""
                QWidget#StockRow {{
                    background-color: transparent;
                    border: 1px solid transparent;
                    border-radius: 4px;
                }}
                QWidget#StockRow:hover {{
                    background-color: {t.row_hover_bg};
                }}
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
        t = self._theme
        key = (px, self._stealth_dimmed, self._market, t.is_dark, t.accent_hex)
        if key == self._last_badge_style_key:
            return
        self._last_badge_style_key = key
        if self._stealth_dimmed:
            fg, border = t.badge_stealth_fg, t.badge_stealth_border
        else:
            fg, border = t.badge_fg, t.badge_border
        self.badge_label.setStyleSheet(
            f"QLabel#MarketBadge {{ color: {fg}; background-color: {t.badge_bg}; "
            f"border: 1px solid {border}; border-radius: 4px; padding: 0px; "
            f"font-size: {px}px; font-weight: 600; font-family: {FONT_UI_SMALL_SEMIBOLD_FAMILY}; }}"
        )
        if hasattr(self, "name_label"):
            self.name_label.setStyleSheet(f"QLabel#StockName {{ color: {t.text_primary}; background: transparent; }}")

    def _compute_scale_metrics(self, row_height: int, window_width: int) -> dict:
        """统一计算行内像素级字号与尺寸，保证测量与排版 100% 一致且在 165px 极窄下依然锐利清晰。"""
        clamped_h = max(24, min(68, row_height))
        h_factor = clamped_h / (26.0 if self._minimal_mode else 30.0)
        w_factor = window_width / (205.0 if self._minimal_mode else 252.0)
        scale = max(0.85, min(1.55, min(h_factor, max(0.85, w_factor))))

        # WinUI 3 字体阶：Caption 12 / Body 14；行情数字不低于 11px，保证 1x DPI 下清晰可读
        badge_sz = max(16, min(22, int(round(17.0 * scale))))
        badge_font_px = max(10, min(12, int(round(10.5 * scale))))
        delete_font_px = max(11, min(13, int(round(11.5 * scale))))
        name_px = max(12, min(15, int(round(12.0 * scale))))
        pct_px = max(12, min(15, int(round(12.2 * scale))))
        price_px = max(11, min(13, int(round(11.0 * scale))))
        pad_x = 4 if window_width < 195 else max(6, int(round(6.0 * scale)))
        pad_y = 1 if clamped_h <= 30 else max(2, int(round(2.0 * scale)))
        spacing = 3 if window_width < 195 else (4 if window_width < 260 else 5)
        # 名称可容纳的全角字数：极简模式没有右侧报价列，应把更多宽度让给名称，避免「科创50ETF」被无故截断
        if self._minimal_mode:
            max_cjk_chars = 4 if window_width < 190 else (6 if window_width < 260 else 7)
        else:
            max_cjk_chars = 4 if window_width < 190 else (5 if window_width < 230 else (6 if window_width < 300 else 7))

        return {
            "clamped_h": clamped_h,
            "scale": scale,
            "badge_sz": badge_sz,
            "badge_font_px": badge_font_px,
            "delete_font_px": delete_font_px,
            "name_px": name_px,
            "pct_px": pct_px,
            "price_px": price_px,
            "pad_x": pad_x,
            "pad_y": pad_y,
            "spacing": spacing,
            "max_cjk_chars": max_cjk_chars,
        }

    def measure_preferred_widths(self, row_height: int, window_width: int) -> tuple[int, int]:
        """按当前像素字体和真实文本宽度计算左区（徽标+名称）与右区（涨跌幅+现价）的紧凑所需宽度。"""
        m = self._compute_scale_metrics(row_height, window_width)
        name_font = make_ui_font(m["name_px"], QFont.Normal)
        fm_name = QFontMetrics(name_font)
        # 按全角汉字视觉宽度作为上限（避免把「科创50」这种含窄数字的名称误截断为「科创5…」）
        max_name_px = fm_name.horizontalAdvance("中" * m["max_cjk_chars"])
        raw_name_px = fm_name.horizontalAdvance(self._name)
        left_w = m["badge_sz"] + 4 + min(raw_name_px, max_name_px) + 4

        pct_font = make_metric_font(m["pct_px"], QFont.DemiBold)
        price_font = make_metric_font(m["price_px"], QFont.Normal)
        fm_pct = QFontMetrics(pct_font)
        fm_price = QFontMetrics(price_font)
        pct_txt = self.pct_label.text() if self.pct_label.text() != "--" else "+8.88%"
        price_txt = self.price_label.text() if self.price_label.text() != "--" else "999.99"
        quote_w = max(
            fm_pct.horizontalAdvance(pct_txt),
            fm_price.horizontalAdvance(price_txt),
        ) + 3
        return left_w, quote_w

    def apply_scale(
        self,
        row_height: int,
        window_width: int,
        shared_left_w: int = 0,
        shared_quote_w: int = 0,
    ) -> None:
        """根据窗口当前宽高响应式调整行高、整数像素字号、徽标与名称宽度（极窄尺寸下清晰锐利且不误截断）"""
        m = self._compute_scale_metrics(row_height, window_width)
        clamped_h = m["clamped_h"]
        scale_key = (clamped_h, window_width, self._minimal_mode, shared_left_w, shared_quote_w)
        if scale_key == self._last_scale_key:
            return
        self._last_scale_key = scale_key
        self._row_height = clamped_h
        self.setFixedHeight(self._row_height)

        self._row_layout.setContentsMargins(m["pad_x"], m["pad_y"], m["pad_x"], m["pad_y"])
        self._row_layout.setSpacing(m["spacing"])

        badge_sz = m["badge_sz"]
        self.badge_label.setFixedSize(badge_sz, badge_sz)
        self.btn_delete.setFixedSize(badge_sz, badge_sz)
        self._apply_badge_style(font_px=m["badge_font_px"])
        self._apply_delete_btn_style(font_px=m["delete_font_px"])

        name_font = make_ui_font(m["name_px"], QFont.Normal)
        self.name_label.setFont(name_font)
        self._max_name_chars = m["max_cjk_chars"]

        pct_font = make_metric_font(m["pct_px"], QFont.DemiBold)
        self.pct_label.setFont(pct_font)

        price_font = make_metric_font(m["price_px"], QFont.Normal)
        self.price_label.setFont(price_font)
        self.price_label.setVisible(self._row_height >= 26)

        pref_left, pref_quote = self.measure_preferred_widths(self._row_height, window_width)
        # 按窗口可用内容宽度精确约束左/中/右三区，保证 165px 极窄完整模式下也绝不裁切右侧涨跌幅/现价
        # 24 = 卡片左右外边距(16) + 列表边框(2) + rows_layout左右内边距(6)
        inner_row_w = max(84, window_width - 24 - m["pad_x"] * 2 - m["spacing"] * (1 if self._minimal_mode else 2))
        min_spark = 18 if (not self._minimal_mode and window_width < 195) else (20 if window_width < 210 else 44)

        if self._minimal_mode:
            quote_w = 40
            self.quote_box.setFixedWidth(quote_w)
            # 极简模式无右侧报价列，名称区可占用略多宽度（最多 56%），避免 6~8 字名称在默认宽度下被截断
            max_left = min(int(window_width * 0.56), max(46, inner_row_w - min_spark))
            min_left = 46 if window_width < 195 else 52
            raw_left = shared_left_w if shared_left_w > 0 else pref_left
            left_w = max(min_left, min(raw_left, max_left))
        else:
            raw_quote = shared_quote_w if shared_quote_w > 0 else pref_quote
            max_quote = max(46, int(window_width * (0.34 if window_width < 195 else 0.31)))
            quote_w = max(40, min(raw_quote, max_quote))
            min_left = 42 if window_width < 195 else (46 if window_width < 205 else 52)
            max_left_by_budget = max(min_left, inner_row_w - quote_w - min_spark)
            if quote_w + min_left + min_spark > inner_row_w:
                quote_w = max(40, inner_row_w - min_left - min_spark)
                max_left_by_budget = min_left
            self.quote_box.setFixedWidth(quote_w)

            max_left = min(int(window_width * 0.39), max_left_by_budget)
            raw_left = shared_left_w if shared_left_w > 0 else pref_left
            left_w = max(min_left, min(raw_left, max_left))
        self.left_box.setFixedWidth(left_w)
        self._avail_name_w = max(16, left_w - badge_sz - 4)
        self.sparkline.setMinimumWidth(min_spark)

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
        if not text:
            return ""
        fm = QFontMetrics(self.name_label.font())
        max_w = max(20, self._avail_name_w)
        if fm.horizontalAdvance(text) <= max_w:
            return text
        return fm.elidedText(text, Qt.ElideRight, max_w)

    def _color_for_change(self, change: float) -> str:
        t = self._theme
        if abs(change) < 1e-9:
            return t.market_flat
        if self._stealth_dimmed:
            return t.stealth_up if change > 0 else t.stealth_down
        is_up = change > 0
        if self._red_up:
            return t.market_red if is_up else t.market_green
        return t.market_green if is_up else t.market_red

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
            if self._last_pct_color != self._theme.market_flat:
                self._last_pct_color = self._theme.market_flat
                self.pct_label.setStyleSheet(
                    f"QLabel#StockPct {{ color: {self._theme.market_flat}; background: transparent; }}"
                )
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
            self.pct_label.setStyleSheet(f"QLabel#StockPct {{ color: {color}; background: transparent; }}")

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
        style_win11_menu(menu, self._theme)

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
                style_win11_menu(mv_menu, self._theme)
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
