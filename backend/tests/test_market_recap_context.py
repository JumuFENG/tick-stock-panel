"""复盘提示词补充数据块 — 前一交易日对照 / 指数近期走势 / 已算字段的透传。

归档复盘里 AI 反复反馈: 缺前日成交额与涨停炸板对照、缺支撑压力参照、
缺板块成交额与连板股名单。本文件锁定这些数据块的装配与格式。
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from app.services import market_recap
from app.services.index_const import CORE_INDEX_SYMBOLS


def _make_partitions(root: Path, days: list[str]) -> None:
    enriched = root / "kline_daily_enriched"
    for d in days:
        (enriched / f"date={d}").mkdir(parents=True)


# ---------------------------------------------------------------- 前一交易日

def test_prev_trading_date_picks_latest_earlier_partition(tmp_path):
    _make_partitions(tmp_path, ["2026-11-04", "2026-11-06", "2026-11-09"])

    assert market_recap._prev_trading_date(tmp_path, date(2026, 11, 9)) == date(2026, 11, 6)
    # 复盘日之后/等于最早分区 → None
    assert market_recap._prev_trading_date(tmp_path, date(2026, 11, 4)) is None
    # 目录不存在 → None (不抛异常)
    assert market_recap._prev_trading_date(tmp_path / "missing", date(2026, 11, 9)) is None


def test_prev_day_block_reuses_overview_builder_for_prev_date(monkeypatch, tmp_path):
    _make_partitions(tmp_path, ["2026-11-06", "2026-11-09"])
    prev_overview = {
        "as_of": "2026-11-06",
        "breadth": {"up": 757, "down": 4741, "up_pct": 13.6},
        "limit": {"limit_up": 33, "broken": 17, "limit_down": 15, "seal_rate": 66, "max_boards": 5},
        "amount": {"total": 1.67e12},
        "emotion": {"score": 24, "label": "冰点"},
    }
    calls: list = []

    def _fake(repo, qs, ds, as_of):
        calls.append(as_of)
        return prev_overview

    monkeypatch.setattr(market_recap, "build_market_overview", _fake)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    block = market_recap._build_prev_day_block(repo, None, None, date(2026, 11, 9))

    assert calls == [date(2026, 11, 6)]  # 装配的确实是前一交易日
    assert "## 前一交易日对照(2026-11-06)" in block
    assert "757 / 4741" in block
    assert "33 / 17 / 15" in block
    assert "成交额: 167" in block
    assert "24 (冰点)" in block


def test_prev_day_block_empty_without_earlier_partition(tmp_path, monkeypatch):
    def _fail(*a, **k):
        raise AssertionError("无前日分区时不应装配前日总览")

    monkeypatch.setattr(market_recap, "build_market_overview", _fail)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    assert market_recap._build_prev_day_block(repo, None, None, date(2026, 11, 9)) == ""


def test_prev_day_block_swallows_overview_failure(monkeypatch, tmp_path):
    _make_partitions(tmp_path, ["2026-11-06", "2026-11-09"])

    def _boom(*a, **k):
        raise RuntimeError("integrity gate")

    monkeypatch.setattr(market_recap, "build_market_overview", _boom)
    repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    assert market_recap._build_prev_day_block(repo, None, None, date(2026, 11, 9)) == ""


# ---------------------------------------------------------------- 指数近期走势

class _FakeRepo:
    def __init__(self, rows):
        self._rows = rows
        self.params: list | None = None

    def execute_all(self, sql, params=None):
        self.params = params
        return self._rows


def test_index_history_block_formats_trend_levels_and_mas():
    # 000001.SH 12 个交易日 (date DESC): 收盘 3660 → 3649, high=收盘+5, low=收盘-5
    rows = [
        ("000001.SH", f"2026-11-{i:02d}", 3660 - i + 5, 3660 - i - 5, 3660 - i)
        for i in range(12)
    ]
    repo = _FakeRepo(rows)

    block = market_recap._build_index_history_block(repo, date(2026, 11, 9))

    assert "## 指数近期走势" in block
    assert "- 上证指数: 近10日 3651.00 → 3660.00 (+0.2%)" in block
    assert "近60日高 3665.00 / 低 3644.00" in block  # 60 日窗口不足时按实际条数
    assert "MA5 3658.00" in block
    assert repo.params == [*CORE_INDEX_SYMBOLS, date(2026, 11, 9)]


def test_index_history_block_empty_on_repo_failure():
    repo = SimpleNamespace()  # 无 execute_all → AttributeError 被吞
    assert market_recap._build_index_history_block(repo, date(2026, 11, 9)) == ""

    assert market_recap._build_index_history_block(_FakeRepo([]), date(2026, 11, 9)) == ""


# ---------------------------------------------------------------- 已算字段透传

def test_breadth_block_includes_tier_stock_names_and_new_highs():
    overview = {
        "breadth": {"up": 2242, "down": 3148, "flat": 183, "up_pct": 40.2},
        "amount": {"total": 1.49e12},
        "limit": {
            "limit_up": 36, "broken": 32, "limit_down": 10, "seal_rate": 53, "max_boards": 6,
            "tiers": [
                {"boards": 6, "count": 2, "stocks": [
                    {"symbol": "002584.SZ", "name": "雪人集团", "amount": 1e9},
                    {"symbol": "000733.SZ", "name": "振华科技", "amount": 9e8},
                ]},
                {"boards": 4, "count": 1, "stocks": []},
            ],
        },
        "trend": {"above_ma5_pct": 48, "above_ma20_pct": 34, "above_ma60_pct": 21,
                  "new_high": 45, "new_low": 8},
        "activity": {"avg_turnover": 2.87, "vol_ratio": 0.82},
    }

    block = market_recap._build_breadth_block(overview)

    assert "6板×2(雪人集团、振华科技)" in block
    assert "4板×1" in block
    assert "60日新高 45 家 / 新低 8 家" in block


def test_sector_block_includes_amount_and_count():
    rank = {
        "leading": [{
            "name": "光伏加工设备", "avg_pct": 0.0958,
            "leader": {"name": "XX电源"}, "amount": 8.6e9, "count": 32,
        }],
        "lagging": [],
    }

    block = market_recap._build_sector_block(rank, "概念")

    assert "光伏加工设备(+9.58%" in block
    assert "成交86亿,32只" in block


# ---------------------------------------------------------------- 用户消息组装

def test_user_prompt_inserts_new_blocks_in_order():
    overview = {"as_of": "2026-11-09"}

    prompt = market_recap._build_user_prompt(
        overview, [], "",
        prev_context="## 前一交易日对照(2026-11-06)\n- 情绪温度: 24 (冰点)",
        index_history="## 指数近期走势(近10个交易日收盘, 含复盘日)\n- 上证指数: 近10日",
    )

    assert prompt.index("## 主要指数") < prompt.index("## 指数近期走势") < prompt.index("## 盘面数据")
    assert prompt.index("## 盘面数据") < prompt.index("## 前一交易日对照(2026-11-06)")
    assert prompt.index("## 前一交易日对照") < prompt.index("## 市场情绪")


def test_user_prompt_omits_empty_blocks():
    prompt = market_recap._build_user_prompt({"as_of": "2026-11-09"}, [], "")

    assert "指数近期走势" not in prompt
    assert "前一交易日对照" not in prompt
