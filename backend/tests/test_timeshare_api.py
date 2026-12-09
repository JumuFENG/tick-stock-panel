"""分时 API 与指数分时改造: 出口形状、历史日只读本地、指数优先分时回落分钟K。"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import polars as pl
import pytest

from app.api import indices, kline
from app.services import timeshare


def _ts_df() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": ["600519.SH"] * 2,
            "datetime": [datetime(2026, 11, 13, 9, 31), datetime(2026, 11, 13, 9, 32)],
            "close": [10.0, 10.5],
            "volume": [100.0, 200.0],
            "amount": [1.0e5, 2.0e5],
            "avg_price": [10.2, 10.3],
        },
    )


def _raw(resp) -> bytes:
    """响应体: 未压缩时 _gzip_raw 直接返回 bytes, 压缩时是 Response(content=...)。"""
    return bytes(getattr(resp, "body", resp))


def _request() -> SimpleNamespace:
    repo = MagicMock()
    repo.store = SimpleNamespace(data_dir=None)
    repo.resolve_asset_type.return_value = "stock"
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(repo=repo, capabilities=MagicMock())),
        headers={},
    )


def test_timeshare_endpoint_shape_and_ohlc_compat():
    with patch.object(kline.timeshare, "latest_day", return_value=date(2026, 11, 13)), \
         patch.object(kline.timeshare, "ensure_day", return_value=_ts_df()), \
         patch.object(kline, "_get_previous_closes", return_value={date(2026, 11, 13): 9.9}):
        resp = kline.get_timeshare(_request(), {"symbols": ["600519.SH"]})
    body = json.loads(_raw(resp))
    assert body["date"] == "2026-11-13"
    assert body["source"] == "timeshare"
    assert body["prev_close"] == 9.9
    row = body["data"]["600519.SH"][0]
    # 分时无 OHLC, 出口补齐 (= close), 前端图表契约不变
    assert (row["open"], row["high"], row["low"]) == (10.0, 10.0, 10.0)
    assert row["avg_price"] == 10.2


def test_timeshare_endpoint_empty_response():
    with patch.object(kline.timeshare, "latest_day", return_value=date(2026, 11, 13)), \
         patch.object(kline.timeshare, "ensure_day", return_value=pl.DataFrame()):
        resp = kline.get_timeshare(_request(), {"symbols": ["600519.SH"]})
    body = json.loads(_raw(resp))
    assert body["data"] == {}
    assert body["source"] == "empty"


def test_timeshare_endpoint_requires_symbols_and_rejects_over_limit():
    from fastapi import HTTPException

    assert kline.get_timeshare(_request(), {})["source"] == "empty"
    with patch.object(kline, "_batch_symbols_limit", return_value=2), pytest.raises(HTTPException):
        kline.get_timeshare(_request(), {"symbols": ["1.SH", "2.SH", "3.SH"]})


@pytest.fixture(autouse=True)
def _clear_index_cache():
    indices._index_minute_cache.clear()
    indices._PREV_CLOSE_CACHE.clear()
    yield
    indices._index_minute_cache.clear()
    indices._PREV_CLOSE_CACHE.clear()


def _index_request() -> SimpleNamespace:
    repo = MagicMock()
    repo.get_index_instruments.return_value = pl.DataFrame({"symbol": ["000001.SH"], "name": ["上证指数"]})
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(repo=repo, capabilities=MagicMock())))


def test_index_minute_prefers_timeshare():
    today = date(2026, 11, 13)
    with patch.object(indices, "cn_today", return_value=today), \
         patch.object(indices.timeshare, "resolve_provider", return_value=(object(), None)), \
         patch.object(indices.timeshare, "ensure_day", return_value=_ts_df()) as ensure, \
         patch.object(indices.kline_sync, "fetch_minute_single") as minute:
        result = indices.get_index_minute(_index_request(), symbol="000001.SH", trade_date=today)
    ensure.assert_called_once()
    minute.assert_not_called()
    assert result["source"] == "live"
    assert result["rows"][0]["avg_price"] == 10.2
    assert result["rows"][0]["high"] == 10.0  # OHLC 兼容补列


def test_index_minute_returns_prev_close_from_daily():
    """分时图需要昨收线: 取 day 之前最近一根指数日K收盘价, 不用实时行情的昨收
    (周末/盘前它指的是另一个交易日)。"""
    today = date(2026, 11, 13)
    request = _index_request()
    request.app.state.repo.get_daily_asset.return_value = pl.DataFrame({
        "date": [date(2026, 11, 11), date(2026, 11, 12)], "close": [10.0, 11.0],
    })
    with patch.object(indices, "cn_today", return_value=today), \
         patch.object(indices.timeshare, "resolve_provider", return_value=(object(), None)), \
         patch.object(indices.timeshare, "ensure_day", return_value=_ts_df()):
        result = indices.get_index_minute(request, symbol="000001.SH", trade_date=today)
    assert result["prev_close"] == 11.0
    assert request.app.state.repo.get_daily_asset.call_args.args[:2] == ("index", "000001.SH")


def test_index_minute_prev_close_none_without_daily():
    today = date(2026, 11, 13)
    request = _index_request()
    request.app.state.repo.get_daily_asset.return_value = pl.DataFrame()
    with patch.object(indices, "cn_today", return_value=today), \
         patch.object(indices.timeshare, "resolve_provider", return_value=(object(), None)), \
         patch.object(indices.timeshare, "ensure_day", return_value=_ts_df()):
        result = indices.get_index_minute(request, symbol="000001.SH", trade_date=today)
    assert result["prev_close"] is None


def test_index_minute_falls_back_to_minute_kline():
    today = date(2026, 11, 13)
    bars = pl.DataFrame({"datetime": ["2026-11-13 09:31:00"], "open": [1.0], "high": [1.2],
                         "low": [0.9], "close": [1.1], "volume": [1.0], "amount": [None]})
    with patch.object(indices, "cn_today", return_value=today), \
         patch.object(indices.timeshare, "resolve_provider", return_value=(object(), None)), \
         patch.object(indices.timeshare, "ensure_day", return_value=pl.DataFrame()), \
         patch.object(indices.kline_sync, "fetch_minute_single", return_value=bars) as minute:
        result = indices.get_index_minute(_index_request(), symbol="000001.SH", trade_date=today)
    minute.assert_called_once()
    assert result["rows"][0]["close"] == 1.1
    assert "avg_price" not in result["rows"][0]


def test_index_minute_without_timeshare_provider_skips_it():
    today = date(2026, 11, 13)
    bars = pl.DataFrame({"datetime": ["2026-11-13 09:31:00"], "open": [1.0], "high": [1.2],
                         "low": [0.9], "close": [1.1], "volume": [1.0], "amount": [None]})
    with patch.object(indices, "cn_today", return_value=today), \
         patch.object(indices.timeshare, "resolve_provider", return_value=(None, None)), \
         patch.object(indices.timeshare, "ensure_day") as ensure, \
         patch.object(indices.kline_sync, "fetch_minute_single", return_value=bars):
        indices.get_index_minute(_index_request(), symbol="000001.SH", trade_date=today)
    ensure.assert_not_called()


def test_history_date_does_not_fetch_from_provider(tmp_path):
    """历史日期: 只读本地分区, 不打上游 (上游没有历史分时)。"""
    class _Repo:
        store = SimpleNamespace(data_dir=tmp_path)

        def get_timeshare_batch(self, day, symbols):
            return pl.DataFrame()

    with patch.object(timeshare, "latest_day", return_value=date(2026, 11, 13)), \
         patch.object(timeshare, "_fetch") as fetch:
        out = timeshare.ensure_day(_Repo(), date(2026, 9, 1), ["600519.SH"])
    fetch.assert_not_called()
    assert out.is_empty()


def test_latest_day_walks_back_at_weekend():
    today = date(2026, 11, 15)  # 周日

    class _Repo:
        def get_index_daily(self, symbol, start, end, columns=None):
            assert end == today and start <= today - timedelta(days=6)
            return pl.DataFrame({"date": [date(2026, 11, 13)]})

    with patch.object(timeshare, "cn_today", return_value=today), \
         patch.object(timeshare.trading_day, "is_trading_day", return_value=False):
        assert timeshare.latest_day(_Repo()) == date(2026, 11, 13)
