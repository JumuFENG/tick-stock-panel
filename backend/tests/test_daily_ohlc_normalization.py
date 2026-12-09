"""上游 one-tick 取整矛盾在数据归一化时修正, 大偏差仍按原校验拦截。"""
from __future__ import annotations

from datetime import date

import polars as pl
from tivelo_data.legacy.daily_validation import invalid_daily_rows
from tivelo_data.legacy.normalizer import normalize_daily, normalize_ohlc_rounding

DAY = date(2026, 11, 3)


def _frame(*, open=10.0, high=10.0, low=9.0, close=10.0) -> pl.DataFrame:
    return pl.DataFrame({
        "symbol": ["399006.SZ"], "date": [DAY],
        "open": [open], "high": [high], "low": [low], "close": [close],
        "volume": [100.0], "amount": [1000.0],
    })


def test_high_below_close_by_one_tick_is_fixed():
    out = normalize_ohlc_rounding(_frame(high=10.0, close=10.01))
    assert out["high"][0] == 10.01
    assert invalid_daily_rows(out, DAY).is_empty()


def test_low_above_open_by_one_tick_is_fixed():
    out = normalize_ohlc_rounding(_frame(open=10.0, high=10.1, low=10.001, close=10.0))
    assert out["low"][0] == 10.0
    assert invalid_daily_rows(out, DAY).is_empty()


def test_real_ohlc_contradiction_is_not_hidden():
    out = normalize_ohlc_rounding(_frame(high=9.9, close=10.0))
    assert out["high"][0] == 9.9
    assert not invalid_daily_rows(out, DAY).is_empty()


def test_provider_normalization_applies_the_fix():
    rows = {"399006.SZ": [{
        "date": DAY, "open": 10.0, "high": 10.0, "low": 9.0, "close": 10.01,
        "volume": 100.0, "amount": 1000.0,
    }]}
    out = normalize_daily(rows, source="pylone")
    assert out["high"][0] == 10.01
    assert invalid_daily_rows(out, DAY).is_empty()
