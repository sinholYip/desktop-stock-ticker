from __future__ import annotations

import bisect
import gzip
import http.client
import json
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Optional

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
    "Connection": "keep-alive",
}

EM_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Referer": "https://quote.eastmoney.com/",
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
    "Connection": "keep-alive",
}

THS_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Referer": "https://q.10jqka.com.cn/",
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
    "Connection": "keep-alive",
}

SINA_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Referer": "https://finance.sina.com.cn/",
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
    "Connection": "keep-alive",
}

SEARCH_TOKEN = "D43BF722C8E33BDC906FB84D85E326E8"
SSE_SECID = "1.000001"

_THS_BOARD_CACHE: list[tuple[str, str, str, str]] = []  # (code, name, kind, initials)
_THS_BOARD_LOCK = threading.Lock()
_THS_GN_CODE_MAP: dict[str, str] = {}  # 30xxxx -> 88xxxx
_RESOLVED_TCODE_MAP: dict[str, str] = {}  # secid -> confirmed tencent code
_MINUTE_API_FAIL_UNTIL: float = 0.0  # minute/query 出现 501/5xx 时的短暂冷却截止时间

# 复用常驻线程池，避免每 5 秒反复创建/销毁线程
_FETCH_POOL: ThreadPoolExecutor | None = None
_FETCH_POOL_LOCK = threading.Lock()

# 线程本地 HTTPS/HTTP Keep-Alive 连接缓存 + 懒加载全局标准 ALPN SSL 上下文
_TLS_LOCAL = threading.local()
_PROXY_CHECK_INTERVAL = 12.0
_PROXY_STATE_LOCK = threading.Lock()
_PROXY_STATE: dict[str, object] = {
    "has_proxy": False,
    "sig": ("", ""),
    "checked_at": 0.0,
    "gen": 0,
}
_SSL_CONTEXT: ssl.SSLContext | None = None
_SSL_CONTEXT_LOCK = threading.Lock()


def _get_ssl_context() -> ssl.SSLContext:
    """懒加载并复用带 ALPN(http/1.1) 的标准 HTTPS 上下文：仅首次加载系统根证书，兼顾东财兼容性与新建连接速度。"""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        with _SSL_CONTEXT_LOCK:
            if _SSL_CONTEXT is None:
                ctx = ssl._create_default_https_context()
                ctx.set_alpn_protocols(["http/1.1"])
                if ctx.post_handshake_auth is not None:
                    ctx.post_handshake_auth = True
                _SSL_CONTEXT = ctx
    return _SSL_CONTEXT

# GB2312 一级汉字拼音首字母区位边界表（零外部依赖实现中文首字母缩写搜索）
_GBK_PINYIN_BOUNDS: tuple[tuple[int, str], ...] = (
    (0xB0A1, "a"), (0xB0C5, "b"), (0xB2C1, "c"), (0xB4EE, "d"),
    (0xB6EA, "e"), (0xB7A2, "f"), (0xB8C1, "g"), (0xB9FE, "h"),
    (0xBBF7, "j"), (0xBFA6, "k"), (0xC0AC, "l"), (0xC2E8, "m"),
    (0xC4C3, "n"), (0xC5B6, "o"), (0xC5BE, "p"), (0xC6DA, "q"),
    (0xC8BB, "r"), (0xC8F6, "s"), (0xCBFA, "t"), (0xCDDA, "w"),
    (0xCEF4, "x"), (0xD1B9, "y"), (0xD4D1, "z"),
)
_GBK_PINYIN_CODES = [c for c, _ in _GBK_PINYIN_BOUNDS]
_GBK_PINYIN_LETTERS = [ch for _, ch in _GBK_PINYIN_BOUNDS]
# 常见财经多音字/二级字首字母修正
_FINANCE_PINYIN_OVERRIDES: dict[str, str] = {
    "行": "h", "长": "c", "重": "c", "藏": "z", "厦": "x",
    "乐": "l", "调": "t", "晟": "s", "锂": "l", "钠": "n",
    "钴": "g", "硅": "g", "钼": "m", "钛": "t",
    "镓": "j", "锗": "z", "钨": "w", "镍": "n", "锑": "t",
    "铟": "y", "锆": "g", "铂": "b", "钯": "b", "铑": "l",
    "鑫": "x", "昱": "y", "泓": "h", "睿": "r",
    "炜": "w", "昊": "h", "宸": "c", "晖": "h", "祺": "q",
}


def _pinyin_initials(text: str) -> str:
    """将中英文混合名称转为拼音首字母+数字/英文缩写，例如 '科创50' -> 'kc50'，'银行' -> 'yh'"""
    out: list[str] = []
    for ch in text:
        if ch.isascii():
            if ch.isalnum():
                out.append(ch.lower())
            continue
        if ch in _FINANCE_PINYIN_OVERRIDES:
            out.append(_FINANCE_PINYIN_OVERRIDES[ch])
            continue
        try:
            b = ch.encode("gbk")
        except UnicodeEncodeError:
            continue
        if len(b) == 2:
            code = (b[0] << 8) | b[1]
            if 0xB0A1 <= code <= 0xD7F9:
                idx = bisect.bisect_right(_GBK_PINYIN_CODES, code) - 1
                if idx >= 0:
                    out.append(_GBK_PINYIN_LETTERS[idx])
    return "".join(out)

# 昨日两市累计成交额 + 近4日历史分时节奏缓存（仅当确认当日已开盘 trade_date==今日 时写入，杜绝早盘缓存成前天）
_YEST_TURNOVER_CACHE: dict[str, object] = {
    "trade_date": "",
    "yest_cum": [],
    "yest_times": [],
    "hist_ratios": [],  # 近4个完整交易日同分钟累计成交额占全天比例的均值
}


def _get_pool() -> ThreadPoolExecutor:
    global _FETCH_POOL
    if _FETCH_POOL is None:
        with _FETCH_POOL_LOCK:
            if _FETCH_POOL is None:
                _FETCH_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="market-fetch")
    return _FETCH_POOL


def _check_proxy_state(force: bool = False) -> tuple[bool, int]:
    """定期或出错时动态探测系统代理变化（支持中途开关 VPN/代理热切换）。"""
    now = time.monotonic()
    if not force and (now - float(_PROXY_STATE["checked_at"])) < _PROXY_CHECK_INTERVAL:
        return bool(_PROXY_STATE["has_proxy"]), int(_PROXY_STATE["gen"])
    with _PROXY_STATE_LOCK:
        now = time.monotonic()
        if not force and (now - float(_PROXY_STATE["checked_at"])) < _PROXY_CHECK_INTERVAL:
            return bool(_PROXY_STATE["has_proxy"]), int(_PROXY_STATE["gen"])
        try:
            proxies = urllib.request.getproxies()
            sig = (str(proxies.get("http") or ""), str(proxies.get("https") or ""))
            has_proxy = bool(sig[0] or sig[1])
        except Exception:
            sig = ("", "")
            has_proxy = False
        if sig != _PROXY_STATE["sig"]:
            _PROXY_STATE["sig"] = sig
            _PROXY_STATE["has_proxy"] = has_proxy
            _PROXY_STATE["gen"] = int(_PROXY_STATE["gen"]) + 1
        _PROXY_STATE["checked_at"] = now
        return bool(_PROXY_STATE["has_proxy"]), int(_PROXY_STATE["gen"])


def _clear_tls_conns() -> None:
    conns: dict[tuple[str, str, int], http.client.HTTPConnection] | None = getattr(_TLS_LOCAL, "conns", None)
    if not conns:
        return
    for conn in list(conns.values()):
        try:
            conn.close()
        except Exception:
            pass
    conns.clear()


def _get_conn(scheme: str, host: str, port: int, timeout: float, proxy_gen: int) -> http.client.HTTPConnection:
    if getattr(_TLS_LOCAL, "proxy_gen", -1) != proxy_gen:
        _clear_tls_conns()
        _TLS_LOCAL.proxy_gen = proxy_gen
    conns: dict[tuple[str, str, int], http.client.HTTPConnection] | None = getattr(_TLS_LOCAL, "conns", None)
    if conns is None:
        conns = {}
        _TLS_LOCAL.conns = conns
    key = (scheme, host, port)
    conn = conns.get(key)
    if conn is not None:
        conn.timeout = timeout
        if conn.sock is not None:
            try:
                conn.sock.settimeout(timeout)
            except Exception:
                pass
        return conn
    if scheme == "https":
        conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=_get_ssl_context())
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    conns[key] = conn
    return conn


def _drop_conn(scheme: str, host: str, port: int) -> None:
    conns: dict[tuple[str, str, int], http.client.HTTPConnection] | None = getattr(_TLS_LOCAL, "conns", None)
    if not conns:
        return
    conn = conns.pop((scheme, host, port), None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def _http_get_bytes(url: str, headers: dict | None = None, timeout: float = 5.0, retries: int = 2) -> bytes:
    """支持 Keep-Alive 与 gzip 压缩的轻量 HTTP GET；支持运行期间系统代理热切换。"""
    hdrs = headers or HEADERS
    last_err: Optional[Exception] = None

    for attempt in range(retries):
        has_proxy, proxy_gen = _check_proxy_state(force=(attempt > 0))
        if has_proxy:
            try:
                req = urllib.request.Request(url, headers=hdrs)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = resp.read()
                    if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                        data = gzip.decompress(data)
                    return data
            except Exception as e:
                last_err = e
                _check_proxy_state(force=True)
                if attempt < retries - 1:
                    time.sleep(0.18 * (attempt + 1))
                continue

        cur_url = url
        try:
            for _redirect in range(3):
                parsed = urllib.parse.urlsplit(cur_url)
                scheme = parsed.scheme.lower() or "https"
                host = parsed.hostname or ""
                port = parsed.port or (443 if scheme == "https" else 80)
                path = parsed.path or "/"
                if parsed.query:
                    path = f"{path}?{parsed.query}"

                conn = _get_conn(scheme, host, port, timeout, proxy_gen)
                try:
                    conn.request("GET", path, headers=hdrs)
                    resp = conn.getresponse()
                    raw = resp.read()
                except (
                    http.client.HTTPException,
                    OSError,
                ):
                    # 复用连接可能已被服务端关闭，丢弃后立即新建重试一次
                    _drop_conn(scheme, host, port)
                    conn = _get_conn(scheme, host, port, timeout, proxy_gen)
                    conn.request("GET", path, headers=hdrs)
                    resp = conn.getresponse()
                    raw = resp.read()

                if resp.status in (301, 302, 303, 307, 308):
                    loc = resp.getheader("Location")
                    if loc:
                        cur_url = urllib.parse.urljoin(cur_url, loc)
                        continue
                if resp.status >= 400:
                    raise RuntimeError(f"HTTP {resp.status}")
                if (resp.getheader("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return raw
            raise RuntimeError("Too many redirects")
        except Exception as e:
            last_err = e
            parsed = urllib.parse.urlsplit(cur_url)
            scheme = parsed.scheme.lower() or "https"
            host = parsed.hostname or ""
            port = parsed.port or (443 if scheme == "https" else 80)
            _drop_conn(scheme, host, port)
            _check_proxy_state(force=True)
            if attempt < retries - 1:
                time.sleep(0.15 * (attempt + 1))
    raise last_err or RuntimeError("Request failed")


def _http_get_text(
    url: str,
    headers: dict | None = None,
    encoding: str = "utf-8",
    timeout: float = 5.0,
    retries: int = 2,
) -> str:
    return _http_get_bytes(url, headers=headers, timeout=timeout, retries=retries).decode(
        encoding, errors="ignore"
    )


def _http_get_json(url: str, headers: dict | None = None, timeout: float = 5.0, retries: int = 2) -> dict:
    raw = _http_get_text(url, headers=headers, encoding="utf-8", timeout=timeout, retries=retries)
    return json.loads(raw)


def format_volume(vol: float, market: str = "A") -> str:
    """格式化成交量（A股/指数单位为手，港美股为股）"""
    unit = "股" if market in ("港", "美") else "手"
    if vol <= 0:
        return f"0{unit}"
    if vol >= 1e8:
        return f"{vol / 1e8:.2f}亿{unit}"
    if vol >= 1e4:
        return f"{vol / 1e4:.1f}万{unit}"
    return f"{int(vol)}{unit}"


def format_amount(amt: float) -> str:
    """格式化成交额"""
    if amt <= 0:
        return "--"
    if amt >= 1e12:
        return f"{amt / 1e12:.2f}万亿"
    if amt >= 1e8:
        return f"{amt / 1e8:.1f}亿"
    if amt >= 1e4:
        return f"{amt / 1e4:.1f}万"
    return f"{amt:.0f}"


@dataclass
class StockQuote:
    secid: str
    code: str
    name: str
    market: str
    pre_close: float = 0.0
    price: float = 0.0
    change: float = 0.0
    change_pct: float = 0.0
    decimal: int = 2
    trends: list[float] = field(default_factory=list)
    times: list[str] = field(default_factory=list)
    avg_prices: list[float] = field(default_factory=list)
    volumes: list[float] = field(default_factory=list)
    amounts: list[float] = field(default_factory=list)
    total_volume: float = 0.0
    total_amount: float = 0.0
    last_minute_volume: float = 0.0
    last_minute_amount: float = 0.0
    trends_total: int = 241
    high: float = 0.0
    low: float = 0.0
    trade_date: str = ""
    last_time: str = ""
    updated_at: str = ""
    error: str = ""


@dataclass
class MarketTurnover:
    today_cum: list[float] = field(default_factory=list)
    today_times: list[str] = field(default_factory=list)
    yest_cum: list[float] = field(default_factory=list)
    yest_times: list[str] = field(default_factory=list)
    hist_ratios: list[float] = field(default_factory=list)
    today_total: float = 0.0
    yest_same_time: float = 0.0
    yest_full: float = 0.0
    diff_same_time: float = 0.0
    pred_full: float = 0.0
    pred_diff: float = 0.0
    pred_pct: float = 0.0
    sh_amount: float = 0.0
    sz_amount: float = 0.0
    bj_amount: float = 0.0
    trade_date: str = ""
    updated_at: str = ""
    error: str = ""


@dataclass
class SearchResult:
    secid: str
    code: str
    name: str
    market: str
    type_name: str


_CN_SH_ETF_PREFIXES = ("50", "51", "56", "58")
_CN_SZ_ETF_PREFIXES = ("159", "16")


def _is_cn_etf_or_fund(secid: str, name: str = "", type_name: str = "") -> bool:
    """识别场内 ETF/LOF（含跨境 QDII ETF，如 513130/513050 等常被上游标成沪A的品种）。"""
    up_name = (name or "").upper()
    up_type = (type_name or "").upper()
    if "ETF" in up_name or "LOF" in up_name or "ETF" in up_type or "LOF" in up_type or "基金" in (type_name or ""):
        return True
    if "." in secid:
        mkt, code = secid.split(".", 1)
        if len(code) == 6 and code.isdigit():
            if mkt == "1" and code.startswith(_CN_SH_ETF_PREFIXES):
                return True
            if mkt == "0" and code.startswith(_CN_SZ_ETF_PREFIXES):
                return True
    return False


def infer_market_tag(secid: str, type_name: str = "", name: str = "") -> str:
    if secid.startswith("ths.") or secid.startswith("ths_gn.") or "板" in type_name:
        return "板"
    if "港" in type_name:
        return "港"
    if "美" in type_name or "粉单" in type_name:
        return "美"
    if "指数" in type_name or secid.startswith(("2.", "100.", "124.")):
        return "指"
    if _is_cn_etf_or_fund(secid, name, type_name):
        return "基"
    prefix = secid.split(".")[0] if "." in secid else ""
    if prefix in ("116", "128"):
        return "港"
    if prefix in ("105", "106", "107"):
        return "美"
    return "A"


_BSE_CODE_PREFIXES = ("43", "83", "87", "88", "89", "92")

_GLOBAL_INDEX_TCODE_MAP: dict[str, tuple[str, bool]] = {
    "100.HSI": ("hkHSI", False),
    "116.HSI": ("hkHSI", False),
    "124.HSTECH": ("hkHSTECH", False),
    "100.HSTECH": ("hkHSTECH", False),
    "116.HSTECH": ("hkHSTECH", False),
    "100.HSCEI": ("hkHSCEI", False),
    "116.HSCEI": ("hkHSCEI", False),
    "100.NDX": ("us.NDX", True),
    "105.NDX": ("us.NDX", True),
    "100.SPX": ("us.INX", True),
    "105.SPX": ("us.INX", True),
    "105.INX": ("us.INX", True),
    "100.DJIA": ("us.DJI", True),
    "105.DJI": ("us.DJI", True),
    "100.IXIC": ("us.IXIC", True),
    "105.IXIC": ("us.IXIC", True),
}


def _is_bse_code(code: str) -> bool:
    return len(code) == 6 and code.isdigit() and code.startswith(_BSE_CODE_PREFIXES)


def _secid_to_tencent(secid: str) -> tuple[str, bool]:
    """返回 (tencent_code, is_us)"""
    if secid in _RESOLVED_TCODE_MAP:
        tcode = _RESOLVED_TCODE_MAP[secid]
        return tcode, tcode.startswith("us")
    if secid in _GLOBAL_INDEX_TCODE_MAP:
        return _GLOBAL_INDEX_TCODE_MAP[secid]
    if "." not in secid:
        return "", False
    mkt, code = secid.split(".", 1)
    if mkt == "1":
        return f"sh{code}", False
    if mkt == "0":
        if _is_bse_code(code):
            return f"bj{code}", False
        return f"sz{code}", False
    if mkt == "116":
        return f"hk{code}", False
    if mkt == "105":
        return f"us{code}.OQ", True
    if mkt == "106":
        return f"us{code}.N", True
    if mkt == "107":
        return f"us{code}.AM", True
    return "", False


def _secid_to_sina(secid: str) -> str:
    """将东财/标准 secid 映射为新浪分时代码（支持中证指数 2.xxxxxx -> sixxxxxx、沪深北 A 股/ETF/指数）。"""
    if "." not in secid:
        return ""
    mkt, code = secid.split(".", 1)
    if not code:
        return ""
    if mkt == "2":
        return f"si{code}"
    if mkt == "1":
        return f"sh{code}"
    if mkt == "0":
        if _is_bse_code(code):
            return f"bj{code}"
        return f"sz{code}"
    return ""


_INDEX_SECIDS = {
    "1.000001", "0.399001", "0.399006", "1.000300", "1.000016",
    "1.000688", "1.000905", "1.000852", "0.899050", "0.399005",
}
_GLOBAL_INDEX_CODES = {"HSI", "HSTECH", "HSCEI", "IXIC", "NDX", "SPX", "INX", "DJI", "DJIA"}


def is_index_secid(secid: str, market: str = "", code: str = "") -> bool:
    if market == "指" or secid in _INDEX_SECIDS:
        return True
    if secid.startswith(("2.", "100.", "124.")):
        return True
    c = (code or (secid.split(".")[-1] if "." in secid else secid)).upper()
    if c in _GLOBAL_INDEX_CODES:
        return True
    if secid.startswith("1.000") and len(c) == 6:
        return True
    if secid.startswith("0.399"):
        return True
    return False


def _tcode_for_qt(tcode: str) -> str:
    """qt.gtimg.cn 对美股个股要求去掉 .OQ/.N/.AM 后缀（如 usNVDA.OQ -> usNVDA），美股指数 us.IXIC 保留点号。"""
    if tcode.startswith("us") and not tcode.startswith("us.") and "." in tcode:
        return tcode.split(".", 1)[0]
    return tcode


def _extract_qt_trade_date(parts: list[str] | None) -> str:
    """从 qt.gtimg.cn 快照 parts[30] 提取 YYYYMMDD 交易日期。"""
    if not parts or len(parts) <= 30 or not parts[30]:
        return ""
    digits = "".join(ch for ch in parts[30] if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def _compute_intraday_vwap(
    prices: list[float],
    cum_vols: list[float],
    cum_amts: list[float],
    market: str,
    secid: str,
) -> list[float]:
    """
    计算分时均价线（VWAP）：
    - A股/ETF/港股/美股：优先用 累计成交额 / (累计成交量 * 单位乘数)，并做合理区间校验；
    - 指数/板块或缺失成交额时：平滑回退为分时累计均价，避免把成分股均价画到指数点位上。
    """
    n = len(prices)
    if n == 0:
        return []
    use_mean_only = (
        market == "板"
        or is_index_secid(secid, market)
        or len(cum_vols) != n
        or len(cum_amts) != n
    )
    vol_mult = 1.0 if market in ("港", "美") else 100.0

    avgs: list[float] = []
    running_sum = 0.0
    last_valid = prices[0]
    for i, p in enumerate(prices):
        running_sum += p
        mean_p = running_sum / (i + 1)
        if use_mean_only:
            avgs.append(mean_p)
            last_valid = mean_p
            continue
        cv = cum_vols[i]
        ca = cum_amts[i]
        if cv > 0 and ca > 0:
            vwap = ca / (cv * vol_mult)
            if 0.55 * p <= vwap <= 1.85 * p:
                avgs.append(vwap)
                last_valid = vwap
                continue
        # 若首笔量额异常或为未标记的指数，回退累计均价
        if i == 0:
            avgs.append(mean_p)
            last_valid = mean_p
        else:
            avgs.append(mean_p if abs(last_valid - p) > p * 0.4 else last_valid)
    return avgs


def _parse_tencent_day_payload(
    payload: dict,
    secid: str,
    tcode: str,
    fallback_name: str,
    code: str,
    market: str,
    is_day_api: bool = True,
    require_trends: bool = True,
) -> Optional[StockQuote]:
    node = (payload.get("data") or {}).get(tcode) or {}
    qt_list = (node.get("qt") or {}).get(tcode) or []

    trade_date = ""
    if is_day_api:
        days = node.get("data") or []
        raw_data = []
        for d in days:
            if isinstance(d, dict) and d.get("data"):
                raw_data = d["data"]
                trade_date = str(d.get("date") or "")[:8]
                break
    else:
        data_obj = node.get("data") or {}
        raw_data = data_obj.get("data") or []
        trade_date = str(data_obj.get("date") or "")[:8]

    if not trade_date:
        trade_date = _extract_qt_trade_date(qt_list)

    name = qt_list[1] if len(qt_list) > 1 and qt_list[1] else (fallback_name or code)
    pre_close = float(qt_list[4]) if len(qt_list) > 4 and qt_list[4] else 0.0
    qt_price = float(qt_list[3]) if len(qt_list) > 3 and qt_list[3] else 0.0

    prices: list[float] = []
    times: list[str] = []
    volumes: list[float] = []
    amounts: list[float] = []
    cum_vols: list[float] = []
    cum_amts: list[float] = []
    prev_cum_vol = 0.0
    prev_cum_amt = 0.0
    last_time = ""
    decimal = 2

    trim_cn_post_close = market not in ("港", "美") and not tcode.startswith(("hk", "us"))

    for row in raw_data:
        parts = row.split()
        if len(parts) >= 2:
            try:
                t_str = parts[0]
                t_fmt = f"{t_str[:2]}:{t_str[2:]}" if len(t_str) == 4 else t_str
                # 剔除 A 股/ETF 15:00 之后的盘后固定价格交易（15:06-15:30 均为重复收盘价死横线，避免与指数时间轴错位）
                if trim_cn_post_close and len(t_fmt) == 5 and t_fmt > "15:00":
                    continue
                p_str = parts[1]
                if "." in p_str and len(p_str.split(".")[1]) >= 3:
                    decimal = 3
                p = float(p_str)
                cum_v = float(parts[2]) if len(parts) >= 3 else prev_cum_vol
                cum_a = float(parts[3]) if len(parts) >= 4 else prev_cum_amt
                if p > 0:
                    dv = max(0.0, cum_v - prev_cum_vol)
                    da = max(0.0, cum_a - prev_cum_amt)
                    prev_cum_vol = max(prev_cum_vol, cum_v)
                    prev_cum_amt = max(prev_cum_amt, cum_a)
                    prices.append(p)
                    times.append(t_fmt)
                    volumes.append(dv)
                    amounts.append(da)
                    cum_vols.append(prev_cum_vol)
                    cum_amts.append(prev_cum_amt)
                    last_time = t_fmt
            except ValueError:
                continue

    if require_trends and not prices:
        return None
    if not prices and qt_price <= 0:
        return None

    price = qt_price if qt_price > 0 else prices[-1]
    if prices:
        prices[-1] = price
    change = price - pre_close if pre_close > 0 else 0.0
    change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0
    trends_total = 331 if market == "港" else 241

    qt_amt_yuan = _extract_qt_amount_yuan(qt_list, tcode=tcode)
    total_amount = max(prev_cum_amt, qt_amt_yuan)
    avg_prices = _compute_intraday_vwap(prices, cum_vols, cum_amts, market, secid)

    _RESOLVED_TCODE_MAP[secid] = tcode
    return StockQuote(
        secid=secid,
        code=code,
        name=name,
        market=market,
        pre_close=pre_close,
        price=price,
        change=change,
        change_pct=change_pct,
        decimal=decimal,
        trends=prices,
        times=times,
        avg_prices=avg_prices,
        volumes=volumes,
        amounts=amounts,
        total_volume=prev_cum_vol,
        total_amount=total_amount,
        last_minute_volume=volumes[-1] if volumes else 0.0,
        last_minute_amount=amounts[-1] if amounts else 0.0,
        trends_total=max(trends_total, len(prices)),
        high=max(prices) if prices else price,
        low=min(prices) if prices else price,
        trade_date=trade_date,
        last_time=last_time,
        updated_at=datetime.now().strftime("%H:%M:%S"),
    )


def _fetch_tencent_ashare_hk(
    secid: str,
    tcode: str,
    fallback_name: str,
    code: str,
    market: str,
    preloaded_payload: dict | None = None,
) -> Optional[StockQuote]:
    global _MINUTE_API_FAIL_UNTIL
    if preloaded_payload is not None:
        parsed = _parse_tencent_day_payload(
            preloaded_payload, secid, tcode, fallback_name, code, market, is_day_api=True, require_trends=True
        )
        if parsed is not None:
            return parsed

    # 优先用轻量单日分时 minute/query（体积小 5 倍），若无分时点或接口 501 冷却中直接走 5 日 day/query
    urls: list[tuple[str, bool, int]] = []
    if time.monotonic() >= _MINUTE_API_FAIL_UNTIL:
        urls.append((f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={tcode}", False, 1))
    urls.append((f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={tcode}", True, 2))

    for url, is_day_api, retries in urls:
        try:
            payload = _http_get_json(url, timeout=5.0, retries=retries)
            parsed = _parse_tencent_day_payload(
                payload, secid, tcode, fallback_name, code, market, is_day_api=is_day_api, require_trends=True
            )
            if parsed is not None:
                return parsed
        except Exception as exc:
            if not is_day_api and any(tag in str(exc) for tag in ("HTTP 501", "HTTP 403", "HTTP 502", "HTTP 503")):
                _MINUTE_API_FAIL_UNTIL = time.monotonic() + 300.0
            continue
    return None


def _fetch_tencent_us(
    secid: str,
    tcode: str,
    fallback_name: str,
    code: str,
    market: str,
) -> Optional[StockQuote]:
    candidates = [tcode]
    if not tcode.startswith("us."):
        if code.upper() in _GLOBAL_INDEX_CODES:
            idx_cand = f"us.{code.upper()}"
            if idx_cand not in candidates:
                candidates.insert(0, idx_cand)
        for suffix in (".OQ", ".N", ".AM"):
            cand = f"us{code}{suffix}"
            if cand not in candidates:
                candidates.append(cand)

    for cand in candidates:
        url = f"https://web.ifzq.gtimg.cn/appstock/app/dayus/query?code={urllib.parse.quote(cand)}"
        try:
            payload = _http_get_json(url, timeout=5.0, retries=2)
            node = (payload.get("data") or {}).get(cand) or {}
            days = node.get("data") or []
            qt_list = (node.get("qt") or {}).get(cand) or []
            if not days:
                continue

            latest_day = None
            for d in days:
                if d.get("data"):
                    latest_day = d
                    break
            if not latest_day:
                continue

            raw_data = latest_day.get("data") or []
            trade_date = str(latest_day.get("date") or "")[:8] or _extract_qt_trade_date(qt_list)
            name = qt_list[1] if len(qt_list) > 1 and qt_list[1] else (fallback_name or code)
            pre_close = float(qt_list[4]) if len(qt_list) > 4 and qt_list[4] else 0.0
            qt_price = float(qt_list[3]) if len(qt_list) > 3 and qt_list[3] else 0.0

            prices: list[float] = []
            times: list[str] = []
            volumes: list[float] = []
            amounts: list[float] = []
            cum_vols: list[float] = []
            cum_amts: list[float] = []
            prev_cum_vol = 0.0
            prev_cum_amt = 0.0
            last_time = ""

            for row in raw_data:
                parts = row.split()
                if len(parts) >= 2:
                    try:
                        t_str = parts[0]
                        p = float(parts[1])
                        cum_v = float(parts[2]) if len(parts) >= 3 else prev_cum_vol
                        if p > 0:
                            dv = max(0.0, cum_v - prev_cum_vol)
                            prev_cum_vol = max(prev_cum_vol, cum_v)
                            da = dv * p
                            prev_cum_amt += da
                            t_fmt = f"{t_str[:2]}:{t_str[2:]}" if len(t_str) == 4 else t_str
                            prices.append(p)
                            times.append(t_fmt)
                            volumes.append(dv)
                            amounts.append(da)
                            cum_vols.append(prev_cum_vol)
                            cum_amts.append(prev_cum_amt)
                            last_time = t_fmt
                    except ValueError:
                        continue

            if not prices:
                continue

            if pre_close <= 0:
                pre_close = prices[0]
            price = qt_price if qt_price > 0 else prices[-1]
            change = price - pre_close if pre_close > 0 else 0.0
            change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0
            total_amount = prev_cum_amt
            avg_prices = _compute_intraday_vwap(prices, cum_vols, cum_amts, market, secid)

            _RESOLVED_TCODE_MAP[secid] = cand
            return StockQuote(
                secid=secid,
                code=code,
                name=name,
                market=market,
                pre_close=pre_close,
                price=price,
                change=change,
                change_pct=change_pct,
                decimal=2,
                trends=prices,
                times=times,
                avg_prices=avg_prices,
                volumes=volumes,
                amounts=amounts,
                total_volume=prev_cum_vol,
                total_amount=total_amount,
                last_minute_volume=volumes[-1] if volumes else 0.0,
                last_minute_amount=amounts[-1] if amounts else 0.0,
                trends_total=max(391, len(prices)),
                high=max(prices),
                low=min(prices),
                trade_date=trade_date,
                last_time=last_time,
                updated_at=datetime.now().strftime("%H:%M:%S"),
            )
        except Exception:
            continue
    return None


def _fetch_eastmoney_trend(
    secid: str,
    fallback_name: str,
    code: str,
    market: str,
) -> Optional[StockQuote]:
    url = (
        "https://push2.eastmoney.com/api/qt/stock/trends2/get"
        f"?secid={urllib.parse.quote(secid)}"
        "&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
        "&fields2=f51,f53,f56,f57,f58"
        "&ndays=1&iscr=0"
    )
    try:
        payload = _http_get_json(url, headers=EM_HEADERS, timeout=5.0, retries=1)
        data = payload.get("data")
        if not data:
            return None

        name = data.get("name") or fallback_name or code
        real_code = data.get("code") or code
        pre_close = float(data.get("preClose") or 0.0)
        decimal = max(2, min(3, int(data.get("decimal") or 2)))
        trends_total = int(data.get("trendsTotal") or 241)
        raw_trends = data.get("trends") or []

        prices: list[float] = []
        times: list[str] = []
        avg_prices: list[float] = []
        volumes: list[float] = []
        amounts: list[float] = []
        total_volume = 0.0
        total_amount = 0.0
        last_time = ""
        trade_date = ""
        running_sum = 0.0
        trim_cn_post_close = market not in ("港", "美")
        for item in raw_trends:
            parts = item.split(",")
            if len(parts) >= 2:
                try:
                    t_hhmm = parts[0].split(" ")[-1][:5] if " " in parts[0] else parts[0][:5]
                    if trim_cn_post_close and len(t_hhmm) == 5 and t_hhmm > "15:00":
                        continue
                    p = float(parts[1])
                    if p > 0:
                        prices.append(p)
                        running_sum += p
                        last_time = parts[0]
                        times.append(t_hhmm)
                        if not trade_date and len(parts[0]) >= 10:
                            digits = "".join(ch for ch in parts[0][:10] if ch.isdigit())
                            if len(digits) == 8:
                                trade_date = digits
                        v = max(0.0, float(parts[2])) if len(parts) >= 3 and parts[2] else 0.0
                        a = max(0.0, float(parts[3])) if len(parts) >= 4 and parts[3] else 0.0
                        avg_v = float(parts[4]) if len(parts) >= 5 and parts[4] else 0.0
                        if not (0.55 * p <= avg_v <= 1.85 * p):
                            avg_v = running_sum / len(prices)
                        avg_prices.append(avg_v)
                        volumes.append(v)
                        amounts.append(a)
                        total_volume += v
                        total_amount += a
                except ValueError:
                    continue

        price = prices[-1] if prices else pre_close
        change = price - pre_close if pre_close > 0 and price > 0 else 0.0
        change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0

        return StockQuote(
            secid=secid,
            code=real_code,
            name=name,
            market=market,
            pre_close=pre_close,
            price=price,
            change=change,
            change_pct=change_pct,
            decimal=decimal,
            trends=prices,
            times=times,
            avg_prices=avg_prices,
            volumes=volumes,
            amounts=amounts,
            total_volume=total_volume,
            total_amount=total_amount,
            last_minute_volume=volumes[-1] if volumes else 0.0,
            last_minute_amount=amounts[-1] if amounts else 0.0,
            trends_total=max(trends_total, len(prices), 1),
            high=max(prices) if prices else price,
            low=min(prices) if prices else price,
            trade_date=trade_date,
            last_time=last_time,
            updated_at=datetime.now().strftime("%H:%M:%S"),
        )
    except Exception:
        return None


def _load_ths_boards() -> list[tuple[str, str, str, str]]:
    """并发拉取并缓存同花顺全量行业板块(140+)与概念板块(360+)，附带拼音首字母索引"""
    global _THS_BOARD_CACHE
    if _THS_BOARD_CACHE:
        return _THS_BOARD_CACHE
    with _THS_BOARD_LOCK:
        if _THS_BOARD_CACHE:
            return _THS_BOARD_CACHE

        def _fetch_page(path: str, kind: str) -> list[tuple[str, str, str]]:
            items: list[tuple[str, str, str]] = []
            try:
                url = f"https://q.10jqka.com.cn/{path}/"
                html = _http_get_text(url, headers=THS_HEADERS, encoding="gbk", timeout=5.0, retries=1)
                for code, name in re.findall(r'code/(\d{6})/?[^>]*>([^<]+)<', html):
                    clean_name = name.strip()
                    if clean_name:
                        items.append((code, clean_name, kind))
            except Exception:
                pass
            return items

        pool = _get_pool()
        f_hy = pool.submit(_fetch_page, "thshy", "行业板块")
        f_gn = pool.submit(_fetch_page, "gn", "概念板块")
        boards: list[tuple[str, str, str, str]] = []
        seen: set[tuple[str, str]] = set()
        for fut in (f_hy, f_gn):
            for code, clean_name, kind in fut.result():
                if (code, kind) in seen:
                    continue
                seen.add((code, kind))
                boards.append((code, clean_name, kind, _pinyin_initials(clean_name)))
        if boards:
            _THS_BOARD_CACHE = boards
        return _THS_BOARD_CACHE


def get_cached_board_secid(secid: str) -> str:
    """若概念板块已解析过真实代码，直接返回 ths.88xxxx；否则返回原值（不发网络请求）。"""
    if not secid.startswith("ths_gn."):
        return secid
    gn_code = secid.split(".", 1)[1]
    mapped = _THS_GN_CODE_MAP.get(gn_code)
    return f"ths.{mapped}" if mapped else secid


def resolve_board_secid(secid: str) -> str:
    """将同花顺概念板块页面码 ths_gn.30xxxx 解析为真实指数分时代码 ths.88xxxx"""
    if not secid.startswith("ths_gn."):
        return secid
    gn_code = secid.split(".", 1)[1]
    if gn_code in _THS_GN_CODE_MAP:
        return f"ths.{_THS_GN_CODE_MAP[gn_code]}"
    try:
        url = f"https://q.10jqka.com.cn/gn/detail/code/{gn_code}/"
        html = _http_get_text(url, headers=THS_HEADERS, encoding="gbk", timeout=5.0, retries=1)
        candidates = list(dict.fromkeys(re.findall(r"88\d{4}", html)))
        for cand in candidates:
            test_u = f"https://d.10jqka.com.cn/v6/time/bk_{cand}/last.js"
            try:
                raw = _http_get_text(test_u, headers=THS_HEADERS, encoding="utf-8", timeout=3.0, retries=1)
                if raw:
                    _THS_GN_CODE_MAP[gn_code] = cand
                    return f"ths.{cand}"
            except Exception:
                continue
        if candidates:
            _THS_GN_CODE_MAP[gn_code] = candidates[0]
            return f"ths.{candidates[0]}"
    except Exception:
        pass
    return f"ths.{gn_code}"


def _fetch_ths_board_trend(
    secid: str,
    fallback_name: str,
    code: str,
) -> Optional[StockQuote]:
    real_secid = resolve_board_secid(secid)
    bk_code = real_secid.split(".", 1)[1] if "." in real_secid else code
    url = f"https://d.10jqka.com.cn/v6/time/bk_{bk_code}/last.js"
    try:
        raw = _http_get_text(url, headers=THS_HEADERS, encoding="utf-8", timeout=5.0, retries=1)
        start = raw.find("(")
        end = raw.rfind(")")
        if start < 0 or end <= start:
            return None
        payload = json.loads(raw[start + 1 : end])
        node = payload.get(f"bk_{bk_code}") or {}
        if not node:
            return None

        name = node.get("name") or fallback_name or bk_code
        pre_close = float(node.get("pre") or 0.0)
        trade_date = str(node.get("date") or "")[:8]
        data_str = node.get("data") or ""

        prices: list[float] = []
        times: list[str] = []
        volumes: list[float] = []
        amounts: list[float] = []
        total_amount = 0.0
        total_volume = 0.0
        last_time = ""

        for row in data_str.split(";"):
            if not row:
                continue
            parts = row.split(",")
            if len(parts) >= 2 and parts[1]:
                try:
                    t_str = parts[0]
                    p = float(parts[1])
                    amt = float(parts[2]) if len(parts) >= 3 and parts[2] else 0.0
                    vol = float(parts[4]) / 100.0 if len(parts) >= 5 and parts[4] else 0.0  # 股转手
                    if p > 0:
                        t_fmt = f"{t_str[:2]}:{t_str[2:]}" if len(t_str) == 4 else t_str
                        prices.append(p)
                        times.append(t_fmt)
                        amounts.append(max(0.0, amt))
                        volumes.append(max(0.0, vol))
                        total_amount += max(0.0, amt)
                        total_volume += max(0.0, vol)
                        last_time = t_fmt
                except ValueError:
                    continue

        if not prices:
            return None

        price = prices[-1]
        change = price - pre_close if pre_close > 0 else 0.0
        change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0
        avg_prices = _compute_intraday_vwap(prices, [], [], "板", secid)

        return StockQuote(
            secid=secid,
            code=bk_code,
            name=name,
            market="板",
            pre_close=pre_close,
            price=price,
            change=change,
            change_pct=change_pct,
            decimal=2,
            trends=prices,
            times=times,
            avg_prices=avg_prices,
            volumes=volumes,
            amounts=amounts,
            total_volume=total_volume,
            total_amount=total_amount,
            last_minute_volume=volumes[-1] if volumes else 0.0,
            last_minute_amount=amounts[-1] if amounts else 0.0,
            trends_total=max(241, len(prices)),
            high=max(prices),
            low=min(prices),
            trade_date=trade_date,
            last_time=last_time,
            updated_at=datetime.now().strftime("%H:%M:%S"),
        )
    except Exception:
        return None


def _fetch_sina_trend(
    secid: str,
    fallback_name: str,
    code: str,
    market: str,
) -> Optional[StockQuote]:
    """
    通过新浪分时 + 实时快照获取当日分时趋势（覆盖中证系列指数如 2.932000 中证2000，
    同时作为沪深北 A 股/ETF/指数在腾讯分时异常时的稳定兜底源）。
    """
    sina_sym = _secid_to_sina(secid)
    if not sina_sym:
        return None

    min_url = f"https://cn.finance.sina.com.cn/minline/getMinlineData?symbol={urllib.parse.quote(sina_sym)}&version=7.11.0&dpc=1"
    hq_url = f"https://hq.sinajs.cn/list={urllib.parse.quote(sina_sym)}"
    try:
        pool = _get_pool()
        f_min = pool.submit(_http_get_json, min_url, SINA_HEADERS, 4.5, 1)
        f_hq = pool.submit(_http_get_text, hq_url, SINA_HEADERS, "gbk", 4.0, 1)
        payload = f_min.result()
        try:
            hq_raw = f_hq.result()
        except Exception:
            hq_raw = ""
    except Exception:
        return None

    rows = ((payload.get("result") or {}).get("data")) or []
    if not isinstance(rows, list) or not rows:
        return None

    hq_parts: list[str] = []
    if hq_raw:
        q1 = hq_raw.find('"')
        q2 = hq_raw.rfind('"')
        if q1 >= 0 and q2 > q1:
            body = hq_raw[q1 + 1 : q2].strip()
            if body:
                hq_parts = body.split(",")

    name = (hq_parts[0].strip() if len(hq_parts) > 0 and hq_parts[0].strip() else "") or fallback_name or code
    pre_close = 0.0
    hq_price = 0.0
    hq_high = 0.0
    hq_low = 0.0
    hq_vol_lots = 0.0
    hq_amount = 0.0
    trade_date = ""

    def _safe_float(val: str) -> float:
        try:
            return float(val) if val else 0.0
        except ValueError:
            return 0.0

    if len(hq_parts) >= 10:
        pre_close = _safe_float(hq_parts[2])
        hq_price = _safe_float(hq_parts[3])
        hq_high = _safe_float(hq_parts[4])
        hq_low = _safe_float(hq_parts[5])
        hq_vol_lots = _safe_float(hq_parts[8]) / 100.0
        hq_amount = _safe_float(hq_parts[9])
    if len(hq_parts) > 30 and hq_parts[30]:
        digits = "".join(ch for ch in hq_parts[30] if ch.isdigit())
        if len(digits) >= 8:
            trade_date = digits[:8]

    is_idx = is_index_secid(secid, market, code)
    prices: list[float] = []
    times: list[str] = []
    raw_avgs: list[float] = []
    volumes: list[float] = []
    total_volume = 0.0
    last_time = ""
    decimal = 2
    running_sum = 0.0

    for row in rows:
        if not isinstance(row, dict):
            continue
        p_str = str(row.get("p") or "").strip()
        p = _safe_float(p_str)
        if p <= 0:
            continue
        if "." in p_str and len(p_str.split(".")[1]) >= 3 and p < 10:
            decimal = 3
        m_str = str(row.get("m") or "").strip()
        t_fmt = m_str[:5] if len(m_str) >= 5 else m_str
        # 剔除 15:00 之后的盘后定价平直尾段，保持全市场 A 股/ETF/指数时间轴严格对齐至 15:00
        if len(t_fmt) == 5 and t_fmt > "15:00":
            continue
        v_lots = max(0.0, _safe_float(str(row.get("v") or ""))) / 100.0
        prices.append(p)
        times.append(t_fmt)
        volumes.append(v_lots)
        total_volume += v_lots
        running_sum += p
        last_time = t_fmt

        avg_p = _safe_float(str(row.get("avg_p") or ""))
        if not is_idx and 0.55 * p <= avg_p <= 1.85 * p:
            raw_avgs.append(avg_p)
        else:
            raw_avgs.append(running_sum / len(prices))

    if not prices:
        return None

    if pre_close <= 0:
        pre_close = prices[0]
    price = hq_price if hq_price > 0 else prices[-1]
    prices[-1] = price
    change = price - pre_close if pre_close > 0 else 0.0
    change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0
    high_v = max(hq_high, max(prices)) if hq_high > 0 else max(prices)
    low_v = min(hq_low, min(prices)) if hq_low > 0 else min(prices)

    return StockQuote(
        secid=secid,
        code=code,
        name=name,
        market=market,
        pre_close=pre_close,
        price=price,
        change=change,
        change_pct=change_pct,
        decimal=decimal,
        trends=prices,
        times=times,
        avg_prices=raw_avgs,
        volumes=volumes,
        amounts=[],
        total_volume=max(total_volume, hq_vol_lots),
        total_amount=hq_amount,
        last_minute_volume=volumes[-1] if volumes else 0.0,
        last_minute_amount=0.0,
        trends_total=max(241, len(prices)),
        high=high_v,
        low=low_v,
        trade_date=trade_date,
        last_time=last_time,
        updated_at=datetime.now().strftime("%H:%M:%S"),
    )


def fetch_stock_trend(
    secid: str,
    fallback_name: str = "",
    fallback_code: str = "",
    fallback_market: str = "",
    preloaded_sh_payload: dict | None = None,
) -> StockQuote:
    market = fallback_market or infer_market_tag(secid)
    code = fallback_code or (secid.split(".", 1)[1] if "." in secid else secid)

    if secid.startswith("ths.") or secid.startswith("ths_gn."):
        bk_quote = _fetch_ths_board_trend(secid, fallback_name, code)
        if bk_quote is not None:
            return bk_quote
        return StockQuote(
            secid=secid,
            code=code,
            name=fallback_name or code,
            market="板",
            error="暂无板块数据",
        )

    tcode, is_us = _secid_to_tencent(secid)
    if tcode:
        quote = (
            _fetch_tencent_us(secid, tcode, fallback_name, code, market)
            if is_us
            else _fetch_tencent_ashare_hk(
                secid,
                tcode,
                fallback_name,
                code,
                market,
                preloaded_payload=preloaded_sh_payload if tcode == "sh000001" else None,
            )
        )
        if quote is not None:
            return quote

    sina_quote = _fetch_sina_trend(secid, fallback_name, code, market)
    if sina_quote is not None:
        return sina_quote

    em_quote = _fetch_eastmoney_trend(secid, fallback_name, code, market)
    if em_quote is not None:
        return em_quote

    return StockQuote(
        secid=secid,
        code=code,
        name=fallback_name or code,
        market=market,
        error="暂无数据",
    )


def _fetch_tencent_batch_qt(tcodes: list[str]) -> dict[str, list[str]]:
    """单次批量 HTTP 请求拉取多只标的的实时快照（qt.gtimg.cn）"""
    if not tcodes:
        return {}
    uniq = list(dict.fromkeys(tcodes))
    q = ",".join(urllib.parse.quote(c, safe=".") for c in uniq)
    url = f"https://qt.gtimg.cn/q={q}"
    txt = _http_get_text(url, headers=HEADERS, encoding="gbk", timeout=4.0, retries=1)
    parsed: dict[str, list[str]] = {}
    for line in txt.strip().splitlines():
        eq = line.find("=")
        if eq < 3:
            continue
        lhs = line[:eq].strip()
        if not lhs.startswith("v_"):
            continue
        key = lhs[2:]
        q1 = line.find('"', eq)
        q2 = line.rfind('"')
        if q1 < 0 or q2 <= q1:
            continue
        body = line[q1 + 1 : q2]
        if body:
            parsed[key] = body.split("~")
    return parsed


def _parse_day_series(payload: dict, tcode: str) -> list[tuple[str, list[str], list[float]]]:
    """解析 day/query 全部历史交易日，返回 [(YYYYMMDD, [HH:MM, ...], [cum_amt, ...]), ...]"""
    days = ((payload.get("data") or {}).get(tcode) or {}).get("data") or []
    out: list[tuple[str, list[str], list[float]]] = []
    for day_obj in days:
        if not isinstance(day_obj, dict):
            continue
        d_str = str(day_obj.get("date") or "")[:8]
        times: list[str] = []
        vals: list[float] = []
        for row in day_obj.get("data") or []:
            parts = row.split()
            if len(parts) >= 4:
                try:
                    t_raw = parts[0]
                    t_fmt = f"{t_raw[:2]}:{t_raw[2:]}" if len(t_raw) == 4 else t_raw
                    vals.append(float(parts[3]))
                    times.append(t_fmt)
                except ValueError:
                    continue
        if vals:
            out.append((d_str, times, vals))
    return out


def _parse_day_amounts(payload: dict, tcode: str) -> tuple[str, list[float], str, list[float]]:
    """返回 (day0_date, day0_vals, day1_date, day1_vals)，显式附带 YYYYMMDD 交易日期。"""
    series = _parse_day_series(payload, tcode)
    d0_date, _t0, d0_vals = series[0] if len(series) >= 1 else ("", [], [])
    d1_date, _t1, d1_vals = series[1] if len(series) >= 2 else ("", [], [])
    return d0_date, d0_vals, d1_date, d1_vals


def _extract_qt_amount_yuan(parts: list[str] | None, tcode: str = "") -> float:
    if parts and len(parts) > 37 and parts[37]:
        try:
            val = float(parts[37])
            # 港股 qt parts[37] 单位本身就是港元；A股/指数单位为万元
            if tcode.startswith("hk"):
                return val
            return val * 10000.0
        except ValueError:
            pass
    return 0.0


def _extract_qt_hms(parts: list[str] | None) -> tuple[str, int]:
    """从 qt.gtimg.cn parts[30] 提取 ('HH:MM', second) 用于精确同期对齐与秒级插值。"""
    if not parts or len(parts) <= 30 or not parts[30]:
        return "", 0
    digits = "".join(ch for ch in parts[30] if ch.isdigit())
    if len(digits) >= 14:
        hhmm = f"{digits[8:10]}:{digits[10:12]}"
        sec = min(59, max(0, int(digits[12:14])))
        return hhmm, sec
    return "", 0


def _merge_sh_sz_day(
    sh_times: list[str], sh_vals: list[float], sz_times: list[str], sz_vals: list[float]
) -> tuple[list[str], list[float]]:
    """按精确 HH:MM 时间戳对齐合并上证+深证累计成交额曲线。"""
    if not sh_vals or not sz_vals:
        return [], []
    if sh_times and sz_times and len(sh_times) == len(sh_vals) and len(sz_times) == len(sz_vals):
        sz_map = dict(zip(sz_times, sz_vals))
        merged_t: list[str] = []
        merged_v: list[float] = []
        for t, sv in zip(sh_times, sh_vals):
            zv = sz_map.get(t)
            if zv is not None:
                merged_t.append(t)
                merged_v.append(sv + zv)
        if merged_v:
            return merged_t, merged_v
    n = min(len(sh_vals), len(sz_vals))
    return (sh_times[:n] if sh_times else []), [sh_vals[i] + sz_vals[i] for i in range(n)]


def _compute_hist_ratios(
    sh_hist: list[tuple[str, list[str], list[float]]],
    sz_hist: list[tuple[str, list[str], list[float]]],
    ref_times: list[str],
) -> list[float]:
    """
    基于近 4 个完整历史交易日计算每一分钟累计成交额占全天成交额的平均比例曲线，
    避免单日（昨日上午/下午放缩量畸形）导致预测全天成交额偏离上千亿。
    """
    if not ref_times:
        return []
    day_ratio_maps: list[dict[str, float]] = []
    # 按日期匹配上证与深证完整历史日
    sz_by_date = {d: (ts, vs) for d, ts, vs in sz_hist}
    for d, sh_ts, sh_vs in sh_hist:
        sz_entry = sz_by_date.get(d)
        if not sz_entry:
            continue
        sz_ts, sz_vs = sz_entry
        m_ts, m_vs = _merge_sh_sz_day(sh_ts, sh_vs, sz_ts, sz_vs)
        if len(m_vs) < 200 or m_vs[-1] <= 0:
            continue
        full_v = m_vs[-1]
        day_ratio_maps.append({t: (v / full_v) for t, v in zip(m_ts, m_vs)})

    if not day_ratio_maps:
        return []

    ratios: list[float] = []
    prev_r = 0.0
    for t in ref_times:
        vals = [rm[t] for rm in day_ratio_maps if t in rm]
        if vals:
            r = sum(vals) / len(vals)
            prev_r = max(prev_r, r)
            ratios.append(min(1.0, prev_r))
        else:
            ratios.append(prev_r)
    if ratios:
        ratios[-1] = 1.0
    return ratios


def _calc_turnover_prediction(
    today_total: float,
    cur_time: str,
    cur_sec: int,
    n_today: int,
    yest_cum: list[float],
    yest_times: list[str],
    hist_ratios: list[float],
) -> tuple[float, float, float, float, float]:
    """
    精确计算 (yest_same_time, diff_same_time, pred_full, pred_diff, pred_pct)：
    1. 优先按 HH:MM 在昨日曲线中精确定位，并对当前分钟内秒数做线性插值（消除 5 秒刷新跨秒锯齿）；
    2. 全天预测优先使用近 4 日平均分时占比曲线（平滑单日早/午盘分布波动），开盘前 3 分钟温和阻尼防爆表。
    """
    ny = len(yest_cum)
    yest_full = yest_cum[-1] if yest_cum else 0.0
    if today_total <= 0 or ny == 0:
        return 0.0, 0.0, today_total, 0.0, 0.0

    # 定位当前分钟在昨日曲线中的索引
    idx = -1
    if cur_time and yest_times:
        try:
            idx = yest_times.index(cur_time)
        except ValueError:
            # 寻找 <= cur_time 的最近点
            for i, yt in enumerate(yest_times):
                if yt <= cur_time:
                    idx = i
                else:
                    break
    if idx < 0:
        idx = min(max(0, n_today - 1), ny - 1)

    # 盘中秒级平滑插值（仅在非收市末点且当前分钟未结束时）
    frac = 0.0
    if idx < ny - 1 and cur_sec > 0 and cur_time and cur_time not in ("11:30", "15:00"):
        frac = min(1.0, max(0.0, cur_sec / 60.0))

    yest_same = yest_cum[idx]
    if frac > 0.0 and idx + 1 < ny:
        yest_same = yest_cum[idx] + (yest_cum[idx + 1] - yest_cum[idx]) * frac

    diff_same = today_total - yest_same if yest_same > 0 else 0.0

    # 已收盘（到达 15:00 或曲线末点）直接等于当日实际总额
    if idx >= ny - 1 or (cur_time and cur_time >= "15:00"):
        pred_full = today_total
    else:
        # 优先使用昨日同期占比（yest_same / yest_full）做同比等比推算，保证预测放缩量方向与“较昨日同期增减”严格一致；
        # 仅在昨日同期值异常缺失时才回退历史均值占比。
        r_cur = 0.0
        if yest_full > 0 and yest_same > 0:
            r_cur = yest_same / yest_full
        elif hist_ratios and len(hist_ratios) == ny:
            r0 = hist_ratios[idx]
            r1 = hist_ratios[idx + 1] if idx + 1 < ny else 1.0
            r_cur = r0 + (r1 - r0) * frac

        if r_cur >= 0.995:
            pred_full = today_total
        elif r_cur >= 0.04:
            pred_full = today_total / r_cur
        elif r_cur > 0.0 and yest_full > 0:
            # 开盘前 3 分钟温和阻尼融合：避免 09:30 竞价单分钟放量预测出极端畸形数字
            w = r_cur / 0.04
            raw_pred = today_total / r_cur
            shift_pred = max(today_total, yest_full + diff_same)
            pred_full = w * raw_pred + (1.0 - w) * shift_pred
        else:
            pred_full = today_total

    pred_diff = (pred_full - yest_full) if yest_full > 0 else 0.0
    pred_pct = (pred_diff / yest_full * 100.0) if yest_full > 0 else 0.0
    return yest_same, diff_same, pred_full, pred_diff, pred_pct


def _build_turnover(
    sh_times: list[str],
    sh_t: list[float],
    sz_times: list[str],
    sz_t: list[float],
    yest_times: list[str],
    yest_cum: list[float],
    hist_ratios: list[float],
    sh_rt: float,
    sz_rt: float,
    bj_rt: float,
    cur_qt_hhmm: str = "",
    cur_qt_sec: int = 0,
    trade_date: str = "",
) -> MarketTurnover:
    today_times, today_cum = _merge_sh_sz_day(sh_times, sh_t, sz_times, sz_t)
    n = len(today_cum)

    sh_amt = max(sh_t[-1] if sh_t else 0.0, sh_rt)
    sz_amt = max(sz_t[-1] if sz_t else 0.0, sz_rt)
    today_total = max(today_cum[-1] if today_cum else 0.0, sh_amt + sz_amt)
    if today_cum and today_total > today_cum[-1]:
        today_cum[-1] = today_total

    cur_time = cur_qt_hhmm or (today_times[-1] if today_times else "")
    yest_same, diff_same, pred_full, pred_diff, pred_pct = _calc_turnover_prediction(
        today_total=today_total,
        cur_time=cur_time,
        cur_sec=cur_qt_sec,
        n_today=n,
        yest_cum=yest_cum,
        yest_times=yest_times,
        hist_ratios=hist_ratios,
    )
    yest_full = yest_cum[-1] if yest_cum else 0.0

    return MarketTurnover(
        today_cum=today_cum,
        today_times=today_times,
        yest_cum=list(yest_cum),
        yest_times=list(yest_times),
        hist_ratios=list(hist_ratios),
        today_total=today_total,
        yest_same_time=yest_same,
        yest_full=yest_full,
        diff_same_time=diff_same,
        pred_full=pred_full,
        pred_diff=pred_diff,
        pred_pct=pred_pct,
        sh_amount=sh_amt,
        sz_amount=sz_amt,
        bj_amount=bj_rt,
        trade_date=trade_date,
        updated_at=datetime.now().strftime("%H:%M:%S"),
    )


def fetch_all_trends(stock_items: list[dict]) -> dict[str, StockQuote]:
    results: dict[str, StockQuote] = {}
    if not stock_items:
        return results
    pool = _get_pool()
    future_map = {
        pool.submit(
            fetch_stock_trend,
            item["secid"],
            item.get("name", ""),
            item.get("code", ""),
            item.get("market", ""),
        ): item["secid"]
        for item in stock_items
    }
    for fut in as_completed(future_map):
        secid = future_map[fut]
        try:
            results[secid] = fut.result()
        except Exception as exc:
            results[secid] = StockQuote(
                secid=secid,
                code=secid,
                name=secid,
                market=infer_market_tag(secid),
                error=str(exc),
            )
    return results


def _parse_minute_amounts(payload: dict, tcode: str) -> tuple[str, list[str], list[float]]:
    data_obj = ((payload.get("data") or {}).get(tcode) or {}).get("data") or {}
    d_str = str(data_obj.get("date") or "")[:8]
    raw = data_obj.get("data") or []
    times: list[str] = []
    vals: list[float] = []
    for row in raw:
        parts = row.split()
        if len(parts) >= 4:
            try:
                t_raw = parts[0]
                t_fmt = f"{t_raw[:2]}:{t_raw[2:]}" if len(t_raw) == 4 else t_raw
                vals.append(float(parts[3]))
                times.append(t_fmt)
            except ValueError:
                continue
    return d_str, times, vals


def _fetch_index_turnover_payload(tcode: str, prefer_minute: bool) -> tuple[dict, bool]:
    """返回 (payload, is_day_api)。优先单日 minute/query，若无分时数据（如盘前/休市/501冷却）自动回退 day/query。"""
    global _MINUTE_API_FAIL_UNTIL
    if prefer_minute and time.monotonic() >= _MINUTE_API_FAIL_UNTIL:
        try:
            pl = _http_get_json(
                f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={tcode}",
                timeout=5.0,
                retries=1,
            )
            _d, _ts, vals = _parse_minute_amounts(pl, tcode)
            if vals:
                return pl, False
        except Exception as exc:
            if any(tag in str(exc) for tag in ("HTTP 501", "HTTP 403", "HTTP 502", "HTTP 503")):
                _MINUTE_API_FAIL_UNTIL = time.monotonic() + 300.0
    pl = _http_get_json(
        f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={tcode}",
        timeout=5.0,
        retries=2,
    )
    return pl, True


def _get_cached_turnover_refs(today_yyyymmdd: str) -> tuple[list[float], list[str], list[float]]:
    if _YEST_TURNOVER_CACHE.get("trade_date") == today_yyyymmdd and _YEST_TURNOVER_CACHE.get("yest_cum"):
        return (
            _YEST_TURNOVER_CACHE["yest_cum"],  # type: ignore[return-value]
            _YEST_TURNOVER_CACHE["yest_times"],  # type: ignore[return-value]
            _YEST_TURNOVER_CACHE["hist_ratios"],  # type: ignore[return-value]
        )
    return [], [], []


def _assemble_turnover_from_payloads(
    sh_payload: dict,
    sh_is_day: bool,
    sz_payload: dict,
    sz_is_day: bool,
    qt_map: dict[str, list[str]],
    today_yyyymmdd: str,
    cached_yest: list[float],
    cached_yest_times: list[str],
    cached_hist_ratios: list[float],
) -> MarketTurnover:
    if sh_is_day:
        sh_series = _parse_day_series(sh_payload, "sh000001")
        sh_date, sh_times, sh_t = sh_series[0] if sh_series else ("", [], [])
        sh_hist = sh_series[1:]
    else:
        sh_date, sh_times, sh_t = _parse_minute_amounts(sh_payload, "sh000001")
        sh_hist = []

    if sz_is_day:
        sz_series = _parse_day_series(sz_payload, "sz399001")
        sz_date, sz_times, sz_t = sz_series[0] if sz_series else ("", [], [])
        sz_hist = sz_series[1:]
    else:
        sz_date, sz_times, sz_t = _parse_minute_amounts(sz_payload, "sz399001")
        sz_hist = []

    trade_date = sh_date or sz_date

    if sh_hist and sz_hist:
        _yd_sh, sh_y_ts, sh_y_vs = sh_hist[0]
        _yd_sz, sz_y_ts, sz_y_vs = sz_hist[0]
        yest_times, yest_cum = _merge_sh_sz_day(sh_y_ts, sh_y_vs, sz_y_ts, sz_y_vs)
        hist_ratios = _compute_hist_ratios(sh_hist, sz_hist, yest_times)
        # 仅当 day[0] 确认为今日交易数据时，才把 day[1](真·昨日)与近4日分时占比写入当日缓存；
        # 盘前(9:30前)或休市日 day[0] 还是昨天、day[1] 是前天，绝不污染今日缓存！
        if sh_date == today_yyyymmdd and sz_date == today_yyyymmdd and yest_cum:
            _YEST_TURNOVER_CACHE["trade_date"] = today_yyyymmdd
            _YEST_TURNOVER_CACHE["yest_cum"] = yest_cum
            _YEST_TURNOVER_CACHE["yest_times"] = yest_times
            _YEST_TURNOVER_CACHE["hist_ratios"] = hist_ratios
    else:
        yest_cum = cached_yest
        yest_times = cached_yest_times
        hist_ratios = cached_hist_ratios

    # 只有 qt 快照与分时属于同一交易日时才叠加实时额与时间戳，防止跨日混用
    sh_qt = qt_map.get("sh000001")
    sz_qt = qt_map.get("sz399001")
    bj_qt = qt_map.get("bj899050")
    sh_qt_date = _extract_qt_trade_date(sh_qt)
    sz_qt_date = _extract_qt_trade_date(sz_qt)
    same_sh = not trade_date or not sh_qt_date or sh_qt_date == trade_date
    same_sz = not trade_date or not sz_qt_date or sz_qt_date == trade_date
    sh_rt = _extract_qt_amount_yuan(sh_qt, "sh000001") if same_sh else 0.0
    sz_rt = _extract_qt_amount_yuan(sz_qt, "sz399001") if same_sz else 0.0
    bj_rt = _extract_qt_amount_yuan(bj_qt, "bj899050") if (not trade_date or not _extract_qt_trade_date(bj_qt) or _extract_qt_trade_date(bj_qt) == trade_date) else 0.0
    cur_qt_hhmm, cur_qt_sec = _extract_qt_hms(sh_qt) if same_sh else ("", 0)

    return _build_turnover(
        sh_times=sh_times,
        sh_t=sh_t,
        sz_times=sz_times,
        sz_t=sz_t,
        yest_times=yest_times,
        yest_cum=yest_cum,
        hist_ratios=hist_ratios,
        sh_rt=sh_rt,
        sz_rt=sz_rt,
        bj_rt=bj_rt,
        cur_qt_hhmm=cur_qt_hhmm,
        cur_qt_sec=cur_qt_sec,
        trade_date=trade_date,
    )


def fetch_market_turnover() -> MarketTurnover:
    """获取沪深两市（上证+深证）今日 vs 昨日累计成交额双曲线、较昨日同期增减与近4日节奏预测全天成交额"""
    pool = _get_pool()
    today_yyyymmdd = datetime.now().strftime("%Y%m%d")
    cached_yest, cached_yest_times, cached_hist_ratios = _get_cached_turnover_refs(today_yyyymmdd)
    prefer_minute = bool(cached_yest and cached_hist_ratios)

    try:
        f_sh = pool.submit(_fetch_index_turnover_payload, "sh000001", prefer_minute)
        f_sz = pool.submit(_fetch_index_turnover_payload, "sz399001", prefer_minute)
        f_qt = pool.submit(_fetch_tencent_batch_qt, ["sh000001", "sz399001", "bj899050"])

        sh_payload, sh_is_day = f_sh.result()
        sz_payload, sz_is_day = f_sz.result()
        try:
            qt_map = f_qt.result()
        except Exception:
            qt_map = {}

        return _assemble_turnover_from_payloads(
            sh_payload,
            sh_is_day,
            sz_payload,
            sz_is_day,
            qt_map,
            today_yyyymmdd,
            cached_yest,
            cached_yest_times,
            cached_hist_ratios,
        )
    except Exception as exc:
        return MarketTurnover(error=str(exc))


def fetch_dashboard_data(
    stock_items: list[dict],
    fetch_turnover: bool = True,
    cached_quotes: dict[str, StockQuote] | None = None,
    cached_turnover: MarketTurnover | None = None,
    full_trend_refresh: bool = True,
) -> tuple[dict[str, StockQuote], MarketTurnover | None]:
    """
    统一并发刷新入口：
    - 全量模式（首次启动 / 每分钟跨分 / 手动刷新）：并发拉取所有标的分时 + 两市成交额，且自动复用 sh000001 请求，避免重复抓取；
    - 轻量快照模式（5 秒高频心跳）：一次批量请求 qt.gtimg.cn 更新所有标的（含美股）现价/涨跌幅与两市实时成交额，自动检测跨日清零。
    """
    pool = _get_pool()
    cached_quotes = cached_quotes or {}
    today_yyyymmdd = datetime.now().strftime("%Y%m%d")

    if not full_trend_refresh:
        # 轻量快照模式：单次批量 qt.gtimg.cn + 仅对同花顺板块或无缓存标的走分时
        qt_tcodes: list[str] = []
        secid_to_qt_key: dict[str, str] = {}
        fallback_items: list[dict] = []

        for item in stock_items:
            secid = item["secid"]
            prev = cached_quotes.get(secid)
            tcode, _is_us = _secid_to_tencent(secid)
            if (
                prev is not None
                and not prev.error
                and prev.trends
                and tcode
                and not secid.startswith(("ths.", "ths_gn."))
            ):
                qt_key = _tcode_for_qt(tcode)
                secid_to_qt_key[secid] = qt_key
                qt_tcodes.append(qt_key)
            else:
                fallback_items.append(item)

        need_turnover_fast = (
            fetch_turnover
            and cached_turnover is not None
            and not cached_turnover.error
            and bool(cached_turnover.today_cum)
        )
        if need_turnover_fast:
            qt_tcodes.extend(["sh000001", "sz399001", "bj899050"])

        f_qt = pool.submit(_fetch_tencent_batch_qt, qt_tcodes) if qt_tcodes else None
        f_turnover_full = (
            pool.submit(fetch_market_turnover)
            if (fetch_turnover and not need_turnover_fast)
            else None
        )
        fb_futs = {
            pool.submit(
                fetch_stock_trend,
                item["secid"],
                item.get("name", ""),
                item.get("code", ""),
                item.get("market", ""),
            ): item["secid"]
            for item in fallback_items
        }

        qt_map: dict[str, list[str]] = {}
        if f_qt is not None:
            try:
                qt_map = f_qt.result()
            except Exception:
                qt_map = {}

        now_hms = datetime.now().strftime("%H:%M:%S")
        results: dict[str, StockQuote] = {}
        rollover_futs: dict = {}

        for item in stock_items:
            secid = item["secid"]
            qt_key = secid_to_qt_key.get(secid)
            if not qt_key:
                continue
            prev = cached_quotes[secid]
            parts = qt_map.get(qt_key)
            if parts and len(parts) > 4:
                qt_date = _extract_qt_trade_date(parts)
                qt_hhmm, _ = _extract_qt_hms(parts)
                is_cn_hk_preopen = (
                    qt_key.startswith(("sh", "sz", "bj", "hk"))
                    and bool(qt_hhmm)
                    and qt_hhmm < "09:30"
                )
                # 跨日检测：仅在正式开盘(>=09:30)或美股跨日时走全量分时，避免 09:25-09:29 集合竞价阶段每 5 秒反复重拉昨日分时
                if qt_date and prev.trade_date and qt_date != prev.trade_date:
                    if is_cn_hk_preopen:
                        results[secid] = prev
                        continue
                    rollover_futs[
                        pool.submit(
                            fetch_stock_trend,
                            secid,
                            item.get("name", ""),
                            item.get("code", ""),
                            item.get("market", ""),
                        )
                    ] = secid
                    continue
                try:
                    price = float(parts[3]) if parts[3] else prev.price
                    pre_close = float(parts[4]) if parts[4] else prev.pre_close
                    if price > 0:
                        change = price - pre_close if pre_close > 0 else 0.0
                        change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0
                        new_trends = list(prev.trends)
                        if new_trends:
                            new_trends[-1] = price
                        total_amt = prev.total_amount
                        if not qt_key.startswith("us"):
                            qt_amt = _extract_qt_amount_yuan(parts, tcode=qt_key)
                            if qt_amt > 0:
                                total_amt = qt_amt
                        total_vol = prev.total_volume
                        if len(parts) > 36 and parts[36]:
                            try:
                                v_val = float(parts[36])
                                if v_val > 0:
                                    total_vol = v_val
                            except ValueError:
                                pass
                        high_v = max(prev.high, price) if prev.high > 0 else price
                        low_v = min(prev.low, price) if prev.low > 0 else price
                        if len(parts) > 34:
                            try:
                                qh = float(parts[33]) if parts[33] else 0.0
                                ql = float(parts[34]) if parts[34] else 0.0
                                if qh > 0:
                                    high_v = max(qh, price)
                                if ql > 0:
                                    low_v = min(ql, price)
                            except ValueError:
                                pass
                        results[secid] = replace(
                            prev,
                            name=parts[1] or prev.name,
                            pre_close=pre_close,
                            price=price,
                            change=change,
                            change_pct=change_pct,
                            trends=new_trends,
                            high=high_v,
                            low=low_v,
                            total_volume=total_vol,
                            total_amount=total_amt,
                            trade_date=qt_date or prev.trade_date,
                            updated_at=now_hms,
                        )
                        continue
                except ValueError:
                    pass
            results[secid] = prev

        for fut_map in (fb_futs, rollover_futs):
            for fut, secid in fut_map.items():
                try:
                    results[secid] = fut.result()
                except Exception as exc:
                    results[secid] = StockQuote(
                        secid=secid,
                        code=secid,
                        name=secid,
                        market=infer_market_tag(secid),
                        error=str(exc),
                    )

        turnover_res: MarketTurnover | None = None
        if fetch_turnover:
            sh_qt = qt_map.get("sh000001")
            sh_qt_date = _extract_qt_trade_date(sh_qt)
            sh_qt_hhmm, _ = _extract_qt_hms(sh_qt)
            sh_preopen = bool(sh_qt_hhmm) and sh_qt_hhmm < "09:30"
            turnover_rolled_over = (
                need_turnover_fast
                and cached_turnover is not None
                and bool(sh_qt_date)
                and bool(cached_turnover.trade_date)
                and sh_qt_date != cached_turnover.trade_date
                and not sh_preopen
            )
            if turnover_rolled_over:
                turnover_res = fetch_market_turnover()
            elif (
                need_turnover_fast
                and cached_turnover is not None
                and sh_preopen
                and bool(sh_qt_date)
                and bool(cached_turnover.trade_date)
                and sh_qt_date != cached_turnover.trade_date
            ):
                turnover_res = cached_turnover
            elif need_turnover_fast and cached_turnover is not None:
                sh_rt = _extract_qt_amount_yuan(sh_qt, "sh000001")
                sz_rt = _extract_qt_amount_yuan(qt_map.get("sz399001"), "sz399001")
                bj_rt = _extract_qt_amount_yuan(qt_map.get("bj899050"), "bj899050")
                sh_amt = max(cached_turnover.sh_amount, sh_rt) if sh_rt > 0 else cached_turnover.sh_amount
                sz_amt = max(cached_turnover.sz_amount, sz_rt) if sz_rt > 0 else cached_turnover.sz_amount
                today_cum = list(cached_turnover.today_cum)
                today_total = max(cached_turnover.today_total, sh_amt + sz_amt)
                if today_cum and today_total > today_cum[-1]:
                    today_cum[-1] = today_total
                cur_qt_hhmm, cur_qt_sec = _extract_qt_hms(sh_qt)
                cur_time = cur_qt_hhmm or (cached_turnover.today_times[-1] if cached_turnover.today_times else "")
                yest_same, diff_same, pred_full, pred_diff, pred_pct = _calc_turnover_prediction(
                    today_total=today_total,
                    cur_time=cur_time,
                    cur_sec=cur_qt_sec,
                    n_today=len(today_cum),
                    yest_cum=cached_turnover.yest_cum,
                    yest_times=cached_turnover.yest_times,
                    hist_ratios=cached_turnover.hist_ratios,
                )
                turnover_res = replace(
                    cached_turnover,
                    today_cum=today_cum,
                    today_total=today_total,
                    yest_same_time=yest_same,
                    diff_same_time=diff_same,
                    pred_full=pred_full,
                    pred_diff=pred_diff,
                    pred_pct=pred_pct,
                    sh_amount=sh_amt,
                    sz_amount=sz_amt,
                    bj_amount=bj_rt or cached_turnover.bj_amount,
                    updated_at=now_hms,
                )
            elif f_turnover_full is not None:
                try:
                    turnover_res = f_turnover_full.result()
                except Exception as exc:
                    turnover_res = MarketTurnover(error=str(exc))

        return results, turnover_res

    # ---- 全量刷新模式：所有标的与两市成交额并发执行，且复用 sh000001 请求 ----
    has_sse = any(item["secid"] == SSE_SECID for item in stock_items)
    cached_yest, cached_yest_times, cached_hist_ratios = _get_cached_turnover_refs(today_yyyymmdd)
    need_yest_days = fetch_turnover and not (cached_yest and cached_hist_ratios)

    f_sh_shared = None
    f_sz_turnover = None
    f_qt_turnover = None
    if fetch_turnover:
        prefer_minute = not need_yest_days
        f_sh_shared = pool.submit(_fetch_index_turnover_payload, "sh000001", prefer_minute)
        f_sz_turnover = pool.submit(_fetch_index_turnover_payload, "sz399001", prefer_minute)
        f_qt_turnover = pool.submit(_fetch_tencent_batch_qt, ["sh000001", "sz399001", "bj899050"])

    stock_futs = {}
    sse_item: dict | None = None
    for item in stock_items:
        if fetch_turnover and has_sse and item["secid"] == SSE_SECID:
            sse_item = item
            continue
        stock_futs[
            pool.submit(
                fetch_stock_trend,
                item["secid"],
                item.get("name", ""),
                item.get("code", ""),
                item.get("market", ""),
            )
        ] = item["secid"]

    results = {}
    for fut in as_completed(stock_futs):
        secid = stock_futs[fut]
        try:
            results[secid] = fut.result()
        except Exception as exc:
            results[secid] = StockQuote(
                secid=secid,
                code=secid,
                name=secid,
                market=infer_market_tag(secid),
                error=str(exc),
            )

    turnover_out: MarketTurnover | None = None
    if fetch_turnover and f_sh_shared is not None and f_sz_turnover is not None and f_qt_turnover is not None:
        sh_payload: dict | None = None
        sh_is_day = True
        try:
            sh_payload, sh_is_day = f_sh_shared.result()
            sz_payload, sz_is_day = f_sz_turnover.result()
            try:
                qt_map = f_qt_turnover.result()
            except Exception:
                qt_map = {}

            turnover_out = _assemble_turnover_from_payloads(
                sh_payload,
                sh_is_day,
                sz_payload,
                sz_is_day,
                qt_map,
                today_yyyymmdd,
                cached_yest,
                cached_yest_times,
                cached_hist_ratios,
            )
        except Exception as exc:
            turnover_out = MarketTurnover(error=str(exc))

        if sse_item is not None:
            parsed_sse = None
            if sh_payload is not None:
                parsed_sse = _parse_tencent_day_payload(
                    sh_payload,
                    SSE_SECID,
                    "sh000001",
                    sse_item.get("name", "上证指数"),
                    sse_item.get("code", "000001"),
                    sse_item.get("market", "A"),
                    is_day_api=sh_is_day,
                )
            results[SSE_SECID] = (
                parsed_sse
                if parsed_sse is not None
                else fetch_stock_trend(
                    SSE_SECID,
                    sse_item.get("name", ""),
                    sse_item.get("code", ""),
                    sse_item.get("market", ""),
                )
            )

    return results, turnover_out


def _fetch_tencent_smartbox(kw: str) -> list[tuple[SearchResult, str]]:
    """调用腾讯财经 Smartbox 搜索接口（支持代码、名称、拼音首字母缩写、ETF、指数、港美股）"""
    url = f"https://smartbox.gtimg.cn/s3/?v=2&q={urllib.parse.quote(kw)}&t=all"
    try:
        raw = _http_get_text(url, headers=HEADERS, encoding="utf-8", timeout=4.0, retries=1)
    except Exception:
        return []
    q1 = raw.find('"')
    q2 = raw.rfind('"')
    if q1 < 0 or q2 <= q1:
        return []
    body = raw[q1 + 1 : q2].strip()
    if not body or body == "N":
        return []

    items: list[tuple[SearchResult, str]] = []
    for entry in body.split("^"):
        parts = entry.split("~")
        if len(parts) < 5:
            continue
        mkt_raw, code_raw, name_raw, py_raw, kind_raw = (
            parts[0].lower(),
            parts[1],
            parts[2],
            parts[3].lower(),
            parts[4].upper(),
        )
        try:
            name = name_raw.encode("utf-8").decode("unicode_escape")
        except Exception:
            name = name_raw

        secid = ""
        code = code_raw
        market = "A"
        type_name = kind_raw

        if mkt_raw == "sh":
            secid = f"1.{code}"
            if kind_raw in ("ETF", "LOF", "JJ") or _is_cn_etf_or_fund(secid, name):
                market = "基"
                type_name = "ETF" if ("ETF" in name.upper() or kind_raw == "ETF") else ("LOF" if "LOF" in name.upper() else "基金")
            elif kind_raw == "ZS":
                market, type_name = "指", "指数"
            else:
                market, type_name = "A", "沪A"
        elif mkt_raw == "sz":
            secid = f"0.{code}"
            if kind_raw in ("ETF", "LOF", "JJ") or _is_cn_etf_or_fund(secid, name):
                market = "基"
                type_name = "ETF" if ("ETF" in name.upper() or kind_raw == "ETF") else ("LOF" if "LOF" in name.upper() else "基金")
            elif kind_raw == "ZS":
                market, type_name = "指", "指数"
            else:
                market, type_name = "A", "深A"
        elif mkt_raw == "bj":
            secid = f"0.{code}"
            market, type_name = "A", "北A"
        elif mkt_raw == "hk":
            secid = f"116.{code}"
            market = "港"
            type_name = "港股ETF" if kind_raw in ("ETF", "JJ") else "港股"
        elif mkt_raw == "us":
            # 过滤粉单/OTC (.ps)，保留主流纳斯达克/纽交所/美交所
            c_up = code_raw.upper()
            if c_up.endswith(".PS"):
                continue
            if "." in c_up:
                base, sfx = c_up.rsplit(".", 1)
                prefix = {"OQ": "105", "N": "106", "AM": "107"}.get(sfx, "105")
                code = base
                secid = f"{prefix}.{base}"
                _RESOLVED_TCODE_MAP[secid] = f"us{base}.{sfx}"
            else:
                code = c_up
                secid = f"105.{c_up}"
            market, type_name = "美", "美股"
        else:
            continue

        if kind_raw in ("ZQ", "QZ", "QH", "HG"):  # 跳过债券/权证/期货/回购
            continue

        items.append(
            (
                SearchResult(
                    secid=secid,
                    code=code,
                    name=name,
                    market=market,
                    type_name=type_name,
                ),
                py_raw,
            )
        )
    return items


def search_stocks(keyword: str, limit: int = 15) -> list[SearchResult]:
    kw = keyword.strip()
    if not kw:
        return []
    kw_lower = kw.lower()

    pool = _get_pool()
    # 三引擎并发：同花顺行业/概念板块（含首字母缩写） + 腾讯 Smartbox + 东方财富 Suggest
    f_boards = pool.submit(_load_ths_boards)
    f_tx = pool.submit(_fetch_tencent_smartbox, kw)

    em_url = (
        "https://searchapi.eastmoney.com/api/suggest/get"
        f"?input={urllib.parse.quote(kw)}"
        f"&type=14&token={SEARCH_TOKEN}&count={max(limit, 15)}"
    )

    def _fetch_em_suggest() -> list[dict]:
        try:
            payload = _http_get_json(em_url, headers=EM_HEADERS, timeout=4.5, retries=1)
            return (payload.get("QuotationCodeTable") or {}).get("Data") or []
        except Exception:
            return []

    f_em = pool.submit(_fetch_em_suggest)
    boards = f_boards.result()
    tx_items = f_tx.result()
    em_rows = f_em.result()

    # 1. 匹配同花顺行业/概念板块（支持中文名、6位代码、拼音首字母缩写）
    exact_boards: list[tuple[str, str, str]] = []
    prefix_boards: list[tuple[str, str, str]] = []
    partial_boards: list[tuple[str, str, str]] = []
    for b_code, b_name, b_kind, b_init in boards:
        nl = b_name.lower()
        if nl == kw_lower or b_code == kw or (b_init and b_init == kw_lower):
            exact_boards.append((b_code, b_name, b_kind))
        elif (b_init and b_init.startswith(kw_lower)) or nl.startswith(kw_lower):
            prefix_boards.append((b_code, b_name, b_kind))
        elif kw_lower in nl or kw in b_code or (len(kw_lower) >= 2 and b_init and kw_lower in b_init):
            partial_boards.append((b_code, b_name, b_kind))

    def _board_sort_key(item: tuple[str, str, str]) -> tuple[int, int]:
        return (0 if item[2] == "行业板块" else 1, len(item[1]))

    matched_boards = (
        sorted(exact_boards, key=_board_sort_key)
        + sorted(prefix_boards, key=_board_sort_key)
        + sorted(partial_boards, key=_board_sort_key)
    )

    # 2. 合并腾讯 Smartbox 与东方财富结果（按相关性打分，确保精确代码/名称/首字母如 kc50/588710 排最前）
    candidates: list[tuple[int, int, SearchResult]] = []
    seen: set[str] = set()
    seq = 0

    def _add_candidate(res: SearchResult, py: str = "", source_rank: int = 0) -> None:
        nonlocal seq
        if not res.secid or res.secid in seen:
            return
        seen.add(res.secid)
        code_l = res.code.lower()
        name_l = res.name.lower()
        py_l = py.lower() if py else _pinyin_initials(res.name)

        if code_l == kw_lower or name_l == kw_lower or (py_l and py_l == kw_lower):
            score = 0  # 精确命中代码 / 名称 / 完整缩写（如 588710、kc50->科创50、gzmt->贵州茅台）
        elif code_l.startswith(kw_lower) or name_l.startswith(kw_lower) or (py_l and py_l.startswith(kw_lower)):
            score = 1  # 前缀命中（如 kc50 -> 科创50ETF华夏）
        else:
            score = 2  # 包含命中

        # 板块若非精确命中，排在精确/前缀股票ETF之后以免挤占常规标的
        if res.market == "板" and score > 0:
            score = 2
        candidates.append((score * 10 + source_rank, seq, res))
        seq += 1

    # 先加入精确/前缀命中的板块（最多 4 个，避免占满列表）
    for b_code, b_name, b_kind in matched_boards[:4]:
        sid = f"ths.{b_code}" if b_kind == "行业板块" else f"ths_gn.{b_code}"
        _add_candidate(
            SearchResult(
                secid=sid,
                code=b_code,
                name=b_name,
                market="板",
                type_name=b_kind,
            ),
            source_rank=1,
        )

    # 腾讯 Smartbox 结果（对中文缩写、ETF、指数、A/港/美股匹配质量极高）
    for res, py in tx_items:
        _add_candidate(res, py=py, source_rank=0)

    # 东方财富 Suggest 结果（补充北交所、更多 ETF / 基金 / 指数 / 美股）
    allowed_classify = {"AStock", "UsStock", "HK", "Index", "Fund", "ETF"}
    for row in em_rows:
        quote_id = row.get("QuoteID") or ""
        if not quote_id or quote_id in seen:
            continue
        classify = row.get("Classify") or ""
        type_name = row.get("SecurityTypeName") or ""
        if classify and classify not in allowed_classify:
            if not any(k in type_name for k in ("沪", "深", "北", "港", "美", "指数", "ETF", "基金")):
                continue
        if "债" in type_name or "回购" in type_name:
            continue
        # 过滤无实时分时数据源的场外基金（如 150.xxxxxx）及不支持市场代码，避免添加后永久空白
        tcode_chk, _ = _secid_to_tencent(quote_id)
        if not tcode_chk and not _secid_to_sina(quote_id):
            continue
        em_name = row.get("Name") or ""
        res = SearchResult(
            secid=quote_id,
            code=row.get("Code") or "",
            name=em_name,
            market=infer_market_tag(quote_id, type_name, em_name),
            type_name=type_name or classify,
        )
        _add_candidate(res, py=(row.get("PinYin") or ""), source_rank=2)

    candidates.sort(key=lambda x: (x[0], x[1]))
    return [res for _, _, res in candidates[:limit]]
