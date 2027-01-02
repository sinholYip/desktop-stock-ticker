from __future__ import annotations

import colorsys
import ctypes
import sys
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QMenu, QToolTip, QWidget

FONT_UI_FAMILY = "'Segoe UI Variable Text', 'Segoe UI Variable', 'Segoe UI', 'Microsoft YaHei UI'"
FONT_UI_SEMIBOLD_FAMILY = "'Segoe UI Variable Text Semibold', 'Segoe UI Variable', 'Segoe UI Semibold', 'Microsoft YaHei UI'"
FONT_UI_SMALL_FAMILY = "'Segoe UI Variable Small', 'Segoe UI Variable', 'Segoe UI', 'Microsoft YaHei UI'"
FONT_UI_SMALL_SEMIBOLD_FAMILY = "'Segoe UI Variable Small Semibold', 'Segoe UI Variable', 'Segoe UI Semibold', 'Microsoft YaHei UI'"
FONT_UI_DISPLAY_SEMIBOLD_FAMILY = "'Segoe UI Variable Display Semibold', 'Segoe UI Variable Display', 'Segoe UI Variable', 'Segoe UI Semibold', 'Microsoft YaHei UI'"
FONT_UI_VARIABLE_FAMILY = "'Segoe UI Variable', 'Segoe UI', 'Microsoft YaHei UI'"
FONT_UI_PRIMARY = "Segoe UI Variable Text"
FONT_UI_FAMILIES = ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI")
FONT_MONO_FAMILY = "'Segoe UI Variable Small', 'Segoe UI Variable', 'Segoe UI', 'Microsoft YaHei UI'"

_TNUM_TAG = QFont.Tag("tnum") if hasattr(QFont, "Tag") else None

VALID_MATERIALS = ("acrylic_clear", "acrylic", "acrylic_deep", "mica", "mica_alt", "solid")

_WIN_BUILD_CACHE: int | None = None
_DWM_API_READY: bool = False
_WCA_FUNC = None


def windows_build_number() -> int:
    """获取当前 Windows Build 号（非 Windows 返回 0）。"""
    global _WIN_BUILD_CACHE
    if _WIN_BUILD_CACHE is not None:
        return _WIN_BUILD_CACHE
    if sys.platform != "win32":
        _WIN_BUILD_CACHE = 0
        return 0
    try:
        ver = sys.getwindowsversion()
        _WIN_BUILD_CACHE = int(ver.build) if ver.major >= 10 else 0
    except Exception:
        _WIN_BUILD_CACHE = 0
    return _WIN_BUILD_CACHE


def is_win11_or_newer() -> bool:
    """是否运行在 Windows 11 (Build >= 22000，支持 DWM 圆角与沉浸深浅边)。"""
    return windows_build_number() >= 22000


def supports_dwm_system_backdrop() -> bool:
    """是否支持公开的 DWMWA_SYSTEMBACKDROP_TYPE (attr 38，Windows 11 22H2 / Build >= 22621)。"""
    return windows_build_number() >= 22621


def read_system_is_dark() -> bool:
    """读取 Windows 11 当前应用深浅色偏好（AppsUseLightTheme=0 为深色）。"""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                0,
                winreg.KEY_READ,
            ) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return int(val) == 0
        except Exception:
            pass
    try:
        app = QApplication.instance()
        if app is not None and hasattr(app.styleHints(), "colorScheme"):
            scheme = app.styleHints().colorScheme()
            if scheme == Qt.ColorScheme.Light:
                return False
            if scheme == Qt.ColorScheme.Dark:
                return True
    except Exception:
        pass
    return True


def read_system_transparency_enabled() -> bool:
    """读取 Windows 11「设置 -> 个性化 -> 颜色 -> 透明效果」开关（EnableTransparency）。"""
    if sys.platform != "win32":
        return True
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            0,
            winreg.KEY_READ,
        ) as key:
            val, _ = winreg.QueryValueEx(key, "EnableTransparency")
            return int(val) != 0
    except Exception:
        return True


def _relative_luminance(r: int, g: int, b: int) -> float:
    def _lin(c: int) -> float:
        v = c / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(*rgb1)
    l2 = _relative_luminance(*rgb2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def _clamp_rgb(r: float, g: float, b: float) -> tuple[int, int, int]:
    return (
        max(0, min(255, int(round(r)))),
        max(0, min(255, int(round(g)))),
        max(0, min(255, int(round(b)))),
    )


def _adjust_lightness(rgb: tuple[int, int, int], target_l: float) -> tuple[int, int, int]:
    h, _l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    r, g, b = colorsys.hls_to_rgb(h, max(0.05, min(0.95, target_l)), s)
    return _clamp_rgb(r * 255.0, g * 255.0, b * 255.0)


def _rgb_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _rgba_css(rgb: tuple[int, int, int], alpha: float) -> str:
    return f"rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, {alpha:.3f})"


def _best_on_color(bg_rgb: tuple[int, int, int]) -> str:
    """按真实 WCAG 对比度选择强调色背景上的前景色（纯黑 vs 纯白）。"""
    c_black = _contrast_ratio(bg_rgb, (0, 0, 0))
    c_white = _contrast_ratio(bg_rgb, (255, 255, 255))
    return "#000000" if c_black >= c_white else "#FFFFFF"


def read_windows_accent_ramp() -> tuple[
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int],
    tuple[int, int, int],
]:
    """
    读取 Windows 11 完整 7 阶系统强调色盘：
    (light3, light2, light1, base, dark1, dark2, dark3)。
    优先读取 Explorer\\Accent\\AccentPalette（原汁原味保留系统七阶色，不做二次 HLS 魔改），
    回退 DWM\\AccentColor，最终回退 Windows 11 默认 Fluent Blue。
    """
    default_ramp = (
        (153, 235, 255),  # Light3
        (96, 205, 255),   # Light2
        (0, 159, 227),    # Light1
        (0, 120, 212),    # Base
        (0, 103, 192),    # Dark1
        (0, 62, 146),     # Dark2
        (0, 26, 104),     # Dark3
    )
    if sys.platform != "win32":
        return default_ramp

    try:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent",
                0,
                winreg.KEY_READ,
            ) as key:
                pal, _ = winreg.QueryValueEx(key, "AccentPalette")
                if isinstance(pal, (bytes, bytearray)) and len(pal) >= 28:
                    return (
                        (pal[0], pal[1], pal[2]),
                        (pal[4], pal[5], pal[6]),
                        (pal[8], pal[9], pal[10]),
                        (pal[12], pal[13], pal[14]),
                        (pal[16], pal[17], pal[18]),
                        (pal[20], pal[21], pal[22]),
                        (pal[24], pal[25], pal[26]),
                    )
        except Exception:
            pass

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\DWM",
            0,
            winreg.KEY_READ,
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AccentColor")
            v = int(val) & 0xFFFFFFFF
            base = (v & 0xFF, (v >> 8) & 0xFF, (v >> 16) & 0xFF)
            _, lv, _ = colorsys.rgb_to_hls(base[0] / 255.0, base[1] / 255.0, base[2] / 255.0)
            return (
                _adjust_lightness(base, min(0.90, lv + 0.28)),
                _adjust_lightness(base, min(0.82, lv + 0.18)),
                _adjust_lightness(base, min(0.72, lv + 0.09)),
                base,
                _adjust_lightness(base, max(0.24, lv - 0.10)),
                _adjust_lightness(base, max(0.18, lv - 0.18)),
                _adjust_lightness(base, max(0.12, lv - 0.26)),
            )
    except Exception:
        return default_ramp


def _ensure_indicator_legibility(
    rgb: tuple[int, int, int],
    *,
    is_dark: bool,
) -> tuple[int, int, int]:
    """仅对极小像素指示条（如 2px 分组高亮条/3px 选中竖条）做可读性兜底，绝不扭曲彩色系统强调色。"""
    ref_bg = (36, 36, 40) if is_dark else (246, 246, 248)
    if _contrast_ratio(rgb, ref_bg) >= 3.0:
        return rgb
    return _adjust_lightness(rgb, 0.72 if is_dark else 0.36)


def _acrylic_abgr_for(material: str, is_dark: bool) -> int:
    """
    面向常驻悬浮窗的 Windows 11 WCA Acrylic 配方（0xAABBGGRR）：
    - 避免高不透明度压死背后色彩，保留真实的景深色彩渗透与颗粒磨砂质感；
    - 深色使用低暗度中性炭基 (#202024 / #222226)，浅色使用明亮瓷白基 (#FAFAFC)。
    """
    if is_dark:
        if material == "acrylic_clear":
            return 0x5E202024  # ~37% 晶透亚克力：背后色彩流动感最强
        if material == "acrylic_deep":
            return 0xA6202024  # ~65% 深邃亚克力：更高对比度
        return 0x7C222226  # ~49% 标准 Win11 亚克力：通透景深 + 清晰可读
    if material == "acrylic_clear":
        return 0x72FAFAFC  # ~45% 浅色晶透瓷白玻璃
    if material == "acrylic_deep":
        return 0xB4F8F8FA  # ~71% 浅色浓郁磨砂
    return 0x8EFAFAFC  # ~56% 浅色标准亚克力


@dataclass(frozen=True)
class BackdropResult:
    """DWM / WCA 材质应用结果，供顶层窗口决定是否透明清底或回退不透明表面。"""

    ok: bool
    backend: str  # "wca_acrylic" | "dwm_mica" | "dwm_mica_alt" | "solid" | "fallback"
    requested: str
    applied: str
    failed_step: str = ""
    hresult: int = 0


@dataclass(frozen=True)
class FluentTheme:
    """
    Windows 11 / WinUI 3 语义主题令牌集：
    - 严格分离 Accent 语义（accent_fill / accent_text_primary / text_on_accent / selected_text_bg / accent_indicator）
    - 按生效材质（Acrylic vs Mica/Solid）拆分内部卡片遮盖度，避免浅色卡片压死毛玻璃
    - 区分金融行情红绿与系统校验错误色（error_text_hex）
    """

    is_dark: bool
    mode_setting: str
    material_setting: str
    effective_material: str

    # WinUI 3 完整 Accent 语义组
    accent_ramp: tuple[tuple[int, int, int], ...]
    accent_rgb: tuple[int, int, int]
    accent_base_hex: str          # 原始系统 Accent（用于文本选区等）
    accent_hex: str               # AccentFillColorDefault (Dark=Light2 / Light=Dark1)
    accent_hover_css: str         # AccentFillColorSecondary (90% opacity)
    accent_pressed_css: str       # AccentFillColorTertiary (80% opacity)
    accent_text_primary: str      # AccentTextFillColorPrimary (Dark=Light3 / Light=Dark2)
    text_on_accent: str           # TextOnAccentFillColorPrimary (高对比前景)
    selected_text_bg: str         # AccentFillColorSelectedTextBackground
    selected_text_fg: str
    accent_indicator_hex: str     # 2px/3px 选中指示条（对比度兜底后）
    accent_indicator_rgb: tuple[int, int, int]
    accent_subtle_bg: str
    accent_subtle_hover: str
    accent_subtle_border: str

    # 材质基底参数
    acrylic_abgr: int
    solid_base_bg: QColor
    card_fallback_bg: QColor
    card_stroke_top: QColor
    card_stroke_mid: QColor
    card_stroke_bot: QColor
    resize_grip: QColor

    # 贴边暗条
    edge_bg: QColor
    edge_border: QColor
    edge_pill: QColor

    # 按材质适配的图层与控件令牌
    layer_bg: str
    layer_border: str
    control_fill: str
    control_hover: str
    control_pressed: str
    control_border: str
    control_border_accent_edge: str
    subtle_hover: str
    subtle_pressed: str
    subtle_border: str
    tile_hover_bg: str
    tile_selected_bg: str
    tile_selected_hover_bg: str
    tile_muted_selected_bg: str
    tile_pressed_bg: str
    tile_edge: str
    focus_ring_color: str
    divider: str

    # 输入框 / 浮层 / 滚动条
    input_bg: str
    input_focus_bg: str
    input_border: str
    input_bottom_border: str
    flyout_bg: str
    flyout_border: str
    tooltip_bg: str
    tooltip_border: str
    scrollbar_handle: str
    scrollbar_handle_hover: str

    # 文字与图标
    text_primary: str
    text_secondary: str
    text_tertiary: str
    text_muted_idle: str
    error_text_hex: str
    icon_normal: QColor
    icon_hover: QColor
    icon_muted: QColor
    icon_pin_active: QColor
    icon_pin_muted: QColor

    # 列表行与徽标
    row_hover_bg: str
    row_drag_bg: str
    row_drag_border: str
    badge_bg: str
    badge_fg: str
    badge_border: str
    badge_stealth_fg: str
    badge_stealth_border: str
    delete_fg: str
    delete_bg: str
    delete_border: str
    danger_hover_bg: str

    # 金融行情与分时图语义色（不随系统强调色改变）
    market_red: str
    market_green: str
    market_flat: str
    stealth_up: str
    stealth_down: str
    vwap_hex: str
    vwap_stealth_hex: str
    turnover_today_hex: str
    turnover_yest_hex: str
    turnover_pred_hex: str
    sse_amt_hex: str
    sse_pred_hex: str
    sse_amt_stealth_hex: str
    sse_pred_stealth_hex: str
    spark_ref_line: QColor
    crosshair_line: QColor
    crosshair_dot_ring: QColor
    hud_bg: str
    hud_border: str
    hud_time_hex: str
    hud_val_hex: str
    sweep_red: QColor
    sweep_red_bright: QColor
    sweep_green: QColor
    sweep_green_bright: QColor
    sweep_alpha_scale: float

    @property
    def signature(self) -> tuple:
        return (self.is_dark, self.accent_ramp, self.effective_material)


def build_fluent_theme(
    mode_setting: str = "system",
    material_setting: str = "acrylic",
    follow_system_transparency: bool = True,
) -> FluentTheme:
    """按 Windows 11 系统状态与 WinUI 3 资源层级构建 FluentTheme。"""
    norm_mode = mode_setting if mode_setting in ("system", "dark", "light") else "system"
    if norm_mode == "dark":
        is_dark = True
    elif norm_mode == "light":
        is_dark = False
    else:
        is_dark = read_system_is_dark()

    norm_mat = material_setting if material_setting in VALID_MATERIALS else "acrylic"
    if norm_mat != "solid" and follow_system_transparency and not read_system_transparency_enabled():
        effective_mat = "solid"
    else:
        effective_mat = norm_mat

    ramp = read_windows_accent_ramp()
    light3, light2, _light1, base, dark1, dark2, _dark3 = ramp

    # 严格保留 Windows 11 原生 7 阶 Accent 映射（不再擅自改色相/明度）
    fill_rgb = light2 if is_dark else dark1
    text_accent_rgb = light3 if is_dark else dark2
    indicator_rgb = _ensure_indicator_legibility(fill_rgb, is_dark=is_dark)

    accent_hex = _rgb_hex(fill_rgb)
    accent_base_hex = _rgb_hex(base)
    accent_hover_css = _rgba_css(fill_rgb, 0.90)     # AccentFillColorSecondary
    accent_pressed_css = _rgba_css(fill_rgb, 0.80)   # AccentFillColorTertiary
    accent_text_primary = _rgb_hex(_ensure_indicator_legibility(text_accent_rgb, is_dark=is_dark))
    text_on_accent = _best_on_color(fill_rgb)
    selected_text_fg = _best_on_color(base)
    indicator_hex = _rgb_hex(indicator_rgb)
    indicator_q = QColor(*indicator_rgb)

    acrylic_abgr = _acrylic_abgr_for(effective_mat, is_dark)
    is_acrylic = effective_mat in ("acrylic_clear", "acrylic", "acrylic_deep")

    if is_dark:
        # Acrylic 表面用更轻盈的内容卡片层，让底层毛玻璃色彩自然渗透；Mica/Solid 用标准 5.1% 卡片层
        layer_bg = "rgba(255, 255, 255, 0.045)" if is_acrylic else "rgba(255, 255, 255, 0.051)"
        layer_border = "rgba(255, 255, 255, 0.065)" if is_acrylic else "rgba(0, 0, 0, 0.22)"
        return FluentTheme(
            is_dark=True,
            mode_setting=norm_mode,
            material_setting=norm_mat,
            effective_material=effective_mat,
            accent_ramp=ramp,
            accent_rgb=fill_rgb,
            accent_base_hex=accent_base_hex,
            accent_hex=accent_hex,
            accent_hover_css=accent_hover_css,
            accent_pressed_css=accent_pressed_css,
            accent_text_primary=accent_text_primary,
            text_on_accent=text_on_accent,
            selected_text_bg=accent_base_hex,
            selected_text_fg=selected_text_fg,
            accent_indicator_hex=indicator_hex,
            accent_indicator_rgb=indicator_rgb,
            accent_subtle_bg=_rgba_css(indicator_rgb, 0.14),
            accent_subtle_hover=_rgba_css(indicator_rgb, 0.22),
            accent_subtle_border=_rgba_css(indicator_rgb, 0.30),
            acrylic_abgr=acrylic_abgr,
            solid_base_bg=QColor("#202020"),
            card_fallback_bg=QColor(32, 32, 34, 246),
            card_stroke_top=QColor(255, 255, 255, 20),
            card_stroke_mid=QColor(255, 255, 255, 10),
            card_stroke_bot=QColor(0, 0, 0, 48),
            resize_grip=QColor(255, 255, 255, 46),
            edge_bg=QColor(32, 32, 36, 234),
            edge_border=QColor(255, 255, 255, 36),
            edge_pill=QColor(indicator_q.red(), indicator_q.green(), indicator_q.blue(), 230),
            layer_bg=layer_bg,
            layer_border=layer_border,
            control_fill="rgba(255, 255, 255, 0.061)",
            control_hover="rgba(255, 255, 255, 0.082)",
            control_pressed="rgba(255, 255, 255, 0.040)",
            control_border="rgba(255, 255, 255, 0.071)",
            control_border_accent_edge="rgba(255, 255, 255, 0.094)",
            subtle_hover="rgba(255, 255, 255, 0.061)",
            subtle_pressed="rgba(255, 255, 255, 0.040)",
            subtle_border="transparent",
            tile_hover_bg="rgba(255, 255, 255, 0.061)",
            tile_selected_bg="rgba(255, 255, 255, 0.086)",
            tile_selected_hover_bg="rgba(255, 255, 255, 0.114)",
            tile_muted_selected_bg="rgba(255, 255, 255, 0.045)",
            tile_pressed_bg="rgba(255, 255, 255, 0.040)",
            tile_edge="transparent",
            focus_ring_color="rgba(255, 255, 255, 0.85)",
            divider="rgba(255, 255, 255, 0.084)",
            input_bg="rgba(255, 255, 255, 0.055)",
            input_focus_bg="rgba(24, 24, 28, 0.78)",
            input_border="rgba(255, 255, 255, 0.085)",
            input_bottom_border="rgba(255, 255, 255, 0.54)",
            flyout_bg="rgba(44, 44, 46, 246)",
            flyout_border="rgba(255, 255, 255, 0.09)",
            tooltip_bg="rgba(44, 44, 46, 248)",
            tooltip_border="rgba(255, 255, 255, 0.10)",
            scrollbar_handle="rgba(255, 255, 255, 0.24)",
            scrollbar_handle_hover="rgba(255, 255, 255, 0.42)",
            text_primary="#FFFFFF",
            text_secondary="rgba(255, 255, 255, 0.77)",
            text_tertiary="rgba(255, 255, 255, 0.54)",
            text_muted_idle="rgba(255, 255, 255, 0.62)",
            error_text_hex="#FF99A4",  # WinUI 3 SystemFillColorCritical (Dark)
            icon_normal=QColor(255, 255, 255, 224),
            icon_hover=QColor(255, 255, 255, 255),
            icon_muted=QColor(255, 255, 255, 168),
            icon_pin_active=indicator_q,
            icon_pin_muted=QColor(indicator_q.red(), indicator_q.green(), indicator_q.blue(), 225),
            row_hover_bg="rgba(255, 255, 255, 0.061)",
            row_drag_bg="rgba(255, 255, 255, 0.105)",
            row_drag_border=_rgba_css(indicator_rgb, 0.55),
            badge_bg="rgba(255, 255, 255, 0.068)",
            badge_fg="rgba(255, 255, 255, 0.90)",
            badge_border="transparent",
            badge_stealth_fg="rgba(255, 255, 255, 0.46)",
            badge_stealth_border="transparent",
            delete_fg="rgba(255, 255, 255, 0.80)",
            delete_bg="rgba(44, 44, 48, 240)",
            delete_border="rgba(255, 255, 255, 0.14)",
            danger_hover_bg="#C42B1C",
            market_red="#FF5A65",
            market_green="#26D08A",
            market_flat="#9E9EA6",
            stealth_up="#A0AEC0",
            stealth_down="#718096",
            vwap_hex="#F5C469",
            vwap_stealth_hex="#CBD5E1",
            turnover_today_hex="#F5F7FA",
            turnover_yest_hex="#9CA3AF",
            turnover_pred_hex="#D1D5DB",
            sse_amt_hex="#FFFFFF",
            sse_pred_hex="#E5C07B",
            sse_amt_stealth_hex="rgba(255, 255, 255, 0.62)",
            sse_pred_stealth_hex="rgba(255, 255, 255, 0.44)",
            spark_ref_line=QColor(255, 255, 255, 52),
            crosshair_line=QColor(255, 255, 255, 138),
            crosshair_dot_ring=QColor("#FFFFFF"),
            hud_bg="rgba(44, 44, 46, 250)",
            hud_border="rgba(255, 255, 255, 0.11)",
            hud_time_hex="#A8A8B2",
            hud_val_hex="#FFFFFF",
            sweep_red=QColor("#FF3B4E"),
            sweep_red_bright=QColor("#FF7A85"),
            sweep_green=QColor("#10D982"),
            sweep_green_bright=QColor("#6BFFB8"),
            sweep_alpha_scale=1.0,
        )

    # Light 模式：Acrylic 上降低白色卡片遮盖度至 36%，避免把浅色毛玻璃压成实心白纸
    layer_bg = "rgba(255, 255, 255, 0.36)" if is_acrylic else "rgba(255, 255, 255, 0.68)"
    layer_border = "rgba(0, 0, 0, 0.055)"
    return FluentTheme(
        is_dark=False,
        mode_setting=norm_mode,
        material_setting=norm_mat,
        effective_material=effective_mat,
        accent_ramp=ramp,
        accent_rgb=fill_rgb,
        accent_base_hex=accent_base_hex,
        accent_hex=accent_hex,
        accent_hover_css=accent_hover_css,
        accent_pressed_css=accent_pressed_css,
        accent_text_primary=accent_text_primary,
        text_on_accent=text_on_accent,
        selected_text_bg=accent_base_hex,
        selected_text_fg=selected_text_fg,
        accent_indicator_hex=indicator_hex,
        accent_indicator_rgb=indicator_rgb,
        accent_subtle_bg=_rgba_css(indicator_rgb, 0.12),
        accent_subtle_hover=_rgba_css(indicator_rgb, 0.18),
        accent_subtle_border=_rgba_css(indicator_rgb, 0.28),
        acrylic_abgr=acrylic_abgr,
        solid_base_bg=QColor("#F3F3F3"),
        card_fallback_bg=QColor(243, 243, 245, 246),
        card_stroke_top=QColor(255, 255, 255, 165),
        card_stroke_mid=QColor(0, 0, 0, 14),
        card_stroke_bot=QColor(0, 0, 0, 22),
        resize_grip=QColor(0, 0, 0, 52),
        edge_bg=QColor(245, 245, 248, 238),
        edge_border=QColor(0, 0, 0, 36),
        edge_pill=QColor(indicator_q.red(), indicator_q.green(), indicator_q.blue(), 235),
        layer_bg=layer_bg,
        layer_border=layer_border,
        control_fill="rgba(255, 255, 255, 0.70)",
        control_hover="rgba(249, 249, 249, 0.50)",   # WinUI 3 #80F9F9F9
        control_pressed="rgba(249, 249, 249, 0.30)",  # WinUI 3 #4DF9F9F9
        control_border="rgba(0, 0, 0, 0.058)",
        control_border_accent_edge="rgba(0, 0, 0, 0.160)",
        subtle_hover="rgba(0, 0, 0, 0.037)",
        subtle_pressed="rgba(0, 0, 0, 0.024)",
        subtle_border="transparent",
        tile_hover_bg="rgba(0, 0, 0, 0.037)",
        tile_selected_bg="rgba(0, 0, 0, 0.059)",
        tile_selected_hover_bg="rgba(0, 0, 0, 0.078)",
        tile_muted_selected_bg="rgba(0, 0, 0, 0.032)",
        tile_pressed_bg="rgba(0, 0, 0, 0.024)",
        tile_edge="transparent",
        focus_ring_color="rgba(0, 0, 0, 0.85)",
        divider="rgba(0, 0, 0, 0.080)",
        input_bg="rgba(255, 255, 255, 0.58)",
        input_focus_bg="rgba(255, 255, 255, 0.94)",
        input_border="rgba(0, 0, 0, 0.07)",
        input_bottom_border="rgba(0, 0, 0, 0.445)",
        flyout_bg="rgba(252, 252, 252, 246)",
        flyout_border="rgba(0, 0, 0, 0.07)",
        tooltip_bg="rgba(252, 252, 252, 250)",
        tooltip_border="rgba(0, 0, 0, 0.085)",
        scrollbar_handle="rgba(0, 0, 0, 0.22)",
        scrollbar_handle_hover="rgba(0, 0, 0, 0.38)",
        text_primary="rgba(0, 0, 0, 0.895)",
        text_secondary="rgba(0, 0, 0, 0.620)",
        text_tertiary="rgba(0, 0, 0, 0.447)",
        text_muted_idle="rgba(0, 0, 0, 0.620)",
        error_text_hex="#C42B1C",  # WinUI 3 SystemFillColorCritical (Light)
        icon_normal=QColor(0, 0, 0, 218),
        icon_hover=QColor(0, 0, 0, 255),
        icon_muted=QColor(0, 0, 0, 168),
        icon_pin_active=indicator_q,
        icon_pin_muted=QColor(indicator_q.red(), indicator_q.green(), indicator_q.blue(), 228),
        row_hover_bg="rgba(0, 0, 0, 0.037)",
        row_drag_bg="rgba(255, 255, 255, 0.86)",
        row_drag_border=_rgba_css(indicator_rgb, 0.60),
        badge_bg="rgba(0, 0, 0, 0.048)",
        badge_fg="rgba(0, 0, 0, 0.78)",
        badge_border="transparent",
        badge_stealth_fg="rgba(0, 0, 0, 0.42)",
        badge_stealth_border="transparent",
        delete_fg="rgba(0, 0, 0, 0.72)",
        delete_bg="rgba(255, 255, 255, 236)",
        delete_border="rgba(0, 0, 0, 0.11)",
        danger_hover_bg="#C42B1C",
        market_red="#D92B3A",
        market_green="#0E945D",
        market_flat="#6B7280",
        stealth_up="#64748B",
        stealth_down="#94A3B8",
        vwap_hex="#C27803",
        vwap_stealth_hex="#94A3B8",
        turnover_today_hex="#1F2937",
        turnover_yest_hex="#9CA3AF",
        turnover_pred_hex="#6B7280",
        sse_amt_hex="rgba(0, 0, 0, 0.895)",
        sse_pred_hex="#B4690E",
        sse_amt_stealth_hex="rgba(0, 0, 0, 0.56)",
        sse_pred_stealth_hex="rgba(0, 0, 0, 0.42)",
        spark_ref_line=QColor(0, 0, 0, 56),
        crosshair_line=QColor(0, 0, 0, 128),
        crosshair_dot_ring=QColor("#FFFFFF"),
        hud_bg="rgba(252, 252, 252, 250)",
        hud_border="rgba(0, 0, 0, 0.095)",
        hud_time_hex="#6B7280",
        hud_val_hex="#1A1A1C",
        sweep_red=QColor("#DC2626"),
        sweep_red_bright=QColor("#F87171"),
        sweep_green=QColor("#059669"),
        sweep_green_bright=QColor("#34D399"),
        sweep_alpha_scale=0.82,
    )


def _win11_families_for(pixel_size: int, weight: QFont.Weight) -> list[str]:
    """按 Windows 11 / WinUI 3 光学字号（Small ≤12 / Text 13–19 / Display ≥20）与字重选择 Segoe UI Variable 字体栈。

    英文/数字/符号优先命中原生 Segoe UI Variable（含独立 Semibold 600 子族），中文由 Microsoft YaHei UI 无缝回退。
    """
    is_semibold = QFont.Weight.DemiBold <= weight < QFont.Weight.Bold
    if pixel_size <= 12:
        if is_semibold:
            return ["Segoe UI Variable Small Semibold", "Segoe UI Variable", "Segoe UI Semibold", "Microsoft YaHei UI"]
        return ["Segoe UI Variable Small", "Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI"]
    if pixel_size >= 20:
        if is_semibold:
            return ["Segoe UI Variable Display Semibold", "Segoe UI Variable", "Segoe UI Semibold", "Microsoft YaHei UI"]
        return ["Segoe UI Variable Display", "Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI"]
    if is_semibold:
        return ["Segoe UI Variable Text Semibold", "Segoe UI Variable", "Segoe UI Semibold", "Microsoft YaHei UI"]
    return ["Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI"]


def ui_font(point_size: float = 9.0, weight: QFont.Weight = QFont.Normal) -> QFont:
    approx_px = int(round(point_size * 96.0 / 72.0))
    f = QFont()
    f.setFamilies(_win11_families_for(approx_px, weight))
    f.setPointSizeF(point_size)
    f.setWeight(weight)
    f.setHintingPreference(QFont.PreferDefaultHinting)
    return f


def make_ui_font(pixel_size: int, weight: QFont.Weight = QFont.Normal) -> QFont:
    """按 Windows 11 Fluent 规范构造整数像素字体：Segoe UI Variable 光学字号优先 + Microsoft YaHei UI 中文回退。"""
    px = max(9, int(pixel_size))
    f = QFont()
    f.setFamilies(_win11_families_for(px, weight))
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setHintingPreference(QFont.PreferDefaultHinting)
    return f


def make_metric_font(pixel_size: int, weight: QFont.Weight = QFont.Normal) -> QFont:
    """行情数字专用字体：Windows 11 Segoe UI Variable + OpenType 等宽数字（tnum）。

    Segoe UI Variable 默认使用比例数字，刷新时「1」「8」「0」宽度不同会造成涨跌幅与价格左右抖动；
    通过 QFont.Tag("tnum") 开启等宽数字后，所有数值列精确纵向对齐。
    """
    f = make_ui_font(pixel_size, weight)
    if _TNUM_TAG is not None:
        try:
            f.setFeature(_TNUM_TAG, 1)
        except Exception:
            pass
    return f


def tooltip_qss(theme: FluentTheme) -> str:
    return f"""
        QToolTip {{
            background-color: {theme.tooltip_bg};
            color: {theme.text_primary};
            border: 1px solid {theme.tooltip_border};
            border-radius: 4px;
            padding: 5px 9px;
            font-family: {FONT_UI_SMALL_FAMILY};
            font-size: 12px;
            font-weight: 400;
        }}
    """


def menu_qss(theme: FluentTheme) -> str:
    return f"""
        QMenu {{
            background-color: {theme.flyout_bg};
            color: {theme.text_primary};
            border: 1px solid {theme.flyout_border};
            border-radius: 8px;
            padding: 4px;
            font-family: {FONT_UI_FAMILY};
            font-size: 14px;
            font-weight: 400;
        }}
        QMenu::item {{
            min-height: 28px;
            padding: 3px 22px 3px 12px;
            border-radius: 4px;
            margin: 1px 0px;
        }}
        QMenu::item:selected {{
            background-color: {theme.tile_hover_bg};
            color: {theme.text_primary};
        }}
        QMenu::item:disabled {{
            color: {theme.text_tertiary};
            background-color: transparent;
        }}
        QMenu::indicator {{
            width: 14px;
            height: 14px;
            margin-left: 4px;
        }}
        QMenu::separator {{
            height: 1px;
            background: {theme.divider};
            margin: 4px 8px;
        }}
    """


def style_win11_menu(menu: QMenu, theme: FluentTheme) -> None:
    """为 QMenu 应用 WinUI 3 样式 + 原生 DWM 8px 圆角与系统默认外边。"""
    menu.setStyleSheet(menu_qss(theme))
    if sys.platform == "win32" and is_win11_or_newer():
        def _on_about_to_show(m=menu, t=theme):
            try:
                from ctypes import wintypes

                _init_dwm_apis()
                hwnd = wintypes.HWND(int(m.winId()))
                if not hwnd:
                    return
                dwmapi = ctypes.windll.dwmapi
                d = ctypes.c_int(1 if t.is_dark else 0)
                dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(d), ctypes.sizeof(d))
                c = ctypes.c_int(2)
                dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(c), ctypes.sizeof(c))
                b = ctypes.c_uint32(0xFFFFFFFF)  # DWMWA_COLOR_DEFAULT
                dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(b), ctypes.sizeof(b))
            except Exception:
                pass

        menu.aboutToShow.connect(_on_about_to_show)


def scrollbar_qss(theme: FluentTheme, width: int = 4) -> str:
    r = max(1, width // 2)
    return f"""
        QScrollBar:vertical {{
            width: {width}px;
            background: transparent;
            margin: 3px 1px;
        }}
        QScrollBar::handle:vertical {{
            background: {theme.scrollbar_handle};
            border-radius: {r}px;
            min-height: 18px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {theme.scrollbar_handle_hover};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: transparent;
        }}
    """


def fluent_primary_btn_qss(theme: FluentTheme, height_px: int = 32, font_px: int = 14) -> str:
    fam = FONT_UI_SMALL_SEMIBOLD_FAMILY if font_px <= 12 else FONT_UI_SEMIBOLD_FAMILY
    return f"""
        QPushButton {{
            color: {theme.text_on_accent};
            background-color: {theme.accent_hex};
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 4px;
            padding: 0 14px;
            min-height: {height_px}px;
            font-family: {fam};
            font-size: {font_px}px;
            font-weight: 600;
        }}
        QPushButton:hover {{
            background-color: {theme.accent_hover_css};
        }}
        QPushButton:pressed {{
            background-color: {theme.accent_pressed_css};
        }}
    """


def fluent_secondary_btn_qss(theme: FluentTheme, height_px: int = 32, font_px: int = 14) -> str:
    fam = FONT_UI_SMALL_FAMILY if font_px <= 12 else FONT_UI_FAMILY
    top_or_bot = (
        f"border-top-color: {theme.control_border_accent_edge};"
        if theme.is_dark
        else f"border-bottom-color: {theme.control_border_accent_edge};"
    )
    return f"""
        QPushButton {{
            color: {theme.text_primary};
            background-color: {theme.control_fill};
            border: 1px solid {theme.control_border};
            {top_or_bot}
            border-radius: 4px;
            padding: 0 12px;
            min-height: {height_px}px;
            font-family: {fam};
            font-size: {font_px}px;
            font-weight: 400;
        }}
        QPushButton:hover {{
            background-color: {theme.control_hover};
        }}
        QPushButton:pressed {{
            background-color: {theme.control_pressed};
            color: {theme.text_secondary};
        }}
    """


def fluent_input_qss(theme: FluentTheme, font_px: int = 14, pill: bool = False, height_px: int = 34) -> str:
    fam = FONT_UI_SMALL_FAMILY if font_px <= 12 else FONT_UI_FAMILY
    if pill:
        rad = max(12, height_px // 2)
        return f"""
            QLineEdit {{
                background-color: {theme.input_bg};
                border: 1px solid {theme.input_border};
                border-radius: {rad}px;
                padding: 0 14px;
                color: {theme.text_primary};
                selection-background-color: {theme.selected_text_bg};
                selection-color: {theme.selected_text_fg};
                font-family: {fam};
                font-size: {font_px}px;
            }}
            QLineEdit:hover {{
                background-color: {theme.control_hover};
            }}
            QLineEdit:focus {{
                background-color: {theme.input_focus_bg};
                border: 1px solid {theme.accent_indicator_hex};
            }}
        """
    return f"""
        QLineEdit {{
            background-color: {theme.input_bg};
            border: 1px solid {theme.input_border};
            border-bottom: 1px solid {theme.input_bottom_border};
            border-radius: 4px;
            padding: 0 10px;
            color: {theme.text_primary};
            selection-background-color: {theme.selected_text_bg};
            selection-color: {theme.selected_text_fg};
            font-family: {fam};
            font-size: {font_px}px;
        }}
        QLineEdit:hover {{
            background-color: {theme.control_hover};
        }}
        QLineEdit:focus {{
            background-color: {theme.input_focus_bg};
            border: 1px solid {theme.input_border};
            border-bottom: 2px solid {theme.accent_indicator_hex};
        }}
    """


def apply_app_theme(theme: FluentTheme) -> None:
    app = QApplication.instance()
    if app is None:
        return
    qss = tooltip_qss(theme)
    if app.styleSheet() != qss:
        app.setStyleSheet(qss)
    app.setFont(make_ui_font(14, QFont.Normal))
    QToolTip.setFont(make_ui_font(12, QFont.Normal))
    pal = app.palette()
    pal.setColor(QPalette.Highlight, QColor(theme.selected_text_bg))
    pal.setColor(QPalette.HighlightedText, QColor(theme.selected_text_fg))
    pal.setColor(QPalette.ToolTipBase, QColor(44, 44, 46) if theme.is_dark else QColor(252, 252, 252))
    pal.setColor(QPalette.ToolTipText, QColor(theme.text_primary))
    app.setPalette(pal)
    QToolTip.setPalette(pal)


# ---- Windows 11 DWM 真实毛玻璃 / 云母材质与宿主管理 ----


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.POINTER(_ACCENT_POLICY)),
        ("SizeOfData", ctypes.c_size_t),
    ]


_HIDDEN_TASKBAR_OWNER: QWidget | None = None


def get_hidden_taskbar_owner() -> QWidget | None:
    """
    隐形 Tool 宿主窗口：让主窗口与弹窗以 Owned Qt.Window (WS_POPUP) 挂载，
    既不出现在任务栏/Alt+Tab，又摆脱 WS_EX_TOOLWINDOW 限制以获得饱满的 Windows 11 原生阴影，
    且不加 WS_THICKFRAME 从而保证 WCA 亚克力真实模糊透色不被 DWM 截断。
    """
    global _HIDDEN_TASKBAR_OWNER
    if sys.platform != "win32" or not is_win11_or_newer():
        return None
    if _HIDDEN_TASKBAR_OWNER is None:
        owner = QWidget()
        owner.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint)
        owner.setAttribute(Qt.WA_ShowWithoutActivating, True)
        owner.setGeometry(-32000, -32000, 1, 1)
        _HIDDEN_TASKBAR_OWNER = owner
    return _HIDDEN_TASKBAR_OWNER


def _init_dwm_apis() -> None:
    global _DWM_API_READY, _WCA_FUNC
    if _DWM_API_READY or sys.platform != "win32":
        return
    try:
        from ctypes import wintypes

        dwmapi = ctypes.windll.dwmapi
        dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(_MARGINS)]
        dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        user32 = ctypes.windll.user32
        fn = getattr(user32, "SetWindowCompositionAttribute", None)
        if fn is not None:
            fn.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
            fn.restype = wintypes.BOOL
            _WCA_FUNC = fn
    except Exception:
        pass
    _DWM_API_READY = True


def apply_win11_backdrop(
    widget: QWidget,
    theme: FluentTheme,
    *,
    corner_preference: int = 2,
    enable_backdrop: bool = True,
) -> BackdropResult:
    """
    应用 Windows 11 原生材质并严格校验每一步 HRESULT / BOOL，返回 BackdropResult：
    - acrylic_clear / acrylic / acrylic_deep: 在 WS_POPUP (Owned) 上启用常驻 WCA 亚克力真实模糊（失焦不退化、不被 WS_THICKFRAME 截断）
    - mica / mica_alt: 使用公开 DWMWA_SYSTEMBACKDROP_TYPE (attr 38, Build >= 22621)
    - solid: 关闭透明合成，由顶层绘制 WinUI 3 SolidBase
    """
    requested = theme.effective_material if enable_backdrop else "solid"
    if sys.platform != "win32" or not is_win11_or_newer():
        return BackdropResult(False, "fallback", requested, "solid", "os_unsupported")
    try:
        from ctypes import wintypes

        _init_dwm_apis()
        hwnd = wintypes.HWND(int(widget.winId()))
        if not hwnd:
            return BackdropResult(False, "fallback", requested, "solid", "invalid_hwnd")

        dwmapi = ctypes.windll.dwmapi

        margins = _MARGINS(-1, -1, -1, -1)
        hr = int(dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins)))
        if hr < 0:
            return BackdropResult(False, "fallback", requested, "solid", "DwmExtendFrameIntoClientArea", hr)

        dark_val = ctypes.c_int(1 if theme.is_dark else 0)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))

        corner_val = ctypes.c_int(corner_preference)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_val), ctypes.sizeof(corner_val))

        # 使用 DWMWA_COLOR_DEFAULT (0xFFFFFFFF)，让系统绘制原生半透明 1px 轮廓边
        default_border = ctypes.c_uint32(0xFFFFFFFF)
        dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(default_border), ctypes.sizeof(default_border))

        def _set_wca(state: int, flags: int, color: int) -> bool:
            if _WCA_FUNC is None:
                return False
            policy = _ACCENT_POLICY(state, flags, color, 0)
            data = _WINDOWCOMPOSITIONATTRIBDATA(19, ctypes.pointer(policy), ctypes.sizeof(policy))
            return bool(_WCA_FUNC(hwnd, ctypes.byref(data)))

        if requested in ("acrylic_clear", "acrylic", "acrylic_deep"):
            if supports_dwm_system_backdrop():
                sb_none = ctypes.c_int(1)
                dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(sb_none), ctypes.sizeof(sb_none))
            ok = _set_wca(4, 2, theme.acrylic_abgr)
            if ok:
                return BackdropResult(True, "wca_acrylic", requested, requested)
            return BackdropResult(False, "fallback", requested, "solid", "SetWindowCompositionAttribute")

        if requested in ("mica", "mica_alt"):
            _set_wca(0, 0, 0)
            if not supports_dwm_system_backdrop():
                return BackdropResult(False, "fallback", requested, "solid", "build_below_22621")
            sb_val = ctypes.c_int(2 if requested == "mica" else 4)
            hr = int(dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(sb_val), ctypes.sizeof(sb_val)))
            if hr >= 0:
                return BackdropResult(True, f"dwm_{requested}", requested, requested)
            return BackdropResult(False, "fallback", requested, "solid", "DWMWA_SYSTEMBACKDROP_TYPE", hr)

        # Solid 模式
        _set_wca(0, 0, 0)
        if supports_dwm_system_backdrop():
            sb_none = ctypes.c_int(1)
            dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(sb_none), ctypes.sizeof(sb_none))
        return BackdropResult(True, "solid", requested, "solid")
    except Exception:
        return BackdropResult(False, "fallback", requested, "solid", "exception")


def clear_backdrop_background(widget: QWidget, theme: FluentTheme, backdrop_active: bool) -> None:
    """顶层窗口唯一清底点：仅在 DWM 材质实际生效且非纯色时清零客户区 alpha，否则绘制不透明基底。"""
    from PySide6.QtGui import QPainter

    p = QPainter(widget)
    p.setCompositionMode(QPainter.CompositionMode_Source)
    if backdrop_active and theme.effective_material != "solid":
        p.fillRect(widget.rect(), QColor(0, 0, 0, 0))
    else:
        p.fillRect(widget.rect(), theme.solid_base_bg if backdrop_active else theme.card_fallback_bg)
    p.end()


def prepare_backdrop_widget(widget: QWidget) -> None:
    """配置支持 Win11 DWM 材质的顶层窗口基底属性，防止缩放或局部重绘出现白底残影。"""
    widget.setAttribute(Qt.WA_NoSystemBackground, True)
    widget.setAutoFillBackground(False)
    pal = widget.palette()
    pal.setColor(QPalette.Window, QColor(0, 0, 0, 0))
    widget.setPalette(pal)
