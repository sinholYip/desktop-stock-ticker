from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from market_api import SearchResult, get_cached_board_secid, resolve_board_secid, search_stocks
from win11_theme import (
    FONT_UI_FAMILY,
    FONT_UI_PRIMARY,
    FONT_UI_SMALL_FAMILY,
    FluentTheme,
    apply_win11_backdrop,
    build_fluent_theme,
    clear_backdrop_background,
    fluent_input_qss,
    is_win11_or_newer,
    make_ui_font,
    prepare_backdrop_widget,
    scrollbar_qss,
)


class _FluentSearchItemDelegate(QStyledItemDelegate):
    """WinUI 3 ListViewItem 风格绘制器：独立区分 Hover、Selected（左侧 3px 系统强调色竖条）、键盘 Focus 与「已添加」标记。"""

    def __init__(self, theme: FluentTheme, parent=None) -> None:
        super().__init__(parent)
        self._theme = theme

    def set_theme(self, theme: FluentTheme) -> None:
        self._theme = theme

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(option.rect.width(), 38)

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        t = self._theme
        rect = QRectF(option.rect).adjusted(2, 1, -2, -1)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        focused = bool(option.state & QStyle.State_HasFocus)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        # 1. 中性半透明磁贴底（保留底层毛玻璃透色）
        if selected:
            bg = QColor(255, 255, 255, 26 if hovered else 20) if t.is_dark else QColor(0, 0, 0, 20 if hovered else 14)
            painter.setPen(Qt.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 4.0, 4.0)
            # WinUI 3 标志性左侧 3px × 16px 系统强调色圆角竖条
            pill_h = min(16.0, rect.height() - 10.0)
            pill_y = rect.center().y() - pill_h / 2.0
            painter.setBrush(QColor(t.accent_indicator_hex))
            painter.drawRoundedRect(QRectF(rect.left() + 1.5, pill_y, 3.0, pill_h), 1.5, 1.5)
        elif hovered:
            bg = QColor(255, 255, 255, 16) if t.is_dark else QColor(0, 0, 0, 10)
            painter.setPen(Qt.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 4.0, 4.0)

        # 2. 独立键盘焦点轮廓（不与 selected 混淆）
        if focused:
            painter.setPen(QPen(QColor(255, 255, 255, 150) if t.is_dark else QColor(0, 0, 0, 150), 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 4.0, 4.0)

        # 3. 文本 + 右侧独立「已添加」强调色标记（Win11 Body 14px + Caption Strong 12px）
        raw_text = str(index.data(Qt.DisplayRole) or "")
        added = bool(index.data(Qt.UserRole + 1))
        font = make_ui_font(14)
        fm = QFontMetrics(font)

        right_pad = 10.0
        if added:
            badge_font = make_ui_font(12, QFont.DemiBold)
            bfm = QFontMetrics(badge_font)
            badge_txt = "✓ 已添加"
            bw = bfm.horizontalAdvance(badge_txt) + 6
            badge_rect = QRectF(rect.right() - bw - 6, rect.top(), bw, rect.height())
            painter.setFont(badge_font)
            painter.setPen(QColor(t.accent_text_primary))
            painter.drawText(badge_rect, Qt.AlignRight | Qt.AlignVCenter, badge_txt)
            right_pad = bw + 14.0

        painter.setFont(font)
        text_rect = QRectF(rect.left() + 11.0, rect.top(), max(20.0, rect.width() - 11.0 - right_pad), rect.height())
        elided = fm.elidedText(raw_text, Qt.ElideRight, int(text_rect.width()))
        painter.setPen(QColor(255, 255, 255, 240) if t.is_dark else QColor(0, 0, 0, 228))
        painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, elided)
        painter.restore()


class _BoardResolveWorker(QThread):
    resolved = Signal(str, dict)  # (original_secid, resolved_stock_info)

    def __init__(self, orig_secid: str, stock_info: dict, parent=None) -> None:
        super().__init__(parent)
        self._orig_secid = orig_secid
        self._info = dict(stock_info)

    def run(self) -> None:
        real_secid = resolve_board_secid(self._info["secid"])
        self._info["secid"] = real_secid
        if "." in real_secid:
            self._info["code"] = real_secid.split(".", 1)[1]
        self.resolved.emit(self._orig_secid, self._info)


class _SearchWorker(QThread):
    finished_with_results = Signal(int, list)

    def __init__(self, req_id: int, keyword: str, parent=None) -> None:
        super().__init__(parent)
        self._req_id = req_id
        self._keyword = keyword

    def run(self) -> None:
        results = search_stocks(self._keyword, limit=15)
        self.finished_with_results.emit(self._req_id, results)


_ORPHAN_SEARCH_WORKERS: set[QThread] = set()


class SearchStockDialog(QDialog):
    """A股 / 港股 / 美股 统一搜索添加/管理弹窗"""

    stock_added = Signal(dict)
    stock_removed = Signal(str)

    def __init__(
        self,
        existing_secids: set[str],
        existing_board_names: dict[str, str] | None = None,
        group_name: str = "",
        theme: FluentTheme | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
        self._uses_dwm: bool = is_win11_or_newer()
        self._backdrop_active: bool = False
        self._existing = set(existing_secids)
        self._board_name_to_secid: dict[str, str] = dict(existing_board_names or {})
        self._gn_to_real_secid: dict[str, str] = {}
        self._pending_gn: set[str] = set()
        self._group_name = group_name.strip()
        self._req_seq = 0
        self._closing = False
        self._active_workers: set[QThread] = set()
        self._drag_pos: QPoint | None = None

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog | Qt.WindowStaysOnTopHint)
        if self._uses_dwm:
            prepare_backdrop_widget(self)
        else:
            self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(344, 420)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(260)
        self._debounce.timeout.connect(self._trigger_search)

        self._build_ui()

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

    def _sync_card_style(self) -> None:
        t = self._theme
        if self._uses_dwm and self._backdrop_active:
            self._card.setStyleSheet("QFrame#SearchCard { background: transparent; border: none; }")
        else:
            self._card.setStyleSheet(
                f"""
                QFrame#SearchCard {{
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
        self._title_label.setStyleSheet(f"color: {t.text_primary}; background: transparent;")
        self._title_label.setFont(make_ui_font(18, QFont.DemiBold))
        self._close_btn.setStyleSheet(
            f"""
            QPushButton {{
                color: {t.text_secondary}; background: transparent; border: none;
                font-family: {FONT_UI_SMALL_FAMILY}; font-size: 12px; border-radius: 4px;
            }}
            QPushButton:hover {{
                color: #FFFFFF; background: {t.danger_hover_bg};
            }}
            QPushButton:pressed {{
                color: #FFFFFF; background: #B3261E;
            }}
            """
        )
        self.input_edit.setStyleSheet(fluent_input_qss(t, font_px=14, pill=True, height_px=36))
        self.status_label.setStyleSheet(
            f"color: {t.text_secondary}; font-size: 12px; font-family: {FONT_UI_SMALL_FAMILY}; background: transparent;"
        )
        self._delegate.set_theme(t)
        self.list_widget.setStyleSheet(
            f"""
            QListWidget {{
                background-color: {t.layer_bg};
                border: 1px solid {t.layer_border};
                border-radius: 8px;
                padding: 4px;
                outline: none;
                color: {t.text_primary};
                font-family: {FONT_UI_FAMILY};
                font-size: 14px;
            }}
            {scrollbar_qss(t, width=4)}
            """
        )
        self.list_widget.viewport().update()
        self.repaint()

    def _build_ui(self) -> None:
        t = self._theme
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0) if self._uses_dwm else outer.setContentsMargins(6, 6, 6, 6)

        card = QFrame(self)
        card.setObjectName("SearchCard")
        self._card = card
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # 顶栏
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        title_txt = (
            f"添加自选 →「{self._group_name}」"
            if self._group_name
            else "添加自选（板块 / A股 / 港股 / 美股）"
        )
        title = QLabel(title_txt, card)
        title.setFont(make_ui_font(18, QFont.DemiBold))
        self._title_label = title

        close_btn = QPushButton("✕", card)
        close_btn.setFixedSize(32, 28)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.close)
        self._close_btn = close_btn

        header.addWidget(title)
        header.addStretch()
        header.addWidget(close_btn)
        layout.addLayout(header)

        # Windows 11 搜索栏全胶囊圆角输入框（匹配 Win11 搜索面板）
        self.input_edit = QLineEdit(card)
        self.input_edit.setPlaceholderText("搜名称/代码/首字母：kc50 / 588710 / bdt / 茅台 / NVDA")
        self.input_edit.setClearButtonEnabled(True)
        self.input_edit.setFixedHeight(36)
        self.input_edit.textChanged.connect(self._on_text_changed)
        self.input_edit.returnPressed.connect(self._on_return_pressed)
        layout.addWidget(self.input_edit)

        # 状态提示
        self.status_label = QLabel("", card)
        self.status_label.setMinimumHeight(18)
        layout.addWidget(self.status_label)
        self._default_status_text = "可搜板块 / A股 / ETF / 指数 / 港股 / 美股"

        # 搜索结果列表（WinUI 3 8px 柔和层面板 + 自定义 Delegate）
        self.list_widget = QListWidget(card)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_widget.setTextElideMode(Qt.ElideRight)
        self.list_widget.setSpacing(1)
        self.list_widget.setMouseTracking(True)
        self._delegate = _FluentSearchItemDelegate(t, self.list_widget)
        self.list_widget.setItemDelegate(self._delegate)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self.list_widget, 1)

        self.apply_theme(t)
        self.status_label.setText(self._default_status_text)
        self.input_edit.setFocus()

    def _on_text_changed(self, text: str) -> None:
        if not text.strip():
            self._debounce.stop()
            self._req_seq += 1
            self.list_widget.clear()
            self.status_label.setText(self._default_status_text)
            return
        self.status_label.setText("搜索中…")
        self._debounce.start()

    def _track_worker(self, worker: QThread) -> None:
        active_workers = self._active_workers
        active_workers.add(worker)

        def _cleanup(w: QThread = worker) -> None:
            # 只持有集合，不持有弹窗本身：弹窗关闭销毁后，仍在运行的搜索线程仍可安全完成清理。
            active_workers.discard(w)
            _ORPHAN_SEARCH_WORKERS.discard(w)
            w.deleteLater()

        worker.finished.connect(_cleanup)

    def _trigger_search(self) -> None:
        if self._closing:
            return
        kw = self.input_edit.text().strip()
        if not kw:
            return
        self._req_seq += 1
        req_id = self._req_seq
        worker = _SearchWorker(req_id, kw)
        worker.finished_with_results.connect(self._on_search_finished)
        self._track_worker(worker)
        worker.start()

    def _find_existing_secid(self, res: SearchResult) -> str | None:
        """定位该搜索结果在当前分组中对应的真实 secid（兼容概念板块 ths_gn -> ths.88xxxx 映射）。"""
        if res.secid in self._existing:
            return res.secid
        mapped = self._gn_to_real_secid.get(res.secid) or get_cached_board_secid(res.secid)
        if mapped in self._existing:
            return mapped
        if res.market == "板":
            by_name = self._board_name_to_secid.get(res.name)
            if by_name and by_name in self._existing:
                return by_name
        return None

    def _on_search_finished(self, req_id: int, results: list[SearchResult]) -> None:
        if self._closing or req_id != self._req_seq or not self.input_edit.text().strip():
            return
        self.list_widget.clear()
        if not results:
            self.status_label.setText("未找到相关标的，请尝试其他名称或代码")
            return
        self.status_label.setText(f"找到 {len(results)} 个结果（点击添加 / 再次点击移除）")
        for res in results:
            added = self._find_existing_secid(res) is not None or res.secid in self._pending_gn
            text = f"[{res.market}] {res.name}  ({res.code})  ·  {res.type_name}"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, res)
            item.setData(Qt.UserRole + 1, added)
            self.list_widget.addItem(item)

    def _on_return_pressed(self) -> None:
        if self.list_widget.count() > 0:
            first_item = self.list_widget.item(0)
            if first_item is not None:
                self._on_item_clicked(first_item)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        res: SearchResult | None = item.data(Qt.UserRole)
        if not res:
            return
        if res.secid in self._pending_gn:
            return
        existing_sid = self._find_existing_secid(res)
        if existing_sid is not None:
            self._existing.discard(existing_sid)
            self._existing.discard(res.secid)
            if res.market == "板" and self._board_name_to_secid.get(res.name) == existing_sid:
                self._board_name_to_secid.pop(res.name, None)
            item.setData(Qt.UserRole + 1, False)
            self.status_label.setText(f"已从自选移除「{res.name}」")
            self.stock_removed.emit(existing_sid)
            return

        item.setData(Qt.UserRole + 1, True)
        info = {
            "secid": res.secid,
            "name": res.name,
            "code": res.code,
            "market": res.market,
        }
        if res.secid.startswith("ths_gn."):
            cached_real = get_cached_board_secid(res.secid)
            if cached_real != res.secid:
                info["secid"] = cached_real
                info["code"] = cached_real.split(".", 1)[1]
                self._gn_to_real_secid[res.secid] = cached_real
                self._existing.add(cached_real)
                self._board_name_to_secid[res.name] = cached_real
                self.status_label.setText(f"已添加板块「{res.name}」")
                self.stock_added.emit(info)
                return
            self._pending_gn.add(res.secid)
            self.status_label.setText(f"正在接入概念板块「{res.name}」分时…")
            resolver = _BoardResolveWorker(res.secid, info)
            resolver.resolved.connect(self._on_board_resolved)
            self._track_worker(resolver)
            resolver.start()
        else:
            self._existing.add(res.secid)
            if res.market == "板":
                self._board_name_to_secid[res.name] = res.secid
            self.status_label.setText(f"已添加「{res.name}」")
            self.stock_added.emit(info)

    def _shutdown_pending(self) -> None:
        """关闭或 Esc/reject 取消弹窗时停止防抖定时器，仅断开业务信号、保留 finished 清理链避免线程泄漏。"""
        self._closing = True
        self._debounce.stop()
        self._req_seq += 1
        for worker in list(self._active_workers):
            for sig_name in ("finished_with_results", "resolved"):
                sig = getattr(worker, sig_name, None)
                if sig is not None:
                    try:
                        sig.disconnect()
                    except Exception:
                        pass
            if worker.isRunning():
                _ORPHAN_SEARCH_WORKERS.add(worker)
            self._active_workers.discard(worker)

    def done(self, result: int) -> None:
        self._shutdown_pending()
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._shutdown_pending()
        super().closeEvent(event)

    def _on_board_resolved(self, orig_secid: str, info: dict) -> None:
        if self._closing:
            return
        self._pending_gn.discard(orig_secid)
        real_sid = info["secid"]
        self._gn_to_real_secid[orig_secid] = real_sid
        if real_sid in self._existing:
            self.status_label.setText(f"板块「{info['name']}」已在自选中")
            return
        self._existing.add(real_sid)
        self._board_name_to_secid[info["name"]] = real_sid
        self.status_label.setText(f"已添加板块「{info['name']}」")
        self.stock_added.emit(info)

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
