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

HOTKEY_ITEMS: list[tuple[str, str]] = [
    ("toggle_visibility", "隐藏 / 显示（老板键）"),
    ("toggle_click_through", "开关 / 解除鼠标穿透"),
    ("toggle_minimal", "切换纯图极简模式"),
    ("toggle_pin", "切换强制置顶 (Pin)"),
]


class HotkeyCaptureEdit(QLineEdit):
    """点击后直接按键盘组合键录制快捷键的极简输入框"""

    shortcut_changed = Signal(str)

    def __init__(self, shortcut: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._shortcut = shortcut.strip()
        self._recording = False
        self.setReadOnly(True)
        self.setAlignment(Qt.AlignCenter)
        self.setFixedHeight(30)
        self.setFixedWidth(134)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self._refresh_display()

    def shortcut(self) -> str:
        return self._shortcut

    def set_shortcut(self, value: str) -> None:
        self._shortcut = value.strip()
        self._recording = False
        self._refresh_display()

    def _refresh_display(self) -> None:
        if self._recording:
            self.setText("请按下组合键…")
            self.setStyleSheet(
                """
                QLineEdit {
                    background-color: #16161A;
                    border: 1px solid #E5E5E7;
                    border-radius: 6px;
                    color: #FFFFFF;
                    font-family: 'Microsoft YaHei UI';
                    font-size: 11px;
                }
                """
            )
        elif self._shortcut:
            self.setText(self._shortcut)
            self.setStyleSheet(
                """
                QLineEdit {
                    background-color: #0A0A0B;
                    border: 1px solid #2C2C32;
                    border-radius: 6px;
                    color: #F2F2F5;
                    font-family: 'Microsoft YaHei UI';
                    font-size: 11px;
                    font-weight: 600;
                }
                QLineEdit:hover {
                    border-color: #52525B;
                }
                """
            )
        else:
            self.setText("未设置")
            self.setStyleSheet(
                """
                QLineEdit {
                    background-color: #0A0A0B;
                    border: 1px solid #242428;
                    border-radius: 6px;
                    color: #6B6B72;
                    font-family: 'Microsoft YaHei UI';
                    font-size: 11px;
                }
                QLineEdit:hover {
                    border-color: #46464E;
                    color: #A1A1A6;
                }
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
    """黑白灰极简全局快捷键设置弹窗"""

    def __init__(
        self,
        current_hotkeys: dict[str, str],
        apply_callback,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._apply_callback = apply_callback
        self._editors: dict[str, HotkeyCaptureEdit] = {}
        self._drag_pos: QPoint | None = None

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Dialog | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(382)

        self._build_ui(current_hotkeys)

    def _build_ui(self, current_hotkeys: dict[str, str]) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        card = QFrame(self)
        card.setObjectName("HotkeyCard")
        card.setStyleSheet(
            """
            QFrame#HotkeyCard {
                background-color: rgba(16, 16, 18, 252);
                border: 1px solid #2A2A2E;
                border-radius: 12px;
            }
            """
        )
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # 顶栏
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("全局快捷键设置", card)
        title.setFont(QFont("Microsoft YaHei UI", 10, QFont.DemiBold))
        title.setStyleSheet("color: #F2F2F5; background: transparent;")

        close_btn = QPushButton("×", card)
        close_btn.setFixedSize(22, 22)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setStyleSheet(
            """
            QPushButton {
                color: #8E8E93; background: transparent; border: none;
                font-size: 16px; border-radius: 6px;
            }
            QPushButton:hover {
                color: #FFFFFF; background: rgba(255, 255, 255, 0.12);
            }
            """
        )
        close_btn.clicked.connect(self.reject)

        header.addWidget(title)
        header.addStretch()
        header.addWidget(close_btn)
        layout.addLayout(header)

        hint = QLabel("点击输入框后直接按下组合键（需含 Ctrl / Alt / Shift，或单按 F1–F12）", card)
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "color: #8E8E93; font-size: 11px; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        layout.addWidget(hint)

        # 快捷键录入行容器
        rows_frame = QFrame(card)
        rows_frame.setStyleSheet(
            """
            QFrame {
                background-color: #0A0A0B;
                border: 1px solid rgba(255, 255, 255, 0.06);
                border-radius: 8px;
            }
            """
        )
        rows_layout = QVBoxLayout(rows_frame)
        rows_layout.setContentsMargins(10, 8, 10, 8)
        rows_layout.setSpacing(8)

        for key_id, label_text in HOTKEY_ITEMS:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)

            lbl = QLabel(label_text, rows_frame)
            lbl.setFont(QFont("Microsoft YaHei UI", 9))
            lbl.setStyleSheet("color: #E5E5E7; background: transparent; border: none;")

            editor = HotkeyCaptureEdit(current_hotkeys.get(key_id, ""), rows_frame)
            editor.shortcut_changed.connect(self._clear_status)
            self._editors[key_id] = editor

            clear_btn = QPushButton("×", rows_frame)
            clear_btn.setFixedSize(22, 22)
            clear_btn.setToolTip("清空此快捷键")
            clear_btn.setCursor(Qt.PointingHandCursor)
            clear_btn.setStyleSheet(
                """
                QPushButton {
                    color: #7A7A80; background: transparent; border: none;
                    font-size: 13px; border-radius: 5px;
                }
                QPushButton:hover {
                    color: #FFFFFF; background: rgba(255, 255, 255, 0.10);
                }
                """
            )
            clear_btn.clicked.connect(lambda checked=False, ed=editor: self._clear_editor(ed))

            row.addWidget(lbl, 1)
            row.addWidget(editor)
            row.addWidget(clear_btn)
            rows_layout.addLayout(row)

        layout.addWidget(rows_frame)

        # 状态/冲突提示
        self.status_label = QLabel("", card)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(
            "color: #FB7185; font-size: 11px; font-family: 'Microsoft YaHei UI'; background: transparent;"
        )
        self.status_label.hide()
        layout.addWidget(self.status_label)

        # 底部操作栏
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(8)

        btn_reset = QPushButton("恢复默认", card)
        btn_reset.setFixedHeight(28)
        btn_reset.setCursor(Qt.PointingHandCursor)
        btn_reset.setStyleSheet(
            """
            QPushButton {
                color: #A1A1A6; background: transparent;
                border: 1px solid #2A2A2E; border-radius: 6px;
                padding: 0 10px; font-family: 'Microsoft YaHei UI'; font-size: 11px;
            }
            QPushButton:hover {
                color: #FFFFFF; border-color: #52525B; background: rgba(255, 255, 255, 0.06);
            }
            """
        )
        btn_reset.clicked.connect(self._reset_defaults)

        btn_cancel = QPushButton("取消", card)
        btn_cancel.setFixedHeight(28)
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.setStyleSheet(btn_reset.styleSheet())
        btn_cancel.clicked.connect(self.reject)

        btn_save = QPushButton("保存生效", card)
        btn_save.setFixedHeight(28)
        btn_save.setCursor(Qt.PointingHandCursor)
        btn_save.setStyleSheet(
            """
            QPushButton {
                color: #0E0E10; background-color: #F2F2F5;
                border: none; border-radius: 6px;
                padding: 0 14px; font-family: 'Microsoft YaHei UI';
                font-size: 11px; font-weight: 600;
            }
            QPushButton:hover {
                background-color: #FFFFFF;
            }
            """
        )
        btn_save.clicked.connect(self._on_save)

        footer.addWidget(btn_reset)
        footer.addStretch()
        footer.addWidget(btn_cancel)
        footer.addWidget(btn_save)
        layout.addLayout(footer)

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
