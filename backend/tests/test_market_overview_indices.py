"""核心指数行情装配: 实时缓存缺某只(如新增的北证50)时用日K补齐。"""
from __future__ import annotations

from datetime import date

import polars as pl

from app.services.index_const import CORE_INDEX_SYMBOLS
from app.services.market_overview_builder import _index_quotes


class _Repo:
    def __init__(self, rows):
        self.rows = rows
        self.params: list[list] = []

    def execute_all(self, sql, params):
        self.params.append(list(params))
        return self.rows


class _QuoteService:
    def __init__(self, rows):
        self.df = pl.DataFrame(rows, schema={
            "symbol": pl.String, "name": pl.String, "last_price": pl.Float64,
            "prev_close": pl.Float64, "change_pct": pl.Float64,
        })

    def get_index_quotes(self, symbols):
        return self.df.filter(pl.col("symbol").is_in(symbols))


def test_missing_index_filled_from_daily():
    cached = [
        {"symbol": s, "name": None, "last_price": 100.0, "prev_close": 99.0, "change_pct": 1.01}
        for s in CORE_INDEX_SYMBOLS if s != "899050.BJ"
    ]
    repo = _Repo([("899050.BJ", date(2026, 11, 13), 876.331, 908.072)])
    out = _index_quotes(repo, _QuoteService(cached))

    assert [r["symbol"] for r in out] == list(CORE_INDEX_SYMBOLS)
    bj = out[-1]
    assert bj["name"] == "北证50"
    assert bj["last_price"] == 876.331
    assert abs(bj["change_pct"] - (876.331 - 908.072) / 908.072 * 100) < 1e-9  # 百分数口径, 与实时缓存一致
    # 只查缺的那一只, 不重复扫已有实时读数的指数
    assert repo.params == [["899050.BJ", None, None]]


def test_prev_close_passed_through_for_intraday_reference_line():
    """看板「指数分时」用 out["prev_close"] 画昨收线: 装配时不能丢掉它。"""
    cached = [{"symbol": s, "name": None, "last_price": 100.0, "prev_close": 99.0, "change_pct": 1.01}
              for s in CORE_INDEX_SYMBOLS]
    out = _index_quotes(_Repo([]), _QuoteService(cached))
    assert [r["prev_close"] for r in out] == [99.0] * len(CORE_INDEX_SYMBOLS)


def test_no_quotes_at_all_falls_back_for_every_index():
    repo = _Repo([])
    out = _index_quotes(repo, None)
    assert [r["symbol"] for r in out] == list(CORE_INDEX_SYMBOLS)
    assert repo.params == [[*CORE_INDEX_SYMBOLS, None, None]]


def test_intraday_indices_fills_missing_symbol_from_daily(monkeypatch):
    """/api/intraday/indices 也要补缺标的: 侧栏/看板走这个端点, 不能只在整批为空时兜底。"""
    from types import SimpleNamespace

    from app.api import intraday

    cached = pl.DataFrame({
        "symbol": ["000001.SH"], "name": [None],
        "last_price": [3634.35], "change_pct": [-0.5875],
    })
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        quote_service=SimpleNamespace(get_index_quotes=lambda syms: cached),
        repo=_Repo([("899050.BJ", date(2026, 11, 13), 876.331, 908.072)]),
    )))

    body = intraday.index_quotes(request, symbols="000001.SH,899050.BJ")
    assert body["source"] == "index_daily"
    assert {r["symbol"] for r in body["rows"]} == {"000001.SH", "899050.BJ"}
    bj = next(r for r in body["rows"] if r["symbol"] == "899050.BJ")
    assert bj["last_price"] == 876.331


def test_intraday_indices_no_symbols_empty_cache_falls_back_to_all():
    """未指定 symbol 且缓存为空 → 兜底全量 (与改动前一致), 不缩到核心清单。"""
    from types import SimpleNamespace

    from app.api import intraday

    repo = _Repo([("000300.SH", date(2026, 11, 13), 4000.0, 3900.0)])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        quote_service=None, repo=repo,
    )))

    body = intraday.index_quotes(request, symbols=None)
    assert body["source"] == "index_daily"
    assert [r["symbol"] for r in body["rows"]] == ["000300.SH"]
    assert repo.params == [[]]  # 不限定代码, 由 SQL 返回全量


def test_intraday_indices_stays_realtime_when_cache_complete():
    from types import SimpleNamespace

    from app.api import intraday

    cached = pl.DataFrame({
        "symbol": ["000001.SH"], "name": [None],
        "last_price": [3634.35], "change_pct": [-0.5875],
    })
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        quote_service=SimpleNamespace(get_index_quotes=lambda syms: cached),
        repo=_Repo([]),
    )))

    body = intraday.index_quotes(request, symbols="000001.SH")
    assert body["source"] == "realtime"
    assert body["count"] == 1
