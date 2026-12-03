"""宽基动向 · 当日二级层估算: 安静日基线 / 放量门槛 / 逆向方向 / 降级状态。"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import polars as pl

from app.custom.wide_base_flow import estimate
from app.market_time import CN_TZ

DAY0 = date(2026, 9, 1)
TODAY = date(2026, 11, 18)


def _bars(code: str, rows: list[tuple[date, float, float, float]]) -> pl.DataFrame:
    """rows = (date, amount, volume, close)。"""
    return pl.DataFrame(
        {
            "symbol": [f"{code}.SH"] * len(rows),
            "date": [r[0] for r in rows],
            "open": [r[3] for r in rows],
            "high": [r[3] for r in rows],
            "low": [r[3] for r in rows],
            "close": [r[3] for r in rows],
            "volume": [r[2] for r in rows],
            "amount": [r[1] for r in rows],
        }
    ).cast({"volume": pl.Float64, "amount": pl.Float64, "close": pl.Float64})


def _history(quiet: list[date], active: list[date]) -> dict:
    """quiet 天 |一级净买卖|=1e6, active 天 =1e9; holdings 末值最低 → 仓位低。"""
    dates = sorted(quiet + active)
    total = [1e6 if d in quiet else 1e9 for d in dates]
    holdings = [500.0] * len(dates)
    holdings[-1] = 100.0  # 末值最低 → 仓位分位 0 → 低位
    return {
        "dates": [d.isoformat() for d in dates],
        "total": total,
        "holdings": holdings,
    }


def _ctx(now: datetime, *, today_amount: float | None, baseline: float | None = 1e10,
         index_pct: float = 0.1, position_pct: float = 0.1, close: float = 2.1,
         vwap: float = 2.0) -> dict:
    return {
        "now": now,
        "session_state": "open",
        "elapsed_ratio": estimate._elapsed_ratio(now),
        "today_amount": today_amount,
        "today_volume": 1e10 if today_amount is not None else None,
        "baseline_daily_total": baseline,
        "baseline_days": 10,
        "position_pct": position_pct,
        "index_pct": index_pct,
        "vwap": vwap,
        "close": close,
    }


def test_elapsed_ratio_warmup_and_cap():
    assert estimate._elapsed_ratio(datetime(2026, 11, 18, 9, 20, tzinfo=CN_TZ)) == 0.0
    assert estimate._elapsed_ratio(datetime(2026, 11, 18, 10, 30, tzinfo=CN_TZ)) == 0.25
    assert estimate._elapsed_ratio(datetime(2026, 11, 18, 12, 0, tzinfo=CN_TZ)) == 0.5
    assert estimate._elapsed_ratio(datetime(2026, 11, 18, 15, 30, tzinfo=CN_TZ)) == 1.0


def test_quiet_days_pick_bottom_quantile():
    quiet = [DAY0 + timedelta(days=i) for i in range(10)]
    active = [DAY0 + timedelta(days=i) for i in range(10, 50)]
    picked = estimate._quiet_days(_history(quiet, active), TODAY)
    assert picked == set(quiet)


def test_baseline_uses_quiet_day_amount_median():
    quiet = [DAY0 + timedelta(days=i) for i in range(10)]
    rows = [(d, 1e10, 5e9, 2.0) for d in quiet]
    # active 天金额极大, 若被算进基线会抬高结果
    rows += [(DAY0 + timedelta(days=i), 9e11, 5e9, 2.0) for i in range(10, 50)]
    baseline, days = estimate._baseline_daily_total({"510300": _bars("510300", rows)}, set(quiet))
    assert baseline == 1e10
    assert days == 10


def test_baseline_uses_same_codes_as_today():
    """盘后只同步了少数 ETF 的今日 bar 时, 基线不能用全池 — 否则放量比被压低。"""
    quiet = [DAY0 + timedelta(days=i) for i in range(10)]
    # 3 只已同步今日 bar; 30 只有安静日历史但今日还没同步
    synced = {f"syn{i}": _bars(f"syn{i}", [(d, 1e10, 5e9, 2.0) for d in quiet] + [(TODAY, 2e10, 1e10, 2.1)]) for i in range(3)}
    stale = {f"old{i}": _bars(f"old{i}", [(d, 1e10, 5e9, 2.0) for d in quiet]) for i in range(30)}
    ctx = estimate.build_context(
        now=datetime(2026, 11, 18, 14, 0, tzinfo=CN_TZ),
        session_state="open",
        bars={**synced, **stale},
        history=_history(quiet, [DAY0 + timedelta(days=i) for i in range(10, 50)]),
        index_closes=[100.0 - i for i in range(30)],
    )
    # 基线只取 3 只已同步 ETF: 每只安静日 1e10 → 合计 3e10, 不是 33e10
    assert ctx["baseline_daily_total"] == 3e10
    assert ctx["today_amount"] == 6e10
    assert estimate.compute(ctx)["status"] == "ok"


def test_direction_reverse_inference():
    # 低位 + 低仓 → 买
    assert estimate._direction(0.1, 0.1, 2.1, 2.0)["direction"] == 1
    # 高位 + 高仓 → 卖
    assert estimate._direction(0.9, 0.9, 1.9, 2.0)["direction"] == -1
    # 区间与仓位矛盾 → 无方向
    assert estimate._direction(0.1, 0.9, 2.1, 2.0)["direction"] == 0
    # VWAP 与方向相反 → 降置信度
    buy = estimate._direction(0.1, 0.1, 1.9, 2.0)
    assert buy["direction"] == 1 and buy["confidence"] == "medium"


def test_compute_surge_buy_signal():
    now = datetime(2026, 11, 18, 14, 0, tzinfo=CN_TZ)
    result = estimate.compute(_ctx(now, today_amount=2e10))
    assert result["status"] == "ok"
    assert result["confidence"] == "high"
    assert result["value"] == 12.5e9  # excess (2e10 - 1e10*0.75) × +1
    assert result["basis"]["signal"] == 1
    assert result["basis"]["surge_ratio"] == 2.6667


def test_compute_surge_sell_signal():
    now = datetime(2026, 11, 18, 14, 0, tzinfo=CN_TZ)
    ctx = _ctx(now, today_amount=2e10, index_pct=0.9, position_pct=0.9, close=1.9)
    result = estimate.compute(ctx)
    assert result["status"] == "ok"
    assert result["value"] < 0  # 高位高仓 → 卖 → 估算为负
    assert result["basis"]["signal"] == -1


def test_compute_degraded_statuses():
    now = datetime(2026, 11, 18, 14, 0, tzinfo=CN_TZ)
    # 10:30 前 warmup
    early = datetime(2026, 11, 18, 10, 0, tzinfo=CN_TZ)
    assert estimate.compute(_ctx(early, today_amount=2e10))["status"] == "warmup"
    # 当日无 bar
    assert estimate.compute(_ctx(now, today_amount=None))["status"] == "no_today"
    # 基线不足
    assert estimate.compute(_ctx(now, today_amount=2e10, baseline=None))["status"] == "no_baseline"
    # 未达放量门槛 → normal, 不给金额
    calm = estimate.compute(_ctx(now, today_amount=8e9))
    assert calm["status"] == "normal" and calm["value"] is None
    # 放量但方向矛盾 → no_direction
    conflict = estimate.compute(_ctx(now, today_amount=2e10, index_pct=0.1, position_pct=0.9))
    assert conflict["status"] == "no_direction" and conflict["value"] is None
    # 休市
    holiday = _ctx(now, today_amount=2e10)
    holiday["session_state"] = "holiday"
    assert estimate.compute(holiday)["status"] == "no_session"


def test_build_context_end_to_end():
    quiet = [DAY0 + timedelta(days=i) for i in range(10)]
    rows = [(d, 1e10, 5e9, 2.0) for d in quiet]
    # volume 单位=手: amount = volume × 100 × 均价, vwap = 2e10/1e8/100 = 2.0
    rows.append((TODAY, 2e10, 1e8, 2.1))
    history = _history(quiet, [DAY0 + timedelta(days=i) for i in range(10, 50)])
    ctx = estimate.build_context(
        now=datetime(2026, 11, 18, 14, 0, tzinfo=CN_TZ),
        session_state="open",
        bars={"510300": _bars("510300", rows)},
        history=history,
        index_closes=[100.0 - i for i in range(30)],  # 末值最低 → 低位
    )
    assert ctx["baseline_daily_total"] == 1e10
    assert ctx["today_amount"] == 2e10
    assert ctx["index_pct"] == 0.0
    assert ctx["vwap"] == 2.0  # 元/份, 与 close 同量纲
    result = estimate.compute(ctx)
    assert result["status"] == "ok"
    assert result["value"] > 0


NOW = datetime(2026, 11, 18, 14, 0, tzinfo=CN_TZ)
QUIET = [DAY0 + timedelta(days=i) for i in range(10)]
ACTIVE = [DAY0 + timedelta(days=i) for i in range(10, 50)]
INDEX_LOW = [100.0 - i for i in range(30)]


def _cat_bars(code: str, quiet_amount: float, today_amount: float | None) -> pl.DataFrame:
    rows = [(d, quiet_amount, 5e9, 2.0) for d in QUIET]
    if today_amount is not None:
        rows.append((TODAY, today_amount, 1e8, 2.1))
    return _bars(code, rows)


def test_cumulative_skips_missing():
    assert estimate._cumulative([1, None, -2, 3]) == [1.0, 1.0, -1.0, 2.0]


def test_compute_categories_independent_amounts():
    """两类各自用自己的二级 bars 算基线/放量, 结果互不影响。"""
    result = estimate.compute_categories(
        now=NOW,
        session_state="open",
        bars={
            "510300": _cat_bars("510300", 1e10, 2e10),   # 放量 → ok
            "512100": _cat_bars("512100", 5e9, 5.5e9),   # 未放量 → normal
        },
        history=_history(QUIET, ACTIVE),
        index_closes=INDEX_LOW,
        cat_by_code={"510300": "沪深300", "512100": "中证1000"},
    )
    assert set(result) == {"沪深300", "中证1000"}
    assert result["沪深300"]["status"] == "ok" and result["沪深300"]["value"] > 0
    assert result["中证1000"]["status"] == "normal" and result["中证1000"]["value"] is None


def test_compute_categories_no_today_bar():
    """某分类当日无二级 bar → no_today, 不填 0。"""
    result = estimate.compute_categories(
        now=NOW,
        session_state="open",
        bars={
            "510300": _cat_bars("510300", 1e10, 2e10),
            "512100": _cat_bars("512100", 5e9, None),
        },
        history=_history(QUIET, ACTIVE),
        index_closes=INDEX_LOW,
        cat_by_code={"510300": "沪深300", "512100": "中证1000"},
    )
    assert result["中证1000"]["status"] == "no_today"
    assert result["中证1000"]["value"] is None


def test_compute_categories_cumulative_position_and_fallback():
    """分类一级净买卖累计末值最高 → 仓位高 → 与低位指数矛盾 → no_direction;
    无分类历史则回退全局持仓 → 低位 → 仍可给出买向估算。"""
    history = _history(QUIET, ACTIVE)
    history["categories"] = {"沪深300": [1e9] * len(history["dates"])}
    result = estimate.compute_categories(
        now=NOW,
        session_state="open",
        bars={
            "510300": _cat_bars("510300", 1e10, 2e10),
            "512100": _cat_bars("512100", 5e9, 1e10),
        },
        history=history,
        index_closes=INDEX_LOW,
        cat_by_code={"510300": "沪深300", "512100": "中证1000"},
    )
    assert result["沪深300"]["status"] == "no_direction"
    assert result["沪深300"]["value"] is None
    assert result["中证1000"]["status"] == "ok" and result["中证1000"]["value"] > 0
