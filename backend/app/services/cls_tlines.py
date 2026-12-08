"""财联社分时线 (CLS tlines) — 多股同图分时的默认数据源。

只做取数与归一化, 不落盘。失败返回空, 由上层回落 timeshare/分钟K。
参考: stockrt cailianshe.tlines (quote/index/tlines 批量接口)。
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_CLS_URL = "https://x-quote.cls.cn/quote/index/tlines"
_CLS_PARAMS_BASE = {
    "app": "CailianpressWeb",
    "os": "web",
    "sv": "8.4.6",
}
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.cls.cn/",
}


def to_secu_code(symbol: str) -> str | None:
    """内部 symbol (600519.SH / 000001.SZ / 430047.BJ) -> CLS secu_code (sh600519 / 430047.BJ)。"""
    s = (symbol or "").strip().upper()
    if not s:
        return None
    if "." in s:
        code, suffix = s.split(".", 1)
        if not code:
            return None
        if suffix == "BJ":
            return f"{code}.BJ"
        prefix = {"SH": "sh", "SZ": "sz"}.get(suffix)
        return f"{prefix}{code}" if prefix else None
    # 已是 CLS 形式: sh600519 / sz000001 / 430047.BJ
    if s.endswith(".BJ") and s[:-3].isdigit():
        return s
    if len(s) >= 8 and s[:2].lower() in ("sh", "sz") and s[2:].isdigit():
        return s.lower()
    return None


def from_secu_code(secu: str) -> str | None:
    """CLS secu_code (sh600519 / 430047.BJ) -> 内部 symbol (600519.SH / 430047.BJ)。"""
    s = (secu or "").strip()
    if not s:
        return None
    su = s.upper()
    if su.endswith(".BJ") and su[:-3].isdigit():
        return su
    sl = s.lower()
    if len(sl) >= 8 and sl[:2] in ("sh", "sz") and sl[2:].isdigit():
        suffix = {"sh": "SH", "sz": "SZ"}[sl[:2]]
        return f"{sl[2:]}.{suffix}"
    if len(sl) >= 8 and sl.startswith("bj") and sl[2:].isdigit():
        return f"{sl[2:]}.BJ"
    return None


def _minute_to_hhmm(minute: Any) -> str | None:
    """CLS minute (931 / 1305 / '09:31') -> '09:31'。"""
    if minute is None:
        return None
    if isinstance(minute, str):
        m = minute.strip()
        if ":" in m:
            parts = m.split(":")
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                return f"{int(parts[0]):02d}:{int(parts[1]):02d}"
        if m.isdigit():
            minute = int(m)
        else:
            return None
    try:
        v = int(minute)
    except (TypeError, ValueError):
        return None
    h, m = divmod(v, 100)
    if h < 0 or h > 23 or m < 0 or m > 59:
        return None
    return f"{h:02d}:{m:02d}"


def _to_float(v: Any) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n == n else None  # NaN guard


def fetch_tlines(symbols: list[str], timeout: float = 8.0) -> dict[str, list[dict[str, Any]]]:
    """批量拉取多只标的当日分时线。

    返回 {internal_symbol: [{time, price, change, volume, amount, avg_price, date}, ...]}。
    change 为小数比率 (0.01=1%)，与 CLS 原始口径一致；缺失时由上层用 prev_close 计算。
    失败/无数据的标的不入返回值。
    """
    secu_map: dict[str, str] = {}  # secu_code -> internal symbol
    for sym in symbols:
        secu = to_secu_code(sym)
        if secu:
            secu_map[secu] = sym.strip().upper() if "." in sym else (from_secu_code(secu) or sym)
    if not secu_map:
        return {}

    params = {**_CLS_PARAMS_BASE, "secu_codes": ",".join(secu_map.keys())}
    try:
        resp = httpx.get(_CLS_URL, params=params, headers=_HEADERS, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as e:  # noqa: BLE001
        logger.warning("CLS tlines fetch failed (%d symbols): %s", len(secu_map), e)
        return {}

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return {}

    out: dict[str, list[dict[str, Any]]] = {}
    for secu, raw in data.items():
        symbol = secu_map.get(str(secu).lower()) or secu_map.get(str(secu)) or from_secu_code(str(secu))
        if not symbol or not isinstance(raw, dict):
            continue
        line = raw.get("line")
        if not isinstance(line, list):
            continue
        rows: list[dict[str, Any]] = []
        for item in line:
            if not isinstance(item, dict):
                continue
            time = _minute_to_hhmm(item.get("minute"))
            price = _to_float(item.get("last_px"))
            if not time or price is None or price <= 0:
                continue
            row: dict[str, Any] = {"time": time, "price": price}
            change = _to_float(item.get("change"))
            if change is not None:
                row["change"] = change
            avg = _to_float(item.get("av_px"))
            if avg is not None:
                row["avg_price"] = avg
            vol = _to_float(item.get("business_balance"))
            if vol is not None:
                row["volume"] = vol
            amt = _to_float(item.get("business_amount"))
            if amt is not None:
                row["amount"] = amt
            d = item.get("date")
            if d is not None:
                row["date"] = str(d)
            rows.append(row)
        if rows:
            out[symbol] = rows
    return out
