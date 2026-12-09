"""东财统一轮询: 取数解析、快照门控、收盘分时落盘、偏好间隔。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from datetime import time as dt_time
from datetime import date
 theirs
from urllib.parse import urlsplit

import httpx
import polars as pl

from app.market_time import CN_TZ, cn_today
from app.services import eastmoney, preferences, timeshare
from app.services import market_overview_builder as b


def test_cumulative_and_cum_at():
    curve = eastmoney._cumulative({"09:30": 10.0, "09:31": 5.0, "09:33": 2.0})
    assert curve == [("09:30", 10.0), ("09:31", 15.0), ("09:33", 17.0)]
    assert eastmoney._cum_at(curve, "09:31") == 15.0
    assert eastmoney._cum_at(curve, "09:32") == 15.0   # 无精确点取前一分钟
    assert eastmoney._cum_at(curve, None) is None
    assert eastmoney._cum_at([], "09:30") is None


def test_fetch_json_uses_ipv4_direct_with_sni(monkeypatch):
    """东财 IPv6 会握手后断连; fetch_json 必须走 IPv4 直连并保留 SNI/Host。"""
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": "ok"}

    class FakeClient:
        def __init__(self, **kwargs):
            captured["timeout"] = kwargs.get("timeout")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def build_request(self, method, url, *, params, headers, extensions):
            captured.update(url=url, params=params, headers=headers, extensions=extensions)
            return "REQ"

        def send(self, req):
            return FakeResponse()

    monkeypatch.setattr(httpx, "Client", FakeClient)
    out = eastmoney.fetch_json("https://push2.eastmoney.com/api/qt/x?a=1", {"b": 2})
    assert out == {"data": "ok"}
    parts = urlsplit(captured["url"])
    assert parts.hostname != "push2.eastmoney.com"        # 直连 IP, 非域名
    assert captured["headers"]["Host"] == "push2.eastmoney.com"
    assert captured["extensions"] == {"sni_hostname": "push2.eastmoney.com"}
    assert captured["params"] == {"b": 2}
    assert captured["timeout"] == 10.0


def test_core_index_secid_mapping():
    assert eastmoney.core_index_secid("000001.SH") == "1.000001"
    assert eastmoney.core_index_secid("399001.SZ") == "0.399001"
    assert eastmoney.core_index_secid("399006.SZ") == "0.399006"
    assert eastmoney.core_index_secid("000680.SH") == "1.000680"
    assert eastmoney.core_index_secid("899050.BJ") == "0.899050"
    assert eastmoney.core_index_secid("600519.SH") is None  # 非核心不打东财


def test_fetch_index_trends_parses_point_avg_volume_amount(monkeypatch):
    """点位取现价 f53 (非开盘 f52)、均价 f58、量 f56 手、额 f57 元; 只留当日行。"""
    today = cn_today().isoformat()
    prev = (cn_today() - timedelta(days=1)).isoformat()
    captured: dict = {}

    def fake_fetch(url, params, extra_headers=None):
        captured.update(params)
        return {"data": {"trends": [
            f"{today} 09:30,3583.12,3583.12,1,2,6734931,8350370816.00,3580.475",
            # f52=1111(开盘, 故意不同), f53=3576.98(点位), f58=3559.35(均价)
            f"{today} 09:31,1111.11,3576.98,1,2,17968644,24685316352.00,3559.350",
            f"{today} 09:32,3500.00,3500.00,1,2,bad,bad,3499.0",  # 量额脏值: 点位仍保留
            f"{prev} 09:30,3500.00,3500.00,1,2,3,4,3499.0",  # 上一交易日: 丢弃
            "bad-row",
        ]}}

    monkeypatch.setattr(eastmoney, "fetch_json", fake_fetch)
    out = eastmoney.fetch_index_trends("1.000001", cn_today())
    assert out == {
        "09:30": (3583.12, 3580.475, 6734931.0, 8350370816.0),
        "09:31": (3576.98, 3559.350, 17968644.0, 24685316352.0),
        "09:32": (3500.00, 3499.0, None, None),
    }
    assert captured["fields2"] == "f51,f52,f53,f54,f55,f56,f57,f58"
    assert captured["secid"] == "1.000001"


def test_fetch_index_trends_failure_returns_none(monkeypatch):
    monkeypatch.setattr(eastmoney, "fetch_json", lambda *a, **k: None)
    assert eastmoney.fetch_index_trends("1.000001", cn_today()) is None


 theirs
def test_fetch_amount_curve_sums_three_indices_and_prev_same_time(monkeypatch):
    """东财默认沪深京 = 上证 + 深证 + 北证50; 昨同刻同源。"""
    today = cn_today().isoformat()
    prev = cn_today().toordinal() - 1
    prev_s = date.fromordinal(prev).isoformat()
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


def test_fetch_net_inflow_curve_uses_last_cumulative_value(monkeypatch):
    """f52 是当日累计净额, 直接取末值; 逐分钟相加会把累计额重复计入放大 ~N/2 倍。"""
    today = cn_today().isoformat()
    old = "2020-01-02"

    def fake(url, params):
        return {"data": {"klines": [
            f"{today} 09:31,100.0,-50.0,0,0,0",   # f52=当日累计主力净流入
            f"{today} 09:32,70.0,10.0,0,0,0",     # 累计值回落, 末值才是当日合计
            f"{old} 09:31,999.0,0,0,0,0",         # 非当日忽略
        ]}}

    monkeypatch.setattr(eastmoney, "fetch_json", fake)
    out = eastmoney.fetch_net_inflow_curve()
    assert out["last_hhmm"] == "09:32"
    assert out["total"] == 70.0
    assert out["curve"] == [("09:31", 100.0), ("09:32", 70.0)]


def test_parse_prediction_uses_fifth_field_and_degrades(monkeypatch):
    """沪深京预测额取 data[0]["4"] (实测 dict) 或数组第 5 项; 异常按 None。"""
    assert eastmoney._parse_prediction({"data": [{"0": 1, "1": 2, "3": 3, "4": 1.6e12}]}) == 1.6e12
    assert eastmoney._parse_prediction({"data": [[0, 1, 2, 3, 1.6e12]]}) == 1.6e12
    assert eastmoney._parse_prediction({"data": None}) is None
    assert eastmoney._parse_prediction({"data": [{"4": "-5.0"}]}) is None
    assert eastmoney._parse_prediction({"data": [[0, 1]]}) is None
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


# ── 轮询时段门控: 午休 / 收盘落盘后不发冗余请求 ──────────────────────

def _freeze_eastmoney_now(monkeypatch, hh: int, mm: int, *, trading: bool = True) -> None:
    from datetime import datetime
    from datetime import time as dt_time

    from app.market_time import CN_TZ

 theirs
    now = datetime.combine(eastmoney.cn_today(), dt_time(hh, mm), tzinfo=CN_TZ)
    monkeypatch.setattr(eastmoney, "cn_now", lambda: now)
    monkeypatch.setattr(eastmoney.trading_day, "is_trading_day", lambda: trading)


def test_run_round_refreshes_only_selected_core_index_timeshare(monkeypatch, tmp_path):
    """只刷新正在看的指数; 东财调用集中在轮询线程的任务队列里。"""
    svc = eastmoney.EastMoneyService(tmp_path)
    monkeypatch.setattr(eastmoney, "fetch_amount_curve", lambda: {
        "date": cn_today().isoformat(), "total": 1.0, "prev_same_time": 1.0,
        "today_curve": [], "last_hhmm": "09:31",
    })
    monkeypatch.setattr(eastmoney, "fetch_net_inflow_curve", lambda: None)
    monkeypatch.setattr(eastmoney, "fetch_prediction", lambda: None)
    monkeypatch.setattr(eastmoney, "set_snapshot", lambda snap: None)
    seen = []
    monkeypatch.setattr(timeshare, "refresh_core_indices",
                        lambda data_dir, day, symbols: seen.append((data_dir, day, symbols)) or 0)

    assert svc.set_index_timeshare("000001.SH") is True
    svc._run_round()
    assert seen == [(tmp_path, cn_today(), ["000001.SH"])]


def test_index_timeshare_task_replaces_previous(monkeypatch, tmp_path):
    """切换指数: 先移出上一只的分时任务, 队列里只留新指数。"""
    svc = eastmoney.EastMoneyService(tmp_path)
    assert svc.set_index_timeshare("000001.SH") is True
    assert svc.set_index_timeshare("399001.SZ") is True
    assert svc.set_index_timeshare("600519.SH") is False  # 非核心指数不入队
    ids = [t["id"] for t in svc.task_list()]
    assert ids == [
        "amount", "flow", "prediction", "index_timeshare:399001.SZ",
    ]


def test_set_index_timeshare_is_idempotent(tmp_path):
    """同一只指数每分钟重复登记不重建任务, 否则会丢掉顺延中的旧任务对象。"""
    svc = eastmoney.EastMoneyService(tmp_path)
    assert svc.set_index_timeshare("000001.SH") is True
    task = svc._tasks[-1]
    assert svc.set_index_timeshare("000001.SH") is True
    assert svc._tasks[-1] is task


def test_add_remove_task_replaces_by_id(tmp_path):
    svc = eastmoney.EastMoneyService(tmp_path)
    svc.add_task("custom", lambda: None, requests=2)
    svc.add_task("custom", lambda: None, requests=3)
    assert [t for t in svc.task_list() if t["id"] == "custom"] == [
        {"id": "custom", "requests": 3, "once": False},
    ]
    assert svc.remove_task("custom") is True
    assert svc.remove_task("custom") is False


def test_run_round_defers_over_budget_to_queue_head(monkeypatch, tmp_path):
    """超出单轮请求上限的任务整只顺延, 下轮插队头; 一次性任务执行后丢弃。"""
    monkeypatch.setattr(eastmoney, "_MAX_REQUESTS_PER_ROUND", 3)
    monkeypatch.setattr(eastmoney, "fetch_amount_curve", lambda: None)
    monkeypatch.setattr(eastmoney, "fetch_net_inflow_curve", lambda: None)
    monkeypatch.setattr(eastmoney, "fetch_prediction", lambda: None)
    svc = eastmoney.EastMoneyService(tmp_path)
    svc._tasks.clear()  # 只留本次测试的一次性任务
    calls: list[int] = []
    for i in range(3):
        svc.add_task(f"once{i}", lambda i=i: calls.append(i), requests=2, once=True)

    svc._run_round()
    assert calls == [0]
    assert [t["id"] for t in svc.task_list()] == ["once1", "once2"]
    svc._run_round()
    assert calls == [0, 1]
    assert [t["id"] for t in svc.task_list()] == ["once2"]
    svc._run_round()
    assert calls == [0, 1, 2]
    assert svc.task_list() == []


def test_run_round_task_failure_does_not_block_next_task(monkeypatch, tmp_path):
    """单个任务异常只记日志, 后面的任务照常执行且一次性任务仍被丢弃。"""
    monkeypatch.setattr(eastmoney, "fetch_amount_curve", lambda: None)
    monkeypatch.setattr(eastmoney, "fetch_net_inflow_curve", lambda: None)
    monkeypatch.setattr(eastmoney, "fetch_prediction", lambda: None)
    svc = eastmoney.EastMoneyService(tmp_path)
    svc._tasks.clear()
    calls: list[str] = []

    def boom():
        raise RuntimeError("em down")

    svc.add_task("bad", boom, once=True)
    svc.add_task("good", lambda: calls.append("ok"), once=True)
    svc._run_round()
    assert calls == ["ok"]
    assert svc.task_list() == []


 theirs
def test_should_run_round_skips_lunch_resumes_at_1300(monkeypatch):
    """午休 (11:30-13:00) 数据冻结, 整段跳过; 13:00 准点恢复。"""
    svc = eastmoney.EastMoneyService(object())
    for hh, mm, expected in (
        (11, 29, True),   # 午休前最后一轮
        (11, 30, False),  # 午休开始
        (12, 30, False),  # 午休中
        (12, 59, False),
        (13, 0, True),    # 开盘恢复
        (14, 0, True),
    ):
        _freeze_eastmoney_now(monkeypatch, hh, mm)
        assert svc._should_run_round() is expected, f"{hh}:{mm:02d}"


def test_should_run_round_stops_after_persist_and_outside_window(monkeypatch):
    svc = eastmoney.EastMoneyService(object())

    _freeze_eastmoney_now(monkeypatch, 15, 2)
    assert svc._should_run_round() is True

    # 收盘已落盘 → 当日后续轮次全停 (parquet 已是终值)
    svc._state.persisted_day = eastmoney.cn_today().isoformat()
    assert svc._should_run_round() is False

    # 窗口外 / 非交易日也不拉
    svc._state.persisted_day = None
    _freeze_eastmoney_now(monkeypatch, 16, 0)
    assert svc._should_run_round() is False
    _freeze_eastmoney_now(monkeypatch, 10, 0, trading=False)
    assert svc._should_run_round() is False


def test_start_restores_persisted_day_from_parquet(tmp_path, monkeypatch):
    """收盘后重启: 从 parquet 恢复快照时标记当日已落盘, 不再白跑一轮。"""
    day = eastmoney.cn_today().isoformat()
    monkeypatch.setattr(eastmoney, "get_snapshot", lambda: None)
    monkeypatch.setattr(eastmoney, "load_day", lambda *_a: {"date": day})
    seen: dict = {}
    monkeypatch.setattr(eastmoney, "set_snapshot", lambda snap: seen.update(snap=snap))

    svc = eastmoney.EastMoneyService(tmp_path)
    monkeypatch.setattr(svc, "_loop", lambda: None)  # 不真起轮询线程
    assert svc.start() is True
    assert svc._state.persisted_day == day
    assert seen["snap"]["date"] == day
