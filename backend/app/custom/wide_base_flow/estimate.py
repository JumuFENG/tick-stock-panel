"""当日场内估算 — 二级层异常放量 + 逆向方向推断。

口径见 docs/wide-base-flow-plan.md §6:
- 当日信号只用二级层 (成交额/成交量/价格), 一级申购不参与当日计算;
- 基线用一级历史 total 挑"安静日"(近 2 年 |total| 底部 20%), 再取这些日的
  二级成交额中位数 — 持续下跌行情天天净买入, 近 20 日基线会被国家队行为污染;
- 方向 = 持仓分位 + 大盘区间(沪深300 收盘分位)逆向推断, 盘中 VWAP 仅做确认;
- 缺失/未达门槛返回明确 status 且 value=None, 不填 0。

本模块是纯计算: 不读文件、不访问 repo、不触发外采。取数由 service 负责。
"""

from __future__ import annotations

import statistics
from datetime import date, datetime
from datetime import time as dt_time

import polars as pl

QUIET_WINDOW_DAYS = 2 * 242
QUIET_QUANTILE = 0.20
BASELINE_MIN_DAYS = 10
SURGE_MIN = 1.5
MIN_EXCESS = 1e8
WARMUP_RATIO = 0.25  # 10:30 前不算 (成交 U 型, 早盘基线偏低会假阳性)
SESSION_MINUTES = 240
ZONE_LOW = 0.30
ZONE_HIGH = 0.70


def _elapsed_ratio(now: datetime) -> float:
    t = now.time()
    if t >= dt_time(15, 0):
        return 1.0
    if t <= dt_time(9, 30):
        return 0.0
    minutes = 0.0
    morning_end = min(t, dt_time(11, 30))
    if morning_end > dt_time(9, 30):
        minutes += (morning_end.hour * 60 + morning_end.minute) - (9 * 60 + 30)
    if t > dt_time(13, 0):
        afternoon_end = min(t, dt_time(15, 0))
        minutes += (afternoon_end.hour * 60 + afternoon_end.minute) - (13 * 60)
    return round(minutes / SESSION_MINUTES, 6)


def _quiet_days(history: dict, today: date) -> set[date]:
    """近 2 年 |一级净买卖| 底部 20% 的交易日。 Monday 数据缺失日不计入。"""
    dates = history.get("dates") or []
    totals = history.get("total") or []
    today_iso = today.isoformat()
    pairs = [
        (d, float(t))
        for d, t in zip(dates, totals, strict=True)
        if t is not None and isinstance(d, str) and d <= today_iso
    ][-QUIET_WINDOW_DAYS:]
    if not pairs:
        return set()
    ordered = sorted(abs(t) for _, t in pairs)
    cutoff = ordered[max(0, int(len(ordered) * QUIET_QUANTILE) - 1)]
    return {date.fromisoformat(d) for d, t in pairs if abs(t) <= cutoff}


def _baseline_daily_total(
    bars: dict[str, pl.DataFrame], quiet_days: set[date], today_codes: set[str] | None = None
) -> tuple[float | None, int]:
    """当日有 bar 的 ETF 在安静日的日成交额中位数 (元) 与样本天数。

    today_codes 默认全部; 传入当日有 bar 的集合可避免「少数今日 / 全池基线」
    的口径错配把放量比压低 (盘后同步前后常见)。
    """
    if today_codes is None:
        today_codes = set(bars)
    per_day: dict[date, float] = {}
    for code, df in bars.items():
        if code not in today_codes:
            continue
        if df.is_empty() or "date" not in df.columns or "amount" not in df.columns:
            continue
        for row in df.iter_rows(named=True):
            day, amount = row.get("date"), row.get("amount")
            if day in quiet_days and amount is not None:
                per_day[day] = per_day.get(day, 0.0) + float(amount)
    values = list(per_day.values())
    if len(values) < BASELINE_MIN_DAYS:
        return None, len(values)
    return statistics.median(values), len(values)


def _today_volume(bars: dict[str, pl.DataFrame], today: date) -> tuple[float | None, float | None]:
    """全池当日 (盘中半日/盘后定版) 成交额与成交量之和 (元 / 手)。volume 单位是手。"""
    amount = volume = 0.0
    found = 0
    for df in bars.values():
        if df.is_empty() or "date" not in df.columns or "amount" not in df.columns:
            continue
        rows = df.filter(pl.col("date") == today)
        if rows.is_empty():
            continue
        row = rows.tail(1).to_dicts()[0]
        if row.get("amount") is None:
            continue
        found += 1
        amount += float(row["amount"])
        volume += float(row.get("volume") or 0.0)
    if not found:
        return None, None
    return amount, volume


def _percentile(values: list[float], value: float | None) -> float | None:
    if value is None or not values:
        return None
    ordered = sorted(values)
    return sum(1 for v in ordered if v < value) / len(ordered)


def _direction(index_pct: float | None, position_pct: float | None, close: float | None, vwap: float | None) -> dict:
    """逆向推断: 低位/低仓 → 买, 高位/高仓 → 卖; 区间主导, 仓位确认, VWAP 再确认。"""
    zone = 0
    if index_pct is not None:
        if index_pct <= ZONE_LOW:
            zone = 1
        elif index_pct >= ZONE_HIGH:
            zone = -1
    pos = 0
    if position_pct is not None:
        if position_pct <= ZONE_LOW:
            pos = 1
        elif position_pct >= ZONE_HIGH:
            pos = -1

    if zone and pos == zone:
        direction, confidence = zone, "high"
    elif zone and pos == 0:
        direction, confidence = zone, "medium"
    elif zone == 0 and pos:
        direction, confidence = pos, "low"
    elif zone and pos == -zone:
        direction, confidence = 0, "low"  # 区间与仓位矛盾: 不给方向
    else:
        direction, confidence = 0, "low"

    if direction and close and vwap:
        agree = (direction > 0 and close > vwap) or (direction < 0 and close < vwap)
        if not agree:
            confidence = {"high": "medium", "medium": "low", "low": "low"}[confidence]
    return {"direction": direction, "confidence": confidence, "zone": zone, "position": pos}


def _cumulative(values: list) -> list[float]:
    """一级净买卖逐日累计, 缺失日沿用前值 — 作为分类「持仓」的近似序列。"""
    running = 0.0
    out: list[float] = []
    for value in values:
        if value is not None:
            running += float(value)
        out.append(running)
    return out


def compute_categories(
    *,
    now: datetime,
    session_state: str,
    bars: dict[str, pl.DataFrame],
    history: dict,
    index_closes: list[float],
    cat_by_code: dict[str, str],
) -> dict[str, dict]:
    """每个分类独立跑二级估算, 返回 {分类名: compute 结果}。

    安静日 (全局一级 total 底部 20%) 与指数分位 (沪深300) 沿用全局口径;
    基线/当日成交额用该分类自己的二级 bars; 分类没有持仓市值序列, 用其一级
    净买卖累计和近似持仓做仓位分位。无分类历史时回退到全局持仓。
    """
    cat_histories = history.get("categories") or {}
    cats = sorted(c for c in set(cat_by_code.values()) if c)
    out: dict[str, dict] = {}
    for cat in cats:
        sub_bars = {code: df for code, df in bars.items() if cat_by_code.get(code) == cat}
        cat_history = history
        vals = cat_histories.get(cat)
        if vals:
            cat_history = {**history, "holdings": _cumulative(vals)}
        ctx = build_context(
            now=now,
            session_state=session_state,
            bars=sub_bars,
            history=cat_history,
            index_closes=index_closes,
        )
        out[cat] = compute(ctx)
    return out


def build_context(
    *,
    now: datetime,
    session_state: str,
    bars: dict[str, pl.DataFrame],
    history: dict,
    index_closes: list[float],
) -> dict:
    today = now.date()
    quiet = _quiet_days(history, today)
    # 基线必须与「当日成交额」取同一批 ETF: 盘后批量同步未完成时若拿全池基线
    # 比少数已同步 ETF 的今日额, surge_ratio 会被压低到假阴性。
    today_codes = set()
    for code, df in bars.items():
        if df.is_empty() or "date" not in df.columns:
            continue
        if not df.filter(pl.col("date") == today).is_empty():
            today_codes.add(code)
    baseline, baseline_days = _baseline_daily_total(bars, quiet, today_codes)
    today_amount, today_volume = _today_volume(bars, today)

    holdings = [float(h) for h in (history.get("holdings") or []) if h is not None]
    position_pct = None
    if holdings:
        position_pct = _percentile(holdings[-QUIET_WINDOW_DAYS:], holdings[-1])
    index_pct = _percentile(index_closes[-QUIET_WINDOW_DAYS:], index_closes[-1] if index_closes else None)

    # volume 单位=手 (100 份): amount(元)/手 = 100×每份价, 除以 100 才是元/份, 才能和 close 比。
    vwap = today_amount / today_volume / 100 if today_volume and today_volume > 0 else None
    last_close = None
    for df in bars.values():
        if df.is_empty() or "date" not in df.columns or "close" not in df.columns:
            continue
        rows = df.filter(pl.col("date") == today)
        if not rows.is_empty() and rows["close"][-1] is not None:
            last_close = float(rows["close"][-1]) if last_close is None else last_close
    return {
        "now": now,
        "session_state": session_state,
        "elapsed_ratio": _elapsed_ratio(now),
        "today_amount": today_amount,
        "today_volume": today_volume,
        "baseline_daily_total": baseline,
        "baseline_days": baseline_days,
        "position_pct": position_pct,
        "index_pct": index_pct,
        "vwap": vwap,
        "close": last_close,
    }


def compute(ctx: dict) -> dict:
    """返回当日二级层估算。value 单位=元, None 表示不给金额 (缺失/正常/无方向)。"""
    base = {"as_of": ctx["now"].isoformat(), "status": "ok", "value": None, "confidence": None, "basis": {}}
    ratio = ctx.get("elapsed_ratio") or 0.0

    if ctx.get("session_state") == "holiday":
        return {**base, "status": "no_session"}
    if ratio < WARMUP_RATIO:
        return {**base, "status": "warmup", "basis": {"elapsed_ratio": ratio}}
    today_amount = ctx.get("today_amount")
    if today_amount is None:
        return {**base, "status": "no_today"}
    baseline = ctx.get("baseline_daily_total")
    if baseline is None or baseline <= 0:
        return {**base, "status": "no_baseline", "basis": {"baseline_days": ctx.get("baseline_days")}}

    expected = baseline * ratio
    if expected <= 0 or today_amount <= 0:
        return {**base, "status": "degenerate"}
    surge = today_amount / expected
    excess = today_amount - expected
    direction = _direction(ctx.get("index_pct"), ctx.get("position_pct"), ctx.get("close"), ctx.get("vwap"))
    basis = {
        "elapsed_ratio": ratio,
        "surge_ratio": round(surge, 4),
        "excess": excess,
        "baseline_days": ctx.get("baseline_days"),
        "position_pct": ctx.get("position_pct"),
        "index_pct": ctx.get("index_pct"),
        "vwap": ctx.get("vwap"),
    }
    if surge < SURGE_MIN or excess < MIN_EXCESS:
        return {**base, "status": "normal", "confidence": direction["confidence"], "basis": {**basis, "signal": direction["direction"]}}
    if direction["direction"] == 0:
        return {**base, "status": "no_direction", "confidence": "low", "basis": basis}
    return {
        **base,
        "value": excess * direction["direction"],
        "confidence": direction["confidence"],
        "basis": {**basis, "signal": direction["direction"]},
    }
