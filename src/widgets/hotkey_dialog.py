from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from config import DEFAULT_HOTKEYS
from widgets.hotkey import format_qt_key_event
from win11_theme import (
    FONT_UI_FAMILY,
    FONT_UI_PRIMARY,
    FONT_UI_SEMIBOLD_FAMILY,
    FONT_UI_SMALL_FAMILY,
    FluentTheme,
    apply_win11_backdrop,
    build_fluent_theme,
    clear_backdrop_background,
    fluent_primary_btn_qss,
    fluent_secondary_btn_qss,
    is_win11_or_newer,
    make_ui_font,
    prepare_backdrop_widget,
)

HOTKEY_ITEMS: list[tuple[str, str]] = [
    ("toggle_visibility", "隐藏 / 显示（老板键）"),
    ("toggle_click_through", "开关 / 解除鼠标穿透"),
    ("toggle_minimal", "切换纯图极简模式"),
    ("toggle_pin", "切换强制置顶 (Pin)"),
]


class HotkeyCaptureEdit(QLineEdit):
    """点击后直接按键盘组合键录制快捷键的极简输入框"""

    shortcut_changed = Signal(str)

    def __init__(
        self,
        shortcut: str = "",
        theme: FluentTheme | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
        self._shortcut = shortcut.strip()
        self._recording = False
        self.setReadOnly(True)
        self.setAlignment(Qt.AlignCenter)
        self.setFixedHeight(32)
        self.setFixedWidth(140)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self._refresh_display()

    def shortcut(self) -> str:
        return self._shortcut

    def set_shortcut(self, value: str) -> None:
        self._shortcut = value.strip()
        self._recording = False
        self._refresh_display()

    def apply_theme(self, theme: FluentTheme) -> None:
        self._theme = theme
        self._refresh_display()

    def _refresh_display(self) -> None:
        t = self._theme
        if self._recording:
            self.setText("请按下组合键…")
            self.setStyleSheet(
                f"""
                QLineEdit {{
                    background-color: {t.input_focus_bg};
                    border: 1px solid {t.input_border};
                    border-bottom: 2px solid {t.accent_indicator_hex};
                    border-radius: 4px;
                    color: {t.text_primary};
                    font-family: {FONT_UI_SEMIBOLD_FAMILY};
                    font-size: 13px;
                    font-weight: 600;
                }}
                """
            )
        elif self._shortcut:
            self.setText(self._shortcut)
            self.setStyleSheet(
                f"""
                QLineEdit {{
                    background-color: {t.input_bg};
                    border: 1px solid {t.input_border};
                    border-bottom: 1px solid {t.input_bottom_border};
                    border-radius: 4px;
                    color: {t.text_primary};
                    font-family: {FONT_UI_SEMIBOLD_FAMILY};
                    font-size: 13px;
                    font-weight: 600;
                }}
                QLineEdit:hover {{
                    background-color: {t.control_hover};
                }}
                """
            )
        else:
            self.setText("未设置")
            self.setStyleSheet(
                f"""
                QLineEdit {{
                    background-color: {t.input_bg};
                    border: 1px solid {t.input_border};
                    border-bottom: 1px solid {t.input_bottom_border};
                    border-radius: 4px;
                    color: {t.text_tertiary};
                    font-family: {FONT_UI_FAMILY};
                    font-size: 13px;
                }}
                QLineEdit:hover {{
                    background-color: {t.control_hover};
                    color: {t.text_secondary};
                }}
                """
            )

    def focusInEvent(self, event) -> None:  # noqa: N802
        self._recording = True
        self._refresh_display()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        self._recording = False
        self._refresh_display()
        super().focusOutEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        if key == Qt.Key_Escape:
            self._recording = False
            self.clearFocus()
            self._refresh_display()
            event.accept()
            return
        if key in (Qt.Key_Backspace, Qt.Key_Delete) and event.modifiers() == Qt.NoModifier:
            self._shortcut = ""
            self._recording = False
            self.clearFocus()
            self._refresh_display()
            self.shortcut_changed.emit("")
            event.accept()
            return

        formatted = format_qt_key_event(key, event.modifiers())
        if formatted:
            self._shortcut = formatted
            self._recording = False
            self.clearFocus()
            self._refresh_display()
            self.shortcut_changed.emit(formatted)
        event.accept()


class HotkeySettingsDialog(QDialog):
    """Windows 11 原生 Fluent 风格全局快捷键设置弹窗"""

    def __init__(
        self,
        current_hotkeys: dict[str, str],
        apply_callback,
        theme: FluentTheme | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme: FluentTheme = theme or build_fluent_theme("system")
        self._uses_dwm: bool = is_win11_or_newer()
        self._backdrop_active: bool = False
        self._apply_callback = apply_callback
        self._editors: dict[str, HotkeyCaptureEdit] = {}
        self._row_labels: list[QLabel] = []
        self._clear_buttons: list[QPushButton] = []
        self._drag_pos: QPoint | None = None

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog | Qt.WindowStaysOnTopHint)
        if self._uses_dwm:
            prepare_backdrop_widget(self)
        else:
            self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(420)

        self._build_ui(current_hotkeys)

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
            self._card.setStyleSheet("QFrame#HotkeyCard { background: transparent; border: none; }")
        else:
            self._card.setStyleSheet(
                f"""
                QFrame#HotkeyCard {{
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
        self._hint_label.setStyleSheet(
            f"color: {t.text_secondary}; font-size: 12px; font-family: {FONT_UI_SMALL_FAMILY}; background: transparent;"
        )
        self._rows_frame.setObjectName("HotkeyRowsFrame")
        self._rows_frame.setStyleSheet(
            f"""
            QFrame#HotkeyRowsFrame {{
                background-color: {t.layer_bg};
                border: 1px solid {t.layer_border};
                border-radius: 8px;
            }}
            """
        )
        for lbl in self._row_labels:
            lbl.setStyleSheet(f"color: {t.text_primary}; background: transparent; border: none;")
        for ed in self._editors.values():
            ed.apply_theme(t)
        clear_qss = (
            f"QPushButton {{ color: {t.text_tertiary}; background: transparent; border: none; "
            f"font-family: {FONT_UI_SMALL_FAMILY}; font-size: 12px; border-radius: 4px; }}"
            f"QPushButton:hover {{ color: {t.text_primary}; background: {t.tile_hover_bg}; }}"
            f"QPushButton:pressed {{ color: {t.text_primary}; background: {t.tile_pressed_bg}; }}"
        )
        for cb in self._clear_buttons:
            cb.setStyleSheet(clear_qss)
        self.status_label.setStyleSheet(
            f"color: {t.error_text_hex}; font-size: 12px; font-family: {FONT_UI_SMALL_FAMILY}; background: transparent;"
        )
        sec_qss = fluent_secondary_btn_qss(t, height_px=32, font_px=14)
        self._btn_reset.setStyleSheet(sec_qss)
        self._btn_cancel.setStyleSheet(sec_qss)
        self._btn_save.setStyleSheet(fluent_primary_btn_qss(t, height_px=32, font_px=14))
        self.repaint()

    def _build_ui(self, current_hotkeys: dict[str, str]) -> None:
        t = self._theme
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0) if self._uses_dwm else outer.setContentsMargins(6, 6, 6, 6)

        card = QFrame(self)
        card.setObjectName("HotkeyCard")
        self._card = card
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # 顶栏
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        title = QLabel("全局快捷键设置", card)
        title.setFont(make_ui_font(18, QFont.DemiBold))
        self._title_label = title

        close_btn = QPushButton("✕", card)
        close_btn.setFixedSize(32, 28)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.reject)
        self._close_btn = close_btn

        header.addWidget(title)
        header.addStretch()
        header.addWidget(close_btn)
        layout.addLayout(header)

        hint = QLabel("点击输入框后直接按下组合键（含 Ctrl/Alt/Shift 或单按 F1–F12）", card)
        hint.setMinimumHeight(18)
        hint.setWordWrap(True)
        self._hint_label = hint
        layout.addWidget(hint)

        # 快捷键录入行容器
        rows_frame = QFrame(card)
        self._rows_frame = rows_frame
        rows_layout = QVBoxLayout(rows_frame)
        rows_layout.setContentsMargins(12, 8, 8, 8)
        rows_layout.setSpacing(8)

        for key_id, label_text in HOTKEY_ITEMS:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)

            lbl = QLabel(label_text, rows_frame)
            lbl.setFont(make_ui_font(14))
            self._row_labels.append(lbl)

            editor = HotkeyCaptureEdit(current_hotkeys.get(key_id, ""), theme=t, parent=rows_frame)
            editor.shortcut_changed.connect(self._clear_status)
            self._editors[key_id] = editor

            clear_btn = QPushButton("✕", rows_frame)
            clear_btn.setFixedSize(28, 28)
            clear_btn.setToolTip("清空此快捷键")
            clear_btn.setCursor(Qt.PointingHandCursor)
            clear_btn.clicked.connect(lambda checked=False, ed=editor: self._clear_editor(ed))
            self._clear_buttons.append(clear_btn)

            row.addWidget(lbl, 1)
            row.addWidget(editor)
            row.addWidget(clear_btn)
            rows_layout.addLayout(row)

        layout.addWidget(rows_frame)

        # 状态/冲突提示（使用 WinUI 3 SystemFillColorCritical）
        self.status_label = QLabel("", card)
        self.status_label.setWordWrap(True)
        self.status_label.hide()
        layout.addWidget(self.status_label)

        # 底部操作栏
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(8)

        btn_reset = QPushButton("恢复默认", card)
        btn_reset.setFixedHeight(32)
        btn_reset.setCursor(Qt.PointingHandCursor)
        btn_reset.clicked.connect(self._reset_defaults)
        self._btn_reset = btn_reset

        btn_cancel = QPushButton("取消", card)
        btn_cancel.setFixedHeight(32)
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        self._btn_cancel = btn_cancel

        btn_save = QPushButton("保存生效", card)
        btn_save.setFixedHeight(32)
        btn_save.setCursor(Qt.PointingHandCursor)
        btn_save.clicked.connect(self._on_save)
        self._btn_save = btn_save

        footer.addWidget(btn_reset)
        footer.addStretch()
        footer.addWidget(btn_cancel)
        footer.addWidget(btn_save)
        layout.addLayout(footer)
        self.apply_theme(t)

    def _clear_status(self, *_args) -> None:
        self.status_label.hide()

    def _clear_editor(self, editor: HotkeyCaptureEdit) -> None:
        editor.set_shortcut("")
        self._clear_status()

    def _reset_defaults(self) -> None:
        for key_id, editor in self._editors.items():
            editor.set_shortcut(DEFAULT_HOTKEYS.get(key_id, ""))
        self._clear_status()

    def _on_save(self) -> None:
        new_map = {k: ed.shortcut() for k, ed in self._editors.items()}
        # 检查重复键位
        seen: dict[str, str] = {}
        label_map = dict(HOTKEY_ITEMS)
        for key_id, sc in new_map.items():
            if not sc:
                continue
            norm = sc.upper()
            if norm in seen:
                self.status_label.setText(
                    f"「{label_map[key_id]}」与「{label_map[seen[norm]]}」快捷键冲突（{sc}），请修改其中一个。"
                )
                self.status_label.show()
                return
            seen[norm] = key_id

        failed = self._apply_callback(new_map)
        if failed:
            names = "、".join(f"{label_map.get(k, k)}({new_map[k]})" for k in failed)
            self.status_label.setText(f"以下快捷键被系统或其他软件占用：{names}，请更换其他组合键。")
            self.status_label.show()
            return

        self.accept()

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
