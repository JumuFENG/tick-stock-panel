"""PyloneProvider 契约测试。

不依赖真实网络: 用假客户端返回 pylone 的位置数组/快照字典, 验证批量分片、
符号映射、列序 (date, open, close, high, low, ...)、成交量口径(pylone 设计上
统一存股数 → 手 ÷100, 不按资产类型分支)、窗口过滤、实时/五档字段映射与可用性探测。
"""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

from app.market_time import CN_TZ
from app.plugins.pylone import provider as pp
from app.plugins.pylone.client import PyloneError
from app.plugins.pylone.provider import PyloneProvider


class _FakeClient:
    def __init__(
        self,
        bars: dict[str, list[list]] | None = None,
        kinds: dict[str, str] | None = None,
        quotes: dict[str, dict] | None = None,
        quit_codes: set[str] | None = None,
        error: Exception | None = None,
        timeshare: dict[str, list[list]] | None = None,
        trading_days: list[str] | None = None,
    ):
        self.bars = bars or {}
        self.timeshare = timeshare or {}
        self.trading_days = trading_days or ["2026-11-25"]
        self.kinds = kinds or {}
        self.quote_rows = quotes or {}
        self.quit_codes = quit_codes or set()
        self.error = error
        self.calls: list[tuple[list[str], str | None, int | None]] = []

    def stock_info(self) -> list[dict]:
        return [
            {
                "code": code,
                "name": code,
                "typekind": kind,
                "quit_date": "2020-01-01" if code in self.quit_codes else None,
            }
            for code, kind in self.kinds.items()
        ]

    def klines(
        self,
        codes: list[str],
        kltype: int = 101,
        start: str | None = None,
        length: int | None = None,
    ) -> dict[str, list[list]]:
        self.calls.append((list(codes), start, length))
        if self.error:
            raise self.error
        return {c: self.bars[c] for c in codes if c in self.bars}

    def quotes(self, codes: list[str]) -> dict[str, dict]:
        self.calls.append((list(codes), None, None))
        if self.error:
            raise self.error
        return {c: self.quote_rows[c] for c in codes if c in self.quote_rows}

    def tlines(self, codes: list[str]) -> dict[str, list[list]]:
        self.calls.append((list(codes), None, None))
        if self.error:
            raise self.error
        return {c: self.timeshare[c] for c in codes if c in self.timeshare}

    def trading_dates(self, length: int = 1) -> list[str]:
        return self.trading_days[-length:]


def _provider(client: _FakeClient) -> PyloneProvider:
    provider = PyloneProvider()
    provider._get_client = lambda: client  # type: ignore[method-assign]
    return provider


def test_symbol_mapping():
    assert pp._pylone_code("600519.SH") == "sh600519"
    assert pp._pylone_code("000001.SZ") == "sz000001"
    assert pp._pylone_code("920000.BJ") == "bj920000"
    assert pp._pylone_code("600519") == "600519"
    assert pp._panel_symbol("sh600519") == "600519.SH"
    assert pp._panel_symbol("000001") is None


def test_daily_column_order_units_and_window():
    bars = {
        "sh600519": [
            ["2026-09-30", 1.0, 1.0, 1.0, 1.0, 100, 1.0],  # 窗口外, 应被过滤
            ["2026-10-30", 10.0, 10.5, 11.0, 9.5, 1_234_500, 1.0e7],
        ],
        "sh510300": [["2026-10-30", 4.0, 4.1, 4.2, 3.9, 2_000_000, 8.0e6]],
    }
    client = _FakeClient(bars, {"sh600519": "ABStock", "sh510300": "ETF"})
    provider = _provider(client)
    frames = list(provider.iter_daily(
        ["600519.SH", "510300.SH"], datetime(2026, 10, 1), datetime(2026, 10, 31)
    ))
    df = frames[0]

    # 两个标的走同一批量请求, 而不是逐标的请求
    assert client.calls == [(["sh600519", "sh510300"], "2026-10-01", None)]
    assert df.columns == ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]
    stock = df.filter(df["symbol"] == "600519.SH").row(0, named=True)
    # 列序: date, open, close, high, low → open/high/low/close 不能按位置顺读
    assert (stock["open"], stock["high"], stock["low"], stock["close"]) == (10.0, 11.0, 9.5, 10.5)
    assert stock["volume"] == 12_345  # 股 → 手 (股票/ETF 同一口径)
    assert stock["amount"] == 1.0e7
    etf = df.filter(df["symbol"] == "510300.SH").row(0, named=True)
    assert etf["volume"] == 20_000  # 股 → 手
    assert df.height == 2


def test_daily_splits_into_batches():
    codes = [f"{600000 + i}.SH" for i in range(101)]
    bars = {f"sh{600000 + i}": [["2026-10-30", 1.0, 1.0, 1.0, 1.0, 10_000, 1.0]] for i in range(101)}
    client = _FakeClient(bars, {code: "ABStock" for code in bars})
    df = _provider(client).get_daily(codes, datetime(2026, 10, 1), datetime(2026, 10, 31))
    assert [len(call[0]) for call in client.calls] == [100, 1]
    assert df.height == 101


def test_daily_volume_is_shares_to_hand_for_unknown_symbol():
    client = _FakeClient({"sh600001": [["2026-10-30", 1.0, 1.0, 1.0, 1.0, 10_000, 1.0]]}, {})
    df = _provider(client).get_daily(["600001.SH"], datetime(2026, 10, 1), datetime(2026, 10, 31))
    assert df["volume"].to_list() == [100]


def test_fetch_failure_is_soft():
    client = _FakeClient(error=PyloneError("boom"))
    df = _provider(client).get_daily(["600519.SH"], datetime(2026, 10, 1), datetime(2026, 10, 31))
    assert df.is_empty()


def _minute_bar(stamp: str, **prices) -> list:
    """pylone 1m 位置数组: [time, open, close, high, low, volume(股), amount(元)]。"""
    o = prices.get("open", 10.0)
    c = prices.get("close", 10.1)
    return [stamp, o, c, prices.get("high", 10.2), prices.get("low", 9.9), 123_400, 1.0e6]


def test_minute_column_order_units_window_and_batching():
    bars = {
        "sh600519": [
            _minute_bar("2026-10-30 15:00"),  # 窗口外, 应被过滤
            _minute_bar("2026-11-02 09:31", open=10.0, close=10.5, high=10.8, low=9.8),
            _minute_bar("2026-11-02 09:32", open=10.5, close=10.4, high=10.6, low=10.3),
        ],
        "sz000001": [_minute_bar("2026-11-02 09:31")],
    }
    symbols = ["600519.SH", "000001.SZ"] + [f"{600000 + i}.SH" for i in range(99)]
    client = _FakeClient(bars, {})
    provider = _provider(client)
    done: list[tuple[int, int]] = []
    df = provider.get_minute(
        symbols, datetime(2026, 11, 2), datetime(2026, 11, 2, 15), on_chunk_done=lambda c, t: done.append((c, t)),
    )

    # 批量分片: 101 只 → 100 + 1, 一次 1m 请求带尾部根数
    assert [len(call[0]) for call in client.calls] == [100, 1]
    assert client.calls[0][2] == pp._MINUTE_LENGTH
    assert done == [(1, 2), (2, 2)]
    assert df.columns == ["symbol", "datetime", "open", "high", "low", "close", "volume", "amount"]
    assert df.height == 3  # 窗口外的 10-30 被过滤

    stock = df.filter(df["symbol"] == "600519.SH").sort("datetime").row(0, named=True)
    # 列序: time, open, close, high, low → 不能按位置顺读 OHLC
    assert (stock["open"], stock["high"], stock["low"], stock["close"]) == (10.0, 10.8, 9.8, 10.5)
    assert stock["volume"] == 1234  # 股 → 手
    assert stock["amount"] == 1.0e6
    assert stock["datetime"] == datetime(2026, 11, 2, 9, 31)
    assert df.filter(df["symbol"] == "000001.SZ").height == 1


def test_minute_rejects_other_freq_and_soft_fails():
    client = _FakeClient({"sh600519": [_minute_bar("2026-11-02 09:31")]}, {})
    provider = _provider(client)
    done: list[tuple[int, int]] = []
    df = provider.get_minute(
        ["600519.SH"], None, None, freq="5m", on_chunk_done=lambda c, t: done.append((c, t)),
    )
    assert df.is_empty() and df.columns == list(pp._MINUTE_SCHEMA)
    assert client.calls == [] and done == [(0, 0)]

    broken = _provider(_FakeClient(error=PyloneError("boom")))
    assert broken.get_minute(["600519.SH"], None, None).is_empty()


def _quote_row(**overrides) -> dict:
    row = {
        "name": "贵州茅台",
        "price": 1392.05,
        "lclose": 1354.0,
        "open": 1363.0,
        "high": 1393.37,
        "low": 1352.98,
        "volume": 5_992_700,  # 股
        "amount": 8.257_38e9,
        "change": 0.0281,
        "change_px": 38.05,
        "turnover": 0.0048,
        "amplitude": 0.0298,
        "date": "2026-10-30",
        "time": "15:00:00",
    }
    row.update(overrides)
    return row


def test_realtime_maps_units_and_excludes_indices_and_delisted(monkeypatch):
    monkeypatch.setattr(pp, "_pull_etf", lambda: True)
    client = _FakeClient(
        kinds={"sh600519": "ABStock", "sh510300": "ETF", "sh000001": "Index", "sh600000": "ABStock"},
        quit_codes={"sh600000"},
        quotes={
            "sh600519": _quote_row(),
            "sh510300": _quote_row(price=4.065, volume=2_113_001_400),
            "sh000001": _quote_row(price=3900.0),
            "sh600000": _quote_row(),
        },
    )
    records = _provider(client).get_realtime()

    assert client.calls == [(["sh600519", "sh510300"], None, None)]
    by_symbol = {r["symbol"]: r for r in records}
    assert set(by_symbol) == {"600519.SH", "510300.SH"}
    stock = by_symbol["600519.SH"]
    assert stock["last_price"] == 1392.05
    assert stock["prev_close"] == 1354.0
    assert stock["volume"] == 59_927  # 股 → 手
    assert (stock["change_pct"], stock["turnover_rate"], stock["amplitude"]) == (0.0281, 0.0048, 0.0298)
    assert stock["timestamp"] == int(datetime(2026, 10, 30, 15, 0, tzinfo=CN_TZ).timestamp() * 1000)
    assert by_symbol["510300.SH"]["volume"] == 21_130_014


def test_realtime_skips_etf_and_lof_when_pull_etf_disabled(monkeypatch):
    """realtime_pull_etf 关闭(默认): ETF/LOF 不进请求, 股票照常。"""
    monkeypatch.setattr(pp, "_pull_etf", lambda: False)
    client = _FakeClient(
        kinds={"sh600519": "ABStock", "sh510300": "ETF", "sh501018": "LOF"},
        quotes={
            "sh600519": _quote_row(),
            "sh510300": _quote_row(price=4.065),
            "sh501018": _quote_row(price=1.2),
        },
    )
    records = _provider(client).get_realtime()

    assert client.calls == [(["sh600519"], None, None)]
    assert [r["symbol"] for r in records] == ["600519.SH"]


def test_realtime_splits_into_batches(monkeypatch):
    """实时快照按 100 只/批分片: 单次调用内上游分组少, 挂起风险低。"""
    monkeypatch.setattr(pp, "_pull_etf", lambda: True)
    codes = [f"sh{600000 + i}" for i in range(101)]
    client = _FakeClient(
        kinds={c: "ABStock" for c in codes},
        quotes={c: _quote_row() for c in codes},
    )
    records = _provider(client).get_realtime()

    assert [len(call[0]) for call in client.calls] == [100, 1]
    assert len(records) == 101


def test_realtime_symbols_pulls_only_demand_and_soft_fails():
    """按需补拉: 只请求传入标的, 去重, 单位与全量快照一致; 失败返回 None。"""
    client = _FakeClient(
        quotes={"sh510300": _quote_row(price=4.065, volume=2_113_001_400)},
    )
    records = _provider(client).get_realtime_symbols(["510300.SH", "510300.SH"])

    assert client.calls == [(["sh510300"], None, None)]
    assert [r["symbol"] for r in records] == ["510300.SH"]
    assert records[0]["volume"] == 21_130_014  # 股 → 手
    assert _provider(client).get_realtime_symbols([]) == []

    broken = _provider(_FakeClient(error=PyloneError("boom")))
    assert broken.get_realtime_symbols(["510300.SH"]) is None


def test_realtime_indices_passthrough_volume_and_keep_cache_on_error():
    client = _FakeClient(
        kinds={"sh000001": "Index"},
        quotes={"sh000001": _quote_row(price=3900.0, volume=49_797_394_000)},
    )
    records = _provider(client).get_realtime_indices(["000001.SH", "399001.SZ"])
    assert [r["symbol"] for r in records] == ["000001.SH"]
    assert records[0]["volume"] == 49_797_394_000  # 指数无手口径, 透传
    assert records[0]["timestamp"] == int(datetime(2026, 10, 30, 15, 0, tzinfo=CN_TZ).timestamp() * 1000)

    broken = _provider(_FakeClient(error=PyloneError("boom")))
    assert broken.get_realtime_indices(["000001.SH"]) is None


def test_depth_units_and_empty_depth_skipped():
    depth_row = _quote_row(**{f"bid{i}": 1392.0 - i * 0.1 for i in range(1, 6)})
    depth_row.update({f"bid{i}_volume": 10_000 * i for i in range(1, 6)})
    depth_row.update({f"ask{i}": 1392.1 + i * 0.1 for i in range(1, 6)})
    depth_row.update({f"ask{i}_volume": 20_000 * i for i in range(1, 6)})
    client = _FakeClient(
        kinds={"sh600519": "ABStock", "sh600000": "ABStock"},
        quotes={"sh600519": depth_row, "sh600000": _quote_row()},
    )
    out = _provider(client).get_depth_batch(["600519.SH", "600000.SH"])

    assert set(out) == {"600519.SH"}  # 全零盘口(停牌/指数)不返回
    entry = out["600519.SH"]
    assert entry["bid_prices"][0] == 1391.9
    assert entry["bid_volumes"] == [100, 200, 300, 400, 500]  # 股 → 手
    assert entry["ask_volumes"] == [200, 400, 600, 800, 1000]
    assert entry["timestamp"] == int(datetime(2026, 10, 30, 15, 0, tzinfo=CN_TZ).timestamp() * 1000)


def test_timeshare_column_order_units_and_batching():
    ts = {
        "sh600519": [
            ["2026-11-13 09:31", 1397.51, 8_640_000, 1.20788524e8, 1398.0153],
            ["2026-11-13 15:00", 1400.0, 1_000_000, 1.4e7, 1399.0],
        ],
        "sh510300": [["2026-11-13 09:31", 4.121, 12_607_500, 5.1976855e7, 4.122693]],
    }
    client = _FakeClient(kinds={"sh600519": "ABStock", "sh510300": "ETF"}, timeshare=ts)
    df = _provider(client).get_timeshare(["600519.SH", "510300.SH"])

    # 一个批量请求覆盖两只, 不是逐标的
    assert client.calls == [(["sh600519", "sh510300"], None, None)]
    assert df.columns == ["symbol", "datetime", "close", "volume", "amount", "avg_price"]
    assert df.height == 3
    stock = df.filter(df["symbol"] == "600519.SH").row(0, named=True)
    # 分时价即 close (无 OHLC 列), volume 股 → 手不按资产类型分支
    assert stock["close"] == 1397.51
    assert stock["volume"] == 86_400
    assert stock["amount"] == 1.20788524e8
    assert stock["avg_price"] == 1398.0153
    assert "open" not in df.columns


def test_timeshare_batches_and_tolerates_bad_rows():
    codes = [f"{600000 + i}.SH" for i in range(101)]
    ts = {f"sh{600000 + i}": [["2026-11-13 09:31", 1.0, 10_000, 1.0e4, 1.0]] for i in range(101)}
    ts["sh600000"].append(["bad-time", 1.0, 1, 1, 1.0])  # 时间无法解析 → 丢行不报错
    ts["sh600000"].append(["2026-11-13 09:32"])  # 列不足 → 丢行
    client = _FakeClient(kinds={c: "ABStock" for c in ts}, timeshare=ts)
    df = _provider(client).get_timeshare(codes)

    assert [len(call[0]) for call in client.calls] == [100, 1]
    assert df.height == 101
    assert df.filter(df["symbol"] == "600000.SH").height == 1


def test_timeshare_batch_failure_returns_empty():
    client = _FakeClient(timeshare={"sh600519": [["2026-11-13 09:31", 1.0, 10_000, 1.0e4, 1.0]]},
                        error=PyloneError("boom"))
    df = _provider(client).get_timeshare(["600519.SH"])
    assert df.is_empty()
    assert df.columns == ["symbol", "datetime", "close", "volume", "amount", "avg_price"]


def test_timeshare_new_interface_hhmm_3_and_5_columns():
    """新 tlines: 3 列第三位是涨跌幅, 不是成交量; 时间只有 HH:MM。"""
    ts = {
        "sh600519": [["09:31", 1397.51, -0.0012], ["15:00", 1400.0, 0.0]],
        "sh000985": [["09:31", 4762.28, 0, 0, 4762.28], ["15:00", 4676.89, 0, 0, 4676.89]],
    }
    client = _FakeClient(timeshare=ts, trading_days=["2026-11-24", "2026-11-25"])
    with patch.object(pp, "cn_now", return_value=datetime(2026, 11, 25, 14, 0)):
        df = _provider(client).get_timeshare(["600519.SH", "000985.SH"])

    stock = df.filter(df["symbol"] == "600519.SH").row(0, named=True)
    assert stock["datetime"] == datetime(2026, 11, 25, 9, 31)
    assert stock["volume"] is None and stock["amount"] is None and stock["avg_price"] is None
    base = df.filter(df["symbol"] == "000985.SH").row(0, named=True)
    assert base["close"] == 4762.28
    assert base["volume"] == 0 and base["amount"] == 0
    assert base["avg_price"] == 4762.28


def test_timeshare_premarket_uses_previous_trading_day():
    client = _FakeClient(
        timeshare={"sh600519": [["09:31", 10.0, 0.0]]},
        trading_days=["2026-11-24", "2026-11-25"],
    )
    with patch.object(pp, "cn_now", return_value=datetime(2026, 11, 25, 9, 0)):
        df = _provider(client).get_timeshare(["600519.SH"])
    assert df["datetime"].to_list() == [datetime(2026, 11, 24, 9, 31)]


def test_timeshare_core_index_avg_scaled_from_csi985():
    client = _FakeClient(
        timeshare={"sh000001": [["09:31", 3500.0, 0.0], ["15:00", 3476.47, 0.0]]},
        quotes={
            "sh000985": {"avg_price": 4746.0, "lclose": 4812.85},
            "sh000001": {"lclose": 3548.37},
        },
    )
    with patch.object(pp, "cn_now", return_value=datetime(2026, 11, 25, 14, 0)):
        df = _provider(client).get_timeshare(["000001.SH"])

    expected = 4746.0 * 3548.37 / 4812.85
    assert df["avg_price"].to_list() == [expected, expected]


def test_timeshare_core_index_avg_stays_null_without_csi985():
    client = _FakeClient(
        timeshare={"sh000001": [["09:31", 3500.0, 0.0]]},
        quotes={"sh000001": {"lclose": 3548.37}},
    )
    with patch.object(pp, "cn_now", return_value=datetime(2026, 11, 25, 14, 0)):
        df = _provider(client).get_timeshare(["000001.SH"])
    assert df["avg_price"].to_list() == [None]


def test_timeshare_declares_dataset_and_previews():
    assert "timeshare" in pp._DATASETS
    client = _FakeClient(timeshare={"sh600519": [
        ["2026-11-13 09:31", 1397.51, 8_640_000, 1.2e8, 1398.0],
    ]})
    preview = _provider(client).test_dataset("timeshare", ["600519.SH"])
    assert preview["rows"] == 1
    assert preview["preview"][0]["datetime"] == "2026-11-13T09:31:00"
    assert preview["preview"][0]["avg_price"] == 1398.0


def test_test_dataset_previews():
    depth_row = _quote_row()
    depth_row.update({f"bid{i}": 1392.0 for i in range(1, 6)})
    depth_row.update({f"bid{i}_volume": 10_000 for i in range(1, 6)})
    depth_row.update({f"ask{i}": 1392.1 for i in range(1, 6)})
    depth_row.update({f"ask{i}_volume": 20_000 for i in range(1, 6)})
    # 预览只拉最近 30 天, 用当天日期避免用例随时间过期
    day = datetime.now().strftime("%Y-%m-%d")
    client = _FakeClient(
        bars={"sh600519": [[day, 10.0, 10.5, 11.0, 9.5, 1_234_500, 1.0e7]]},
        kinds={"sh600519": "ABStock"},
        quotes={"sh600519": depth_row},
    )
    provider = _provider(client)

    daily = provider.test_dataset("daily", ["600519.SH"])
    assert daily["rows"] == 1
    assert daily["preview"][0]["date"] == day

    depth = provider.test_dataset("depth5", ["600519.SH"])
    assert depth["rows"] == 1
    assert depth["preview"][0]["symbol"] == "600519.SH"
    assert depth["preview"][0]["ask_volumes"] == [200] * 5


def test_availability_reports_unreachable(monkeypatch):
    class _Broken:
        def __init__(self, *args, **kwargs):
            pass

        def trading_dates(self, length: int = 1):
            raise PyloneError("connection refused")

        def close(self):
            pass

    monkeypatch.setattr(pp, "PyloneClient", _Broken)
    ok, reason = pp.availability()
    assert ok is False
    assert "pylone" in reason
