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

SEARCH_TOKEN = "D43BF722C8E33BDC906FB84D85E326E8"
SSE_SECID = "1.000001"

_THS_BOARD_CACHE: list[tuple[str, str, str, str]] = []  # (code, name, kind, initials)
_THS_BOARD_LOCK = threading.Lock()
_THS_GN_CODE_MAP: dict[str, str] = {}  # 30xxxx -> 88xxxx
_RESOLVED_TCODE_MAP: dict[str, str] = {}  # secid -> confirmed tencent code

# 复用常驻线程池，避免每 5 秒反复创建/销毁线程
_FETCH_POOL: ThreadPoolExecutor | None = None
_FETCH_POOL_LOCK = threading.Lock()

# 线程本地 HTTPS/HTTP Keep-Alive 连接缓存 + 懒加载全局标准 ALPN SSL 上下文
_TLS_LOCAL = threading.local()
_HAS_SYSTEM_PROXY: bool | None = None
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
    "钴": "g", "硅": "g", "光伏": "g", "钼": "m", "钛": "t",
    "镓": "j", "锗": "z", "钨": "w", "镍": "n", "锑": "t",
    "铟": "y", "锆": "g", "铂": "b", "钯": "b", "铑": "l",
    "医药": "y", "鑫": "x", "昱": "y", "泓": "h", "睿": "r",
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

# 昨日两市累计成交额曲线缓存（同一自然日内不变，无需每 5 秒重复解析）
_YEST_TURNOVER_CACHE: dict[str, object] = {
    "date": "",
    "yest_cum": [],
}


def _get_pool() -> ThreadPoolExecutor:
    global _FETCH_POOL
    if _FETCH_POOL is None:
        with _FETCH_POOL_LOCK:
            if _FETCH_POOL is None:
                _FETCH_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="market-fetch")
    return _FETCH_POOL


def _has_proxy() -> bool:
    global _HAS_SYSTEM_PROXY
    if _HAS_SYSTEM_PROXY is None:
        try:
            proxies = urllib.request.getproxies()
            _HAS_SYSTEM_PROXY = bool(proxies.get("http") or proxies.get("https"))
        except Exception:
            _HAS_SYSTEM_PROXY = False
    return _HAS_SYSTEM_PROXY


def _get_conn(scheme: str, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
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
    """支持 Keep-Alive 与 gzip 压缩的轻量 HTTP GET；检测到系统代理时自动回退 urllib。"""
    hdrs = headers or HEADERS
    last_err: Optional[Exception] = None

    if _has_proxy():
        for attempt in range(retries):
            try:
                req = urllib.request.Request(url, headers=hdrs)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = resp.read()
                    if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                        data = gzip.decompress(data)
                    return data
            except Exception as e:
                last_err = e
                if attempt < retries - 1:
                    time.sleep(0.18 * (attempt + 1))
        raise last_err or RuntimeError("Request failed")

    for attempt in range(retries):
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

                conn = _get_conn(scheme, host, port, timeout)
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
                    conn = _get_conn(scheme, host, port, timeout)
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
    volumes: list[float] = field(default_factory=list)
    amounts: list[float] = field(default_factory=list)
    total_volume: float = 0.0
    total_amount: float = 0.0
    last_minute_volume: float = 0.0
    last_minute_amount: float = 0.0
    trends_total: int = 241
    high: float = 0.0
    low: float = 0.0
    last_time: str = ""
    updated_at: str = ""
    error: str = ""


@dataclass
class MarketTurnover:
    today_cum: list[float] = field(default_factory=list)
    yest_cum: list[float] = field(default_factory=list)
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
    updated_at: str = ""
    error: str = ""


@dataclass
class SearchResult:
    secid: str
    code: str
    name: str
    market: str
    type_name: str


def infer_market_tag(secid: str, type_name: str = "") -> str:
    if secid.startswith("ths.") or secid.startswith("ths_gn.") or "板" in type_name:
        return "板"
    if "港" in type_name:
        return "港"
    if "美" in type_name or "粉单" in type_name:
        return "美"
    if "指数" in type_name:
        return "指"
    if "ETF" in type_name.upper() or "基金" in type_name:
        return "基"
    prefix = secid.split(".")[0] if "." in secid else ""
    if prefix in ("116", "128"):
        return "港"
    if prefix in ("105", "106", "107"):
        return "美"
    return "A"


def _secid_to_tencent(secid: str) -> tuple[str, bool]:
    """返回 (tencent_code, is_us)"""
    if secid in _RESOLVED_TCODE_MAP:
        tcode = _RESOLVED_TCODE_MAP[secid]
        return tcode, tcode.startswith("us")
    if "." not in secid:
        return "", False
    mkt, code = secid.split(".", 1)
    if mkt == "1":
        return f"sh{code}", False
    if mkt == "0":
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


def _parse_tencent_day_payload(
    payload: dict,
    secid: str,
    tcode: str,
    fallback_name: str,
    code: str,
    market: str,
    is_day_api: bool = True,
) -> Optional[StockQuote]:
    node = (payload.get("data") or {}).get(tcode) or {}
    qt_list = (node.get("qt") or {}).get(tcode) or []

    if is_day_api:
        days = node.get("data") or []
        raw_data = []
        for d in days:
            if isinstance(d, dict) and d.get("data"):
                raw_data = d["data"]
                break
    else:
        raw_data = (node.get("data") or {}).get("data") or []

    name = qt_list[1] if len(qt_list) > 1 and qt_list[1] else (fallback_name or code)
    pre_close = float(qt_list[4]) if len(qt_list) > 4 and qt_list[4] else 0.0
    qt_price = float(qt_list[3]) if len(qt_list) > 3 and qt_list[3] else 0.0

    prices: list[float] = []
    volumes: list[float] = []
    amounts: list[float] = []
    prev_cum_vol = 0.0
    prev_cum_amt = 0.0
    last_time = ""
    decimal = 2

    for row in raw_data:
        parts = row.split()
        if len(parts) >= 2:
            try:
                t_str = parts[0]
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
                    volumes.append(dv)
                    amounts.append(da)
                    last_time = f"{t_str[:2]}:{t_str[2:]}" if len(t_str) == 4 else t_str
            except ValueError:
                continue

    if not prices and qt_price <= 0:
        return None

    price = qt_price if qt_price > 0 else prices[-1]
    if prices:
        prices[-1] = price
    change = price - pre_close if pre_close > 0 else 0.0
    change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0
    trends_total = 331 if market == "港" else 241

    qt_amt_yuan = 0.0
    if len(qt_list) > 37 and qt_list[37]:
        try:
            qt_amt_yuan = float(qt_list[37]) * 10000.0
        except ValueError:
            pass
    total_amount = max(prev_cum_amt, qt_amt_yuan)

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
        volumes=volumes,
        amounts=amounts,
        total_volume=prev_cum_vol,
        total_amount=total_amount,
        last_minute_volume=volumes[-1] if volumes else 0.0,
        last_minute_amount=amounts[-1] if amounts else 0.0,
        trends_total=max(trends_total, len(prices)),
        high=max(prices) if prices else price,
        low=min(prices) if prices else price,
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
    if preloaded_payload is not None:
        parsed = _parse_tencent_day_payload(
            preloaded_payload, secid, tcode, fallback_name, code, market, is_day_api=True
        )
        if parsed is not None:
            return parsed

    # 优先用轻量单日分时 minute/query（体积小 5 倍），若无数据（休市/跨日）自动回退 5 日 day/query
    urls = [
        (f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={tcode}", False),
        (f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={tcode}", True),
    ]
    for url, is_day_api in urls:
        try:
            payload = _http_get_json(url, timeout=5.0, retries=2)
            parsed = _parse_tencent_day_payload(
                payload, secid, tcode, fallback_name, code, market, is_day_api=is_day_api
            )
            if parsed is not None:
                return parsed
        except Exception:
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
            name = qt_list[1] if len(qt_list) > 1 and qt_list[1] else (fallback_name or code)
            pre_close = float(qt_list[4]) if len(qt_list) > 4 and qt_list[4] else 0.0
            qt_price = float(qt_list[3]) if len(qt_list) > 3 and qt_list[3] else 0.0

            prices: list[float] = []
            volumes: list[float] = []
            amounts: list[float] = []
            prev_cum_vol = 0.0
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
                            prices.append(p)
                            volumes.append(dv)
                            amounts.append(dv * p)
                            last_time = f"{t_str[:2]}:{t_str[2:]}" if len(t_str) == 4 else t_str
                    except ValueError:
                        continue

            if not prices:
                continue

            if pre_close <= 0:
                pre_close = prices[0]
            price = qt_price if qt_price > 0 else prices[-1]
            change = price - pre_close if pre_close > 0 else 0.0
            change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0
            total_amount = sum(amounts)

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
                volumes=volumes,
                amounts=amounts,
                total_volume=prev_cum_vol,
                total_amount=total_amount,
                last_minute_volume=volumes[-1] if volumes else 0.0,
                last_minute_amount=amounts[-1] if amounts else 0.0,
                trends_total=max(391, len(prices)),
                high=max(prices),
                low=min(prices),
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
        "&fields2=f51,f53,f56,f57"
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
        volumes: list[float] = []
        amounts: list[float] = []
        total_volume = 0.0
        total_amount = 0.0
        last_time = ""
        for item in raw_trends:
            parts = item.split(",")
            if len(parts) >= 2:
                try:
                    p = float(parts[1])
                    if p > 0:
                        prices.append(p)
                        last_time = parts[0]
                        v = max(0.0, float(parts[2])) if len(parts) >= 3 and parts[2] else 0.0
                        a = max(0.0, float(parts[3])) if len(parts) >= 4 and parts[3] else 0.0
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
            volumes=volumes,
            amounts=amounts,
            total_volume=total_volume,
            total_amount=total_amount,
            last_minute_volume=volumes[-1] if volumes else 0.0,
            last_minute_amount=amounts[-1] if amounts else 0.0,
            trends_total=max(trends_total, len(prices), 1),
            high=max(prices) if prices else price,
            low=min(prices) if prices else price,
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
        data_str = node.get("data") or ""

        prices: list[float] = []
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
                        prices.append(p)
                        amounts.append(max(0.0, amt))
                        volumes.append(max(0.0, vol))
                        total_amount += max(0.0, amt)
                        total_volume += max(0.0, vol)
                        last_time = f"{t_str[:2]}:{t_str[2:]}" if len(t_str) == 4 else t_str
                except ValueError:
                    continue

        if not prices:
            return None

        price = prices[-1]
        change = price - pre_close if pre_close > 0 else 0.0
        change_pct = (change / pre_close * 100.0) if pre_close > 0 else 0.0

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
            volumes=volumes,
            amounts=amounts,
            total_volume=total_volume,
            total_amount=total_amount,
            last_minute_volume=volumes[-1] if volumes else 0.0,
            last_minute_amount=amounts[-1] if amounts else 0.0,
            trends_total=max(241, len(prices)),
            high=max(prices),
            low=min(prices),
            last_time=last_time,
            updated_at=datetime.now().strftime("%H:%M:%S"),
        )
    except Exception:
        return None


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


def _parse_day_amounts(payload: dict, tcode: str) -> tuple[list[float], list[float]]:
    days = ((payload.get("data") or {}).get(tcode) or {}).get("data") or []
    if not days:
        return [], []

    def _parse_day(day_obj: dict) -> list[float]:
        vals: list[float] = []
        for row in day_obj.get("data") or []:
            parts = row.split()
            if len(parts) >= 4:
                try:
                    vals.append(float(parts[3]))
                except ValueError:
                    continue
        return vals

    today_vals = _parse_day(days[0]) if len(days) >= 1 else []
    yest_vals = _parse_day(days[1]) if len(days) >= 2 else []
    return today_vals, yest_vals


def _extract_qt_amount_yuan(parts: list[str] | None) -> float:
    if parts and len(parts) > 37 and parts[37]:
        try:
            return float(parts[37]) * 10000.0
        except ValueError:
            pass
    return 0.0


def _build_turnover(
    sh_t: list[float],
    sz_t: list[float],
    yest_cum: list[float],
    sh_rt: float,
    sz_rt: float,
    bj_rt: float,
) -> MarketTurnover:
    n = min(len(sh_t), len(sz_t))
    ny = len(yest_cum)
    today_cum = [sh_t[i] + sz_t[i] for i in range(n)]

    sh_amt = max(sh_t[-1] if sh_t else 0.0, sh_rt)
    sz_amt = max(sz_t[-1] if sz_t else 0.0, sz_rt)
    today_total = max(today_cum[-1] if today_cum else 0.0, sh_amt + sz_amt)
    if today_cum and today_total > today_cum[-1]:
        today_cum[-1] = today_total

    yest_full = yest_cum[-1] if yest_cum else 0.0
    yest_same = yest_cum[min(n - 1, ny - 1)] if (n > 0 and ny > 0) else 0.0
    diff_same = (today_total - yest_same) if (today_total > 0 and yest_same > 0) else 0.0

    if yest_same > 0 and yest_full > 0:
        pred_full = yest_full * (today_total / yest_same)
        pred_diff = pred_full - yest_full
        pred_pct = (pred_diff / yest_full) * 100.0
    else:
        pred_full = today_total
        pred_diff = 0.0
        pred_pct = 0.0

    return MarketTurnover(
        today_cum=today_cum,
        yest_cum=list(yest_cum),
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


def _parse_minute_amounts(payload: dict, tcode: str) -> list[float]:
    raw = (((payload.get("data") or {}).get(tcode) or {}).get("data") or {}).get("data") or []
    vals: list[float] = []
    for row in raw:
        parts = row.split()
        if len(parts) >= 4:
            try:
                vals.append(float(parts[3]))
            except ValueError:
                continue
    return vals


def _fetch_index_turnover_payload(tcode: str, prefer_minute: bool) -> tuple[dict, bool]:
    """返回 (payload, is_day_api)。优先单日 minute/query，若无分时数据（如盘前/休市）自动回退 day/query。"""
    if prefer_minute:
        try:
            pl = _http_get_json(
                f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={tcode}",
                timeout=5.0,
                retries=1,
            )
            if _parse_minute_amounts(pl, tcode):
                return pl, False
        except Exception:
            pass
    pl = _http_get_json(
        f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={tcode}",
        timeout=5.0,
        retries=2,
    )
    return pl, True


def fetch_market_turnover() -> MarketTurnover:
    """获取沪深两市（上证+深证）今日 vs 昨日累计成交额双曲线、较昨日同期增减与预测全天成交额"""
    pool = _get_pool()
    today_str = datetime.now().strftime("%Y-%m-%d")
    cached_yest: list[float] = (
        _YEST_TURNOVER_CACHE["yest_cum"]  # type: ignore[assignment]
        if _YEST_TURNOVER_CACHE.get("date") == today_str and _YEST_TURNOVER_CACHE.get("yest_cum")
        else []
    )
    prefer_minute = bool(cached_yest)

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

        sh_t, sh_y = _parse_day_amounts(sh_payload, "sh000001") if sh_is_day else (_parse_minute_amounts(sh_payload, "sh000001"), [])
        sz_t, sz_y = _parse_day_amounts(sz_payload, "sz399001") if sz_is_day else (_parse_minute_amounts(sz_payload, "sz399001"), [])

        if sh_y and sz_y:
            ny = min(len(sh_y), len(sz_y))
            yest_cum = [sh_y[i] + sz_y[i] for i in range(ny)]
            _YEST_TURNOVER_CACHE["date"] = today_str
            _YEST_TURNOVER_CACHE["yest_cum"] = yest_cum
        else:
            yest_cum = cached_yest

        return _build_turnover(
            sh_t=sh_t,
            sz_t=sz_t,
            yest_cum=yest_cum,
            sh_rt=_extract_qt_amount_yuan(qt_map.get("sh000001")),
            sz_rt=_extract_qt_amount_yuan(qt_map.get("sz399001")),
            bj_rt=_extract_qt_amount_yuan(qt_map.get("bj899050")),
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
    - 轻量快照模式（5 秒高频心跳）：一次批量请求 qt.gtimg.cn 更新所有标的现价/涨跌幅与两市实时成交额，流量降低 80%+。
    """
    pool = _get_pool()
    cached_quotes = cached_quotes or {}

    if not full_trend_refresh:
        # 轻量快照模式：单次批量 qt.gtimg.cn + 仅对同花顺板块或无缓存标的走分时
        qt_tcodes: list[str] = []
        secid_to_tcode: dict[str, str] = {}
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
                secid_to_tcode[secid] = tcode
                qt_tcodes.append(tcode)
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

        for item in stock_items:
            secid = item["secid"]
            tcode = secid_to_tcode.get(secid)
            if not tcode:
                continue
            prev = cached_quotes[secid]
            parts = qt_map.get(tcode)
            if parts and len(parts) > 4:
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
                        if not tcode.startswith("us"):
                            qt_amt = _extract_qt_amount_yuan(parts)
                            if qt_amt > 0:
                                total_amt = max(total_amt, qt_amt)
                        total_vol = prev.total_volume
                        if len(parts) > 36 and parts[36]:
                            try:
                                total_vol = max(total_vol, float(parts[36]))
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
                            high=max(prev.high, price) if prev.high > 0 else price,
                            low=min(prev.low, price) if prev.low > 0 else price,
                            total_volume=total_vol,
                            total_amount=total_amt,
                            updated_at=now_hms,
                        )
                        continue
                except ValueError:
                    pass
            results[secid] = prev

        for fut, secid in fb_futs.items():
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
            if need_turnover_fast and cached_turnover is not None:
                sh_rt = _extract_qt_amount_yuan(qt_map.get("sh000001"))
                sz_rt = _extract_qt_amount_yuan(qt_map.get("sz399001"))
                bj_rt = _extract_qt_amount_yuan(qt_map.get("bj899050"))
                sh_amt = max(cached_turnover.sh_amount, sh_rt)
                sz_amt = max(cached_turnover.sz_amount, sz_rt)
                today_cum = list(cached_turnover.today_cum)
                today_total = max(cached_turnover.today_total, sh_amt + sz_amt)
                if today_cum and today_total > today_cum[-1]:
                    today_cum[-1] = today_total
                yest_same = cached_turnover.yest_same_time
                yest_full = cached_turnover.yest_full
                diff_same = (today_total - yest_same) if (today_total > 0 and yest_same > 0) else 0.0
                if yest_same > 0 and yest_full > 0:
                    pred_full = yest_full * (today_total / yest_same)
                    pred_diff = pred_full - yest_full
                    pred_pct = (pred_diff / yest_full) * 100.0
                else:
                    pred_full = today_total
                    pred_diff = 0.0
                    pred_pct = 0.0
                turnover_res = replace(
                    cached_turnover,
                    today_cum=today_cum,
                    today_total=today_total,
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
    today_str = datetime.now().strftime("%Y-%m-%d")
    cached_yest: list[float] = (
        _YEST_TURNOVER_CACHE["yest_cum"]  # type: ignore[assignment]
        if _YEST_TURNOVER_CACHE.get("date") == today_str and _YEST_TURNOVER_CACHE.get("yest_cum")
        else []
    )
    need_yest_days = fetch_turnover and not cached_yest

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

            sh_t, sh_y = (
                _parse_day_amounts(sh_payload, "sh000001")
                if sh_is_day
                else (_parse_minute_amounts(sh_payload, "sh000001"), [])
            )
            sz_t, sz_y = (
                _parse_day_amounts(sz_payload, "sz399001")
                if sz_is_day
                else (_parse_minute_amounts(sz_payload, "sz399001"), [])
            )
            if sh_y and sz_y:
                ny = min(len(sh_y), len(sz_y))
                yest_cum = [sh_y[i] + sz_y[i] for i in range(ny)]
                _YEST_TURNOVER_CACHE["date"] = today_str
                _YEST_TURNOVER_CACHE["yest_cum"] = yest_cum
            else:
                yest_cum = cached_yest

            turnover_out = _build_turnover(
                sh_t=sh_t,
                sz_t=sz_t,
                yest_cum=yest_cum,
                sh_rt=_extract_qt_amount_yuan(qt_map.get("sh000001")),
                sz_rt=_extract_qt_amount_yuan(qt_map.get("sz399001")),
                bj_rt=_extract_qt_amount_yuan(qt_map.get("bj899050")),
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
            if kind_raw in ("ETF", "LOF", "JJ"):
                market, type_name = "基", kind_raw
            elif kind_raw == "ZS":
                market, type_name = "指", "指数"
            else:
                market, type_name = "A", "沪A"
        elif mkt_raw == "sz":
            secid = f"0.{code}"
            if kind_raw in ("ETF", "LOF", "JJ"):
                market, type_name = "基", kind_raw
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
        res = SearchResult(
            secid=quote_id,
            code=row.get("Code") or "",
            name=row.get("Name") or "",
            market=infer_market_tag(quote_id, type_name),
            type_name=type_name or classify,
        )
        _add_candidate(res, py=(row.get("PinYin") or ""), source_rank=2)

    candidates.sort(key=lambda x: (x[0], x[1]))
    return [res for _, _, res in candidates[:limit]]
