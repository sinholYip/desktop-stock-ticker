import copy
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent.parent


def _resolve_config_path() -> Path:
    local_path = APP_DIR / "config.json"
    if local_path.exists():
        if os.access(local_path, os.W_OK):
            return local_path
    else:
        if os.access(APP_DIR, os.W_OK):
            return local_path
    appdata = os.environ.get("APPDATA")
    if appdata:
        fallback_dir = Path(appdata) / "看盘小助手"
        try:
            fallback_dir.mkdir(parents=True, exist_ok=True)
            return fallback_dir / "config.json"
        except Exception:
            pass
    return local_path


CONFIG_PATH = _resolve_config_path()

DEFAULT_STOCKS = [
    {"secid": "1.000001", "name": "上证指数", "code": "000001", "market": "A"},
    {"secid": "1.600519", "name": "贵州茅台", "code": "600519", "market": "A"},
    {"secid": "0.300750", "name": "宁德时代", "code": "300750", "market": "A"},
    {"secid": "116.00700", "name": "腾讯控股", "code": "00700", "market": "港"},
]

DEFAULT_GROUPS: list[dict[str, Any]] = [
    {
        "id": "cn",
        "name": "A股",
        "schedule": "cn",  # "cn" | "us" | "none"
        "stocks": copy.deepcopy(DEFAULT_STOCKS),
    },
    {
        "id": "board",
        "name": "板块",
        "schedule": "none",
        "stocks": [
            {"secid": "ths.881155", "name": "银行", "code": "881155", "market": "板"},
            {"secid": "ths.881157", "name": "证券", "code": "881157", "market": "板"},
        ],
    },
    {
        "id": "us",
        "name": "美股",
        "schedule": "us",
        "stocks": [
            {"secid": "105.AAPL", "name": "苹果", "code": "AAPL", "market": "美"},
            {"secid": "105.NVDA", "name": "英伟达", "code": "NVDA", "market": "美"},
        ],
    },
]

DEFAULT_HOTKEYS: dict[str, str] = {
    "toggle_visibility": "Alt+Q",
    "toggle_click_through": "Alt+P",
    "toggle_minimal": "",
    "toggle_pin": "",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "stocks": copy.deepcopy(DEFAULT_STOCKS),
    "groups": copy.deepcopy(DEFAULT_GROUPS),
    "active_group_id": "cn",
    "auto_switch_group": True,  # 按交易时段自动切换分组（白天 A/港股，夜间美股）
    "theme_mode": "system",  # "system" | "dark" | "light"（默认跟随 Windows 11 系统主题）
    "backdrop_material": "acrylic",  # "acrylic_clear" | "acrylic" | "acrylic_deep" | "mica" | "mica_alt" | "solid"
    "follow_system_transparency": True,  # True: 系统关闭透明效果时自动降级为 WinUI 3 纯色
    "opacity": 1.0,
    "always_on_top": False,
    "click_through": False,
    "edge_auto_hide": True,  # 拖到屏幕左/右/上边缘自动吸附并缩成极细暗条
    "docked_edge": None,  # None | "left" | "right" | "top"
    "minimal_mode": True,  # True: 仅显示 股票名称 + 走势缩略图；False: 额外显示现价与涨跌幅
    "stealth_color": False,  # True: 摸鱼伪装低饱和色（鼠标移入恢复红绿）
    "red_up": True,  # True: 红涨绿跌（A股习惯）；False: 绿涨红跌（美股习惯）
    "full_day_scale": True,  # 底部两市成交额按全天进度对比昨日
    "stock_full_day_scale": False,  # False(默认): 个股分时横向铺满无右侧大空白；True: 按全天进度留白
    "show_vwap": True,  # True: 显示分时均价线（VWAP）
    "anomaly_sweep": True,  # True: 股价上涨/下跌异动时显示红/绿色动效扫光
    "anomaly_sensitivity": "medium",  # "off" | "ultra" | "high" | "medium" | "low"
    "fixed_amplitude_scale": False,  # False(默认): 自适应铺满清晰展示波动；True: 固定软刻度压平小波动
    "show_sse_volume": True,  # 是否在底部显示两市成交额走势栏
    "hotkeys": DEFAULT_HOTKEYS,
    "refresh_seconds": 5,
    "window_x": None,
    "window_y": None,
    "window_width": 200,
    "window_height": None,
}


def new_group_id() -> str:
    return f"g_{uuid.uuid4().hex[:6]}"


def _normalize_stock_markets(stocks: list[dict[str, Any]]) -> None:
    """修正历史配置中被误标为 A 股的场内 ETF/LOF（如 513130 恒生科技ETF）。"""
    for item in stocks:
        if not isinstance(item, dict):
            continue
        if item.get("market") != "A":
            continue
        name_up = str(item.get("name") or "").upper()
        secid = str(item.get("secid") or "")
        code = str(item.get("code") or "")
        is_etf = (
            "ETF" in name_up
            or "LOF" in name_up
            or (secid.startswith("1.") and len(code) == 6 and code.startswith(("50", "51", "56", "58")))
            or (secid.startswith("0.") and len(code) == 6 and code.startswith(("159", "16")))
        )
        if is_etf:
            item["market"] = "基"


def ensure_groups(cfg: dict[str, Any], had_saved_groups: bool = True) -> None:
    """规范化分组数据，兼容旧版单列表 config.json 无损迁移。"""
    raw_groups = cfg.get("groups")
    valid_groups: list[dict[str, Any]] = []

    if had_saved_groups and isinstance(raw_groups, list):
        seen_ids: set[str] = set()
        for g in raw_groups:
            if not isinstance(g, dict):
                continue
            gid = str(g.get("id") or new_group_id()).strip()
            if gid in seen_ids:
                gid = new_group_id()
            seen_ids.add(gid)
            name = str(g.get("name") or "自选").strip()[:8] or "自选"
            schedule = str(g.get("schedule") or "none").strip()
            if schedule not in ("cn", "us", "none"):
                schedule = "none"
            stocks = g.get("stocks")
            if not isinstance(stocks, list):
                stocks = []
            _normalize_stock_markets(stocks)
            valid_groups.append(
                {
                    "id": gid,
                    "name": name,
                    "schedule": schedule,
                    "stocks": stocks,
                }
            )

    if not valid_groups:
        # 从旧版单列表无损迁移：保留用户全部原有自选在主分组「A股」，并附带空「美股」分组方便按需添加
        legacy_stocks = cfg.get("stocks")
        if not isinstance(legacy_stocks, list):
            legacy_stocks = copy.deepcopy(DEFAULT_STOCKS)
        _normalize_stock_markets(legacy_stocks)
        valid_groups = [
            {"id": "cn", "name": "A股", "schedule": "cn", "stocks": legacy_stocks},
            {"id": "us", "name": "美股", "schedule": "us", "stocks": []},
        ]

    cfg["groups"] = valid_groups
    active_id = str(cfg.get("active_group_id") or "")
    if not any(g["id"] == active_id for g in valid_groups):
        cfg["active_group_id"] = valid_groups[0]["id"]
    sync_active_stocks(cfg)


def get_active_group(cfg: dict[str, Any]) -> dict[str, Any]:
    groups = cfg.get("groups")
    if not isinstance(groups, list) or not groups:
        ensure_groups(cfg, had_saved_groups=False)
        groups = cfg["groups"]
    active_id = cfg.get("active_group_id")
    for g in groups:
        if g.get("id") == active_id:
            return g
    cfg["active_group_id"] = groups[0]["id"]
    return groups[0]


def sync_active_stocks(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    group = get_active_group(cfg)
    stocks = group.get("stocks")
    if not isinstance(stocks, list):
        stocks = []
        group["stocks"] = stocks
    cfg["stocks"] = stocks
    return stocks


def load_config() -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    had_saved_groups = False
    has_saved_file = CONFIG_PATH.exists()
    if has_saved_file:
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                had_saved_groups = isinstance(saved.get("groups"), list) and len(saved["groups"]) > 0
                cfg.update(saved)
        except Exception:
            pass
    if not has_saved_file:
        had_saved_groups = True

    ensure_groups(cfg, had_saved_groups=had_saved_groups)

    merged_hk = dict(DEFAULT_HOTKEYS)
    if isinstance(cfg.get("hotkeys"), dict):
        for k in DEFAULT_HOTKEYS:
            val = cfg["hotkeys"].get(k)
            if isinstance(val, str):
                merged_hk[k] = val.strip()
    cfg["hotkeys"] = merged_hk

    if cfg.get("docked_edge") not in (None, "left", "right", "top"):
        cfg["docked_edge"] = None
    if cfg.get("theme_mode") not in ("system", "dark", "light"):
        cfg["theme_mode"] = "system"
    if cfg.get("backdrop_material") not in ("acrylic_clear", "acrylic", "acrylic_deep", "mica", "mica_alt", "solid"):
        cfg["backdrop_material"] = "acrylic"
    cfg["follow_system_transparency"] = bool(cfg.get("follow_system_transparency", True))
    if cfg.get("anomaly_sensitivity") not in ("off", "ultra", "high", "medium", "low"):
        cfg["anomaly_sensitivity"] = "medium"
    if not bool(cfg.get("anomaly_sweep", True)):
        cfg["anomaly_sensitivity"] = "off"
    elif cfg["anomaly_sensitivity"] == "off":
        cfg["anomaly_sweep"] = False
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    sync_active_stocks(cfg)
    tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
        os.replace(tmp_path, CONFIG_PATH)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except Exception:
            pass


_AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_AUTOSTART_REG_NAME = "KanpanHelper"


def _autostart_command() -> str:
    """生成与安装包一致的开机自启命令行（打包版指向 exe，源码版优先使用 pythonw.exe）。"""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    py_exe = Path(sys.executable).resolve()
    pyw_exe = py_exe.with_name("pythonw.exe")
    runner = pyw_exe if pyw_exe.exists() else py_exe
    app_script = Path(__file__).resolve().with_name("app.py")
    return f'"{runner}" "{app_script}"'


def is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _AUTOSTART_REG_NAME)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_autostart_enabled(enabled: bool) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, _AUTOSTART_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, _AUTOSTART_REG_NAME, 0, winreg.REG_SZ, _autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, _AUTOSTART_REG_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False
