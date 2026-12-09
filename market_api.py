from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

EM_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Referer": "https://quote.eastmoney.com/",
    "Accept": "*/*",
}

THS_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Referer": "https://q.10jqka.com.cn/",
    "Accept": "*/*",
}

SEARCH_TOKEN = "D43BF722C8E33BDC906FB84D85E326E8"
SSE_SECID = "1.000001"

_THS_BOARD_CACHE: list[tuple[str, str, str]] = []  # (code, name, kind: '行业板块'|'概念板块')
_THS_BOARD_LOCK = threading.Lock()
_THS_GN_CODE_MAP: dict[str, str] = {}  # 30xxxx -> 88xxxx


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


def _http_get_json(url: str, headers: dict | None = None, timeout: float = 5.0, retries: int = 2) -> dict:
    last_err: Optional[Exception] = None
    hdrs = headers or HEADERS
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                return json.loads(raw)
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(0.18 * (attempt + 1))
    raise last_err or RuntimeError("Request failed")


def _secid_to_tencent(secid: str) -> tuple[str, bool]:
    """返回 (tencent_code, is_us)"""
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


def _fetch_tencent_ashare_hk(
    secid: str,
    tcode: str,
    fallback_name: str,
    code: str,
    market: str,
) -> Optional[StockQuote]:
    # 优先用高稳定的 day/query（返回近5日分时，days[0] 即当日实时分时），异常时自动降级到 minute/query
    urls = [
        (f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={tcode}", True),
        (f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={tcode}", False),
    ]
    for url, is_day_api in urls:
        try:
            payload = _http_get_json(url, timeout=5.0, retries=2)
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
                continue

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
    # 兼容不同交易所后缀（.OQ / .N / .AM）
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

            # 取最近一个有数据的交易日分时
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


def _load_ths_boards() -> list[tuple[str, str, str]]:
    """拉取并缓存同花顺全量行业板块(140+)与概念板块(360+)"""
    global _THS_BOARD_CACHE
    if _THS_BOARD_CACHE:
        return _THS_BOARD_CACHE
    with _THS_BOARD_LOCK:
        if _THS_BOARD_CACHE:
            return _THS_BOARD_CACHE
        boards: list[tuple[str, str, str]] = []
        seen: set[tuple[str, str]] = set()
        for path, kind in (("thshy", "行业板块"), ("gn", "概念板块")):
            try:
                url = f"https://q.10jqka.com.cn/{path}/"
                req = urllib.request.Request(url, headers=THS_HEADERS)
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    html = resp.read().decode("gbk", errors="ignore")
                for code, name in re.findall(r'code/(\d{6})/?[^>]*>([^<]+)<', html):
                    clean_name = name.strip()
                    if not clean_name or (code, kind) in seen:
                        continue
                    seen.add((code, kind))
                    boards.append((code, clean_name, kind))
            except Exception:
                continue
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
        req = urllib.request.Request(url, headers=THS_HEADERS)
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            html = resp.read().decode("gbk", errors="ignore")
        candidates = list(dict.fromkeys(re.findall(r"88\d{4}", html)))
        for cand in candidates:
            test_u = f"https://d.10jqka.com.cn/v6/time/bk_{cand}/last.js"
            try:
                t_req = urllib.request.Request(test_u, headers=THS_HEADERS)
                with urllib.request.urlopen(t_req, timeout=3.0) as tr:
                    if tr.status == 200:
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
        req = urllib.request.Request(url, headers=THS_HEADERS)
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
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
) -> StockQuote:
    market = fallback_market or infer_market_tag(secid)
    code = fallback_code or (secid.split(".", 1)[1] if "." in secid else secid)

    # 同花顺行业 / 概念板块直连分时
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

    # 优先走高稳定、零限流的腾讯财经全市场分时接口
    tcode, is_us = _secid_to_tencent(secid)
    if tcode:
        quote = (
            _fetch_tencent_us(secid, tcode, fallback_name, code, market)
            if is_us
            else _fetch_tencent_ashare_hk(secid, tcode, fallback_name, code, market)
        )
        if quote is not None:
            return quote

    # 自动降级到东方财富（兼容北交所/特殊指数等）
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


def fetch_all_trends(stock_items: list[dict]) -> dict[str, StockQuote]:
    results: dict[str, StockQuote] = {}
    if not stock_items:
        return results
    max_workers = min(6, max(1, len(stock_items)))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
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


def fetch_market_turnover() -> MarketTurnover:
    """获取沪深两市（上证+深证）今日 vs 昨日累计成交额双曲线、较昨日同期增减与预测全天成交额"""
    def _get_2day_amounts(tcode: str) -> tuple[list[float], list[float]]:
        u = f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={tcode}"
        payload = _http_get_json(u, timeout=5.0, retries=2)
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

    def _get_realtime_qt_amounts() -> tuple[float, float, float]:
        """返回 (上证实时额, 深证实时额, 北证实时额) 单位：元"""
        u = "https://qt.gtimg.cn/q=sh000001,sz399001,bj899050"
        req = urllib.request.Request(u, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            txt = resp.read().decode("gbk", errors="ignore")
        res = {"sh000001": 0.0, "sz399001": 0.0, "bj899050": 0.0}
        for line in txt.strip().splitlines():
            for key in res:
                if f"v_{key}=" in line:
                    parts = line.split("~")
                    if len(parts) > 37 and parts[37]:
                        try:
                            res[key] = float(parts[37]) * 10000.0
                        except ValueError:
                            pass
        return res["sh000001"], res["sz399001"], res["bj899050"]

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_sh = pool.submit(_get_2day_amounts, "sh000001")
            f_sz = pool.submit(_get_2day_amounts, "sz399001")
            f_qt = pool.submit(_get_realtime_qt_amounts)
            sh_t, sh_y = f_sh.result()
            sz_t, sz_y = f_sz.result()
            try:
                sh_rt, sz_rt, bj_rt = f_qt.result()
            except Exception:
                sh_rt, sz_rt, bj_rt = 0.0, 0.0, 0.0

        n = min(len(sh_t), len(sz_t))
        ny = min(len(sh_y), len(sz_y))
        today_cum = [sh_t[i] + sz_t[i] for i in range(n)]
        yest_cum = [sh_y[i] + sz_y[i] for i in range(ny)]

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
            yest_cum=yest_cum,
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
    except Exception as exc:
        return MarketTurnover(error=str(exc))


def search_stocks(keyword: str, limit: int = 12) -> list[SearchResult]:
    kw = keyword.strip()
    if not kw:
        return []
    kw_lower = kw.lower()

    results: list[SearchResult] = []
    seen: set[str] = set()

    # 1. 优先匹配同花顺行业板块 & 概念板块
    boards = _load_ths_boards()
    exact_boards: list[tuple[str, str, str]] = []
    partial_boards: list[tuple[str, str, str]] = []
    for b_code, b_name, b_kind in boards:
        nl = b_name.lower()
        if nl == kw_lower or b_code == kw:
            exact_boards.append((b_code, b_name, b_kind))
        elif kw_lower in nl or kw in b_code:
            partial_boards.append((b_code, b_name, b_kind))

    # 行业板块排在概念板块前，最多展示前 6 个相关板块
    matched_boards = exact_boards + sorted(partial_boards, key=lambda x: (0 if x[2] == "行业板块" else 1, len(x[1])))
    for b_code, b_name, b_kind in matched_boards[:6]:
        sid = f"ths.{b_code}" if b_kind == "行业板块" else f"ths_gn.{b_code}"
        if sid in seen:
            continue
        seen.add(sid)
        results.append(
            SearchResult(
                secid=sid,
                code=b_code,
                name=b_name,
                market="板",
                type_name=b_kind,
            )
        )

    # 2. 同时搜索 A股 / ETF / 指数 / 港股 / 美股
    url = (
        "https://searchapi.eastmoney.com/api/suggest/get"
        f"?input={urllib.parse.quote(kw)}"
        f"&type=14&token={SEARCH_TOKEN}&count={limit}"
    )
    try:
        payload = _http_get_json(url, headers=EM_HEADERS, timeout=5.0, retries=1)
        rows = (payload.get("QuotationCodeTable") or {}).get("Data") or []
    except Exception:
        rows = []

    allowed_classify = {"AStock", "UsStock", "HK", "Index", "Fund", "ETF"}
    for row in rows:
        quote_id = row.get("QuoteID") or ""
        if not quote_id or quote_id in seen:
            continue
        classify = row.get("Classify") or ""
        type_name = row.get("SecurityTypeName") or ""
        if classify and classify not in allowed_classify:
            if not any(k in type_name for k in ("沪", "深", "北", "港", "美", "指数", "ETF", "基金")):
                continue
        seen.add(quote_id)
        results.append(
            SearchResult(
                secid=quote_id,
                code=row.get("Code") or "",
                name=row.get("Name") or "",
                market=infer_market_tag(quote_id, type_name),
                type_name=type_name or classify,
            )
        )
        if len(results) >= limit:
            break
    return results
