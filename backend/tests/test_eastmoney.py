"""东财统一轮询: 取数解析、快照门控、收盘分时落盘、偏好间隔。"""
from __future__ import annotations

from datetime import date

import polars as pl

from app.market_time import cn_today
from app.services import eastmoney, preferences


def test_cumulative_and_cum_at():
    curve = eastmoney._cumulative({"09:30": 10.0, "09:31": 5.0, "09:33": 2.0})
    assert curve == [("09:30", 10.0), ("09:31", 15.0), ("09:33", 17.0)]
    assert eastmoney._cum_at(curve, "09:31") == 15.0
    assert eastmoney._cum_at(curve, "09:32") == 15.0   # 无精确点取前一分钟
    assert eastmoney._cum_at(curve, None) is None
    assert eastmoney._cum_at([], "09:30") is None


def test_fetch_amount_curve_sums_three_indices_and_prev_same_time(monkeypatch):
    """东财默认沪深京 = 上证 + 深证 + 北证50; 昨同刻同源。"""
    today = cn_today().isoformat()
    prev = (cn_today().toordinal() - 1)
    from datetime import date as _date
    prev_s = _date.fromordinal(prev).isoformat()
    rows_by_secid = {
        "1.000001": [f"{today} 09:30,100.0", f"{today} 09:31,20.0",
                     f"{prev_s} 09:30,80.0", f"{prev_s} 09:31,10.0"],
        "0.399001": [f"{today} 09:30,50.0", f"{today} 09:31,10.0",
                     f"{prev_s} 09:30,40.0", f"{prev_s} 09:31,5.0"],
        "0.899050": [f"{today} 09:30,5.0", f"{today} 09:31,1.0",
                     f"{prev_s} 09:30,4.0", f"{prev_s} 09:31,1.0"],
    }

    def fake(url, params):
        return {"data": {"trends": rows_by_secid[params["secid"]]}}

    monkeypatch.setattr(eastmoney, "fetch_json", fake)
    out = eastmoney.fetch_amount_curve()
    assert out["date"] == today
    assert out["last_hhmm"] == "09:31"
    assert out["total"] == 186.0          # (100+20)+(50+10)+(5+1)
    assert out["prev_same_time"] == 140.0  # (80+10)+(40+5)+(4+1)
    assert out["today_curve"] == [("09:30", 155.0), ("09:31", 186.0)]


def test_fetch_amount_curve_returns_none_when_one_index_fails(monkeypatch):
    def fake(url, params):
        return {"data": {"trends": []}} if params.get("secid") == "1.000001" else None
    monkeypatch.setattr(eastmoney, "fetch_json", fake)
    assert eastmoney.fetch_amount_curve() is None


def test_fetch_net_inflow_curve_sums_main_field(monkeypatch):
    today = cn_today().isoformat()
    old = "2020-01-02"

    def fake(url, params):
        return {"data": {"klines": [
            f"{today} 09:31,100.0,-50.0,0,0,0",   # f52=主力净流入
            f"{today} 09:32,-30.0,10.0,0,0,0",
            f"{old} 09:31,999.0,0,0,0,0",         # 非当日忽略
        ]}}

    monkeypatch.setattr(eastmoney, "fetch_json", fake)
    out = eastmoney.fetch_net_inflow_curve()
    assert out["last_hhmm"] == "09:32"
    assert out["total"] == 70.0
    assert out["curve"] == [("09:31", 100.0), ("09:32", 70.0)]


def test_parse_prediction_uses_fifth_field_and_degrades(monkeypatch):
    """东财 data[0][4] = 沪深京预测额; 未登录 data:null 或短行都按 None。"""
    assert eastmoney._parse_prediction({"data": [[0, 1, 2, 3, 1.6e12]]}) == 1.6e12
    assert eastmoney._parse_prediction({"data": None}) is None
    assert eastmoney._parse_prediction({"data": [[0, 1]]}) is None
    assert eastmoney._parse_prediction({"data": [[0, 1, 2, 3, -5.0]]}) is None
    assert eastmoney._parse_prediction(None) is None


def test_fetch_prediction_passes_stock_request_headers(monkeypatch):
    seen = {}

    def fake(url, params, extra_headers=None):
        seen["url"] = url
        seen["headers"] = extra_headers
        return {"data": [[0, 0, 0, 0, 9.9e11]]}

    monkeypatch.setattr(eastmoney, "fetch_json", fake)
    assert eastmoney.fetch_prediction() == 9.9e11
    assert seen["url"] == eastmoney._PREDICTION_URL
    assert seen["headers"]["Ver"] == "10.25.0"


def test_snapshot_correction_only_for_matching_day(monkeypatch):
    snap = {"date": cn_today().isoformat(), "total": 123.0}
    eastmoney.set_snapshot(snap)
    assert eastmoney.correction_for(cn_today()) == snap
    assert eastmoney.correction_for(date(2020, 1, 2)) is None
    eastmoney.set_snapshot(None)
    assert eastmoney.correction_for(cn_today()) is None


def test_save_load_day_roundtrip(tmp_path):
    snap = {
        "date": cn_today().isoformat(),
        "today_curve": [("09:30", 100.0), ("09:31", 150.0)],
        "flow": {"curve": [("09:31", 10.0), ("09:32", -5.0)], "total": -5.0},
    }
    assert eastmoney.save_day(tmp_path, snap) is True
    path = eastmoney._day_path(tmp_path, cn_today())
    assert path.exists()
    df = pl.read_parquet(path)
    assert df.columns == ["time", "amount", "main_net_inflow"]
    loaded = eastmoney.load_day(tmp_path, cn_today())
    assert loaded["total"] == 150.0
    assert loaded["today_curve"] == [("09:30", 100.0), ("09:31", 150.0)]
    assert loaded["flow"]["total"] == -5.0
    # 重复落盘幂等
    assert eastmoney.save_day(tmp_path, snap) is True


def test_save_day_empty_is_noop(tmp_path):
    assert eastmoney.save_day(tmp_path, {"date": cn_today().isoformat()}) is False


def test_eastmoney_interval_clamp(monkeypatch):
    monkeypatch.setattr(preferences, "load", lambda: {"eastmoney_poll_interval": 30})
    assert preferences.get_eastmoney_poll_interval() == 60
    monkeypatch.setattr(preferences, "load", lambda: {"eastmoney_poll_interval": 9999})
    assert preferences.get_eastmoney_poll_interval() == 600
    monkeypatch.setattr(preferences, "load", lambda: {})
    assert preferences.get_eastmoney_poll_interval() == 180
    captured: dict = {}
    monkeypatch.setattr(preferences, "save", lambda updates: captured.update(updates) or {})
    preferences.set_realtime_monitor_config({"eastmoney_poll_interval": 1})
    assert captured["eastmoney_poll_interval"] == 60


def test_builder_applies_eastmoney_correction(monkeypatch):
    import polars as pl

    from app.services import market_overview_builder as b

    class FakeSvc:
        def latest_date(self):
            return cn_today()

        def _load_enriched_for_date(self, _d):
            return pl.DataFrame()

    monkeypatch.setattr(b, "ScreenerService", lambda repo: FakeSvc())
    monkeypatch.setattr(b, "_index_quotes", lambda *a, **k: [])
    monkeypatch.setattr(b.eastmoney, "correction_for", lambda d: {
        "date": d.isoformat(),
        "total": 1.2e12,
        "prev_same_time": 9.0e11,
        "flow": {"total": -3.4e9},
        "amount_prediction": 1.5e12,
    })

    out = b.build_market_overview(repo=object(), as_of=None)
    assert out["amount"]["total"] == 1.2e12
    assert out["amount"]["prev_same_time"] == 9.0e11
    assert out["main_net_inflow"] == -3.4e9
    assert out["amount_prediction"] == 1.5e12


def test_builder_ignores_correction_for_historical_as_of(monkeypatch):
    import polars as pl

    from app.services import market_overview_builder as b

    class FakeSvc:
        def latest_date(self):
            return cn_today()

        def _load_enriched_for_date(self, _d):
            return pl.DataFrame()

    monkeypatch.setattr(b, "ScreenerService", lambda repo: FakeSvc())
    monkeypatch.setattr(b, "_index_quotes", lambda *a, **k: [])

    def should_not_be_called(_d):
        raise AssertionError("历史复盘不应读实时东财快照")

    monkeypatch.setattr(b.eastmoney, "correction_for", should_not_be_called)
    out = b.build_market_overview(repo=object(), as_of=date(2020, 1, 2))
    assert out["main_net_inflow"] is None
    assert out["amount_prediction"] is None
