import copy
import json
import os
import sys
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
    {"secid": "105.AAPL", "name": "苹果", "code": "AAPL", "market": "美"},
    {"secid": "105.NVDA", "name": "英伟达", "code": "NVDA", "market": "美"},
]

DEFAULT_HOTKEYS: dict[str, str] = {
    "toggle_visibility": "Alt+Q",
    "toggle_click_through": "Alt+P",
    "toggle_minimal": "",
    "toggle_pin": "",
}

DEFAULT_CONFIG: dict[str, Any] = {
    "stocks": DEFAULT_STOCKS,
    "opacity": 0.86,
    "always_on_top": True,
    "click_through": False,
    "minimal_mode": True,  # True: 仅显示 股票名称 + 走势缩略图；False: 额外显示现价与涨跌幅
    "stealth_color": False,  # True: 摸鱼伪装低饱和色（鼠标移入恢复红绿）
    "red_up": True,  # True: 红涨绿跌（A股习惯）；False: 绿涨红跌（美股习惯）
    "full_day_scale": True,  # True: 按当日总交易时长比例绘制；False: 走势横向铺满
    "show_sse_volume": True,  # 是否在底部显示上证指数实时成交量栏
    "hotkeys": DEFAULT_HOTKEYS,
    "refresh_seconds": 5,
    "window_x": None,
    "window_y": None,
    "window_width": 200,
    "window_height": None,
}


def load_config() -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    if not isinstance(cfg.get("stocks"), list):
        cfg["stocks"] = copy.deepcopy(DEFAULT_STOCKS)
    merged_hk = dict(DEFAULT_HOTKEYS)
    if isinstance(cfg.get("hotkeys"), dict):
        for k in DEFAULT_HOTKEYS:
            val = cfg["hotkeys"].get(k)
            if isinstance(val, str):
                merged_hk[k] = val.strip()
    cfg["hotkeys"] = merged_hk
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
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
