"""宽基动向扩展: 导入、份额/净值归属、B 层、快照与定时任务。"""

from __future__ import annotations

import json
import socket
from datetime import date, datetime, timedelta

import polars as pl
import pytest

from app.custom.wide_base_flow import schedule, service, sources
from app.custom.wide_base_flow.schedule import WideBaseScheduler
from app.custom.wide_base_flow.service import WideBaseService, _build_flow_series, _window_value
from app.custom.wide_base_flow.store import WideBaseStore
from app.custom.wide_base_flow.universe import ALL_CODES
from app.market_time import CN_TZ

DAY16 = date(2026, 11, 16)
DAY17 = date(2026, 11, 17)
DAY18 = date(2026, 11, 18)
NOW_CLOSE = datetime(2026, 11, 18, 15, 30, tzinfo=CN_TZ)


class FakeRepo:
    def __init__(self, bars=None, index_dates=None, codes=("510300", "159919")):
        self.bars = bars or {}
        self.index_dates = index_dates or []
        self.codes = list(codes)

    def get_etf_instruments(self):
        return pl.DataFrame(
            {
                "symbol": [
                    f"{code}.{'SH' if code.startswith(('5', '6')) else 'SZ'}" for code in self.codes
                ],
                "name": [f"ETF{code}" for code in self.codes],
                "code": self.codes,
                "asset_type": ["etf"] * len(self.codes),
            }
        )

    def get_etf_daily(self, symbol, start, end, columns=None):
        return self.bars.get(symbol, pl.DataFrame())

    def get_index_daily(self, symbol, start, end, columns=None):
        return pl.DataFrame({"date": self.index_dates})


def bars_for(symbol: str, closes: dict[date, float]) -> pl.DataFrame:
    rows = sorted(closes.items())
    return pl.DataFrame(
        {
            "symbol": [symbol] * len(rows),
            "date": [day for day, _ in rows],
            "open": [value for _, value in rows],
            "high": [value for _, value in rows],
            "low": [value for _, value in rows],
            "close": [value for _, value in rows],
            "volume": [1_000_000.0] * len(rows),
            "amount": [value * 1_000_000.0 for _, value in rows],
        }
    )


def make_service(tmp_path, repo=None) -> WideBaseService:
    svc = WideBaseService(tmp_path, repo or FakeRepo())
    svc.nav_interval = 0.0
    return svc


def seed_meta(svc: WideBaseService, **fields) -> None:
    base = {"bootstrapped_at": "2026-11-17T20:00:00+08:00"}
    base.update(fields)
    svc.store.update_meta(**base)


def write_upstream(tmp_path, payload: dict) -> None:
    upstream = tmp_path / "upstream"
    upstream.mkdir(parents=True)
    (upstream / sources.BOOTSTRAP_NAME).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def test_bootstrap_imports_once_and_never_reads_upstream_again(tmp_path, monkeypatch):
    write_upstream(
        tmp_path,
        {"shares": {"20261116": {"510300": 100.0}, "20261117": {"510300": 110.0}}},
    )
    monkeypatch.setenv("WIDE_BASE_UPSTREAM_DIR", str(tmp_path / "upstream"))
    svc = make_service(tmp_path)

    assert svc._ensure_bootstrap() == "ready"
    shares = svc.store.load_shares()
    assert shares.height == 2
    assert shares["source"].unique().to_list() == ["bootstrap"]
    assert svc.store.read_meta()["bootstrapped_at"]

    (tmp_path / "upstream" / sources.BOOTSTRAP_NAME).unlink()
    assert svc._ensure_bootstrap() == "ready"


def test_bootstrap_bad_json_keeps_existing_table(tmp_path, monkeypatch):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    (upstream / sources.BOOTSTRAP_NAME).write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("WIDE_BASE_UPSTREAM_DIR", str(upstream))
    svc = make_service(tmp_path)
    svc.store.save_shares(
        pl.DataFrame(
            {
                "code": ["510300"],
                "trade_date": [DAY17],
                "shares": [110.0],
                "source": ["sse"],
                "observed_at": ["x"],
                "gap": [False],
            }
        )
    )

    assert svc._ensure_bootstrap() == "uninitialized"
    assert svc.store.load_shares().height == 1


def test_official_shares_written_on_their_own_trade_date(tmp_path, monkeypatch):
    """官方份额按接口返回的交易日落库, 不再按抓取时刻猜日期。"""
    svc = make_service(tmp_path)
    seed_meta(svc)
    svc.store.save_shares(
        pl.DataFrame(
            {
                "code": ["510300"],
                "trade_date": [DAY17],
                "shares": [100.0],
                "source": ["bootstrap"],
                "observed_at": ["x"],
                "gap": [False],
            }
        )
    )
    monkeypatch.setattr(
        sources, "fetch_official_shares", lambda days, symbols: {DAY18: {"510300": 110.0}}
    )

    codes = [{"code": "510300", "symbol": "510300.SH"}]
    written = svc._update_shares(NOW_CLOSE, [DAY16, DAY17, DAY18], {DAY18}, codes, [])

    assert written == 1
    row = svc.store.load_shares().filter(pl.col("trade_date") == DAY18).to_dicts()[0]
    assert row["shares"] == 110.0
    assert row["source"] == "sse"
    assert row["gap"] is False  # 17 → 18 连续交易日


def test_official_shares_drops_stale_f84_rows(tmp_path, monkeypatch):
    """旧 f84 行日期是猜的, 换官方源时清掉重建。"""
    svc = make_service(tmp_path)
    seed_meta(svc)
    svc.store.save_shares(
        pl.DataFrame(
            {
                "code": ["510300", "510300"],
                "trade_date": [DAY17, DAY18],
                "shares": [100.0, 110.0],
                "source": ["bootstrap", "f84"],
                "observed_at": ["x", "x"],
                "gap": [False, False],
            }
        )
    )
    monkeypatch.setattr(
        sources, "fetch_official_shares", lambda days, symbols: {DAY18: {"510300": 115.0}}
    )

    written = svc._update_shares(
        NOW_CLOSE, [DAY16, DAY17, DAY18], {DAY18},
        [{"code": "510300", "symbol": "510300.SH"}], [],
    )

    assert written == 1
    rows = svc.store.load_shares().sort("trade_date")
    assert rows["source"].to_list() == ["bootstrap", "sse"]
    assert rows["shares"].to_list() == [100.0, 115.0]


def test_official_shares_missing_stays_pending_not_zero(tmp_path, monkeypatch):
    """官方还没披露 → 不写行, 留给 _recompute 标 pending。"""
    svc = make_service(tmp_path)
    seed_meta(svc)
    svc.store.save_shares(
        pl.DataFrame(
            {
                "code": ["510300"],
                "trade_date": [DAY17],
                "shares": [100.0],
                "source": ["bootstrap"],
                "observed_at": ["x"],
                "gap": [False],
            }
        )
    )
    monkeypatch.setattr(sources, "fetch_official_shares", lambda days, symbols: {DAY18: {}})

    written = svc._update_shares(
        NOW_CLOSE, [DAY16, DAY17, DAY18], {DAY18},
        [{"code": "510300", "symbol": "510300.SH"}], [],
    )

    assert written == 0
    assert svc.store.load_shares().height == 1


def test_fetch_official_shares_parses_sse_yi_wan_and_checks_date(monkeypatch):
    """SSE: TOT_VOL 万份→份; 行内日期不符请求日的值跳过 (接口兜底风险)。"""
    class Resp:
        def __init__(self, payload):
            self._payload = payload
            self.content = b""

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    def fake_get(url, *, params, headers, timeout):
        assert url == sources._SSE_QUERY
        assert params["STAT_DATE"] == "2026-11-19"
        return Resp(
            {
                "result": [
                    {"SEC_CODE": "510300", "TOT_VOL": "5154078.77", "STAT_DATE": "2026-11-19"},
                    {"SEC_CODE": "510310", "TOT_VOL": "999", "STAT_DATE": "2026-11-18"},
                ]
            }
        )

    monkeypatch.setattr(sources.httpx, "get", fake_get)
    out = sources.fetch_official_shares(
        [date(2026, 11, 19)], {"510300": "510300.SH", "510310": "510310.SH"}
    )
    assert list(out[date(2026, 11, 19)]) == ["510300"]
    assert out[date(2026, 11, 19)]["510300"] == pytest.approx(51_540_787_700.0)


def test_fetch_official_shares_szse_strips_padded_code(monkeypatch):
    """SZSE xlsx 的基金代码可能带尾部空格 — 不 strip 会让整个市场当天份额缺失。"""
    class Resp:
        content = b"x"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(sources.httpx, "get", lambda *a, **k: Resp())
    fake = pl.DataFrame(
        {
            "日期": ["2026-11-20", "2026-11-20"],
            "基金代码": ["159338  ", "159351  "],
            "基金规模(份)": ["27,878,086,664.00", "8,880,000,000.00"],
        }
    )
    monkeypatch.setattr(sources.pl, "read_excel", lambda *a, **k: fake)
    out = sources.fetch_official_shares(
        [date(2026, 11, 20)], {"159338": "159338.SZ", "159351": "159351.SZ"}
    )
    assert out[date(2026, 11, 20)] == {
        "159338": pytest.approx(27_878_086_664.0),
        "159351": pytest.approx(8_880_000_000.0),
    }


def test_nav_depth_is_shallow_once_history_exists(tmp_path, monkeypatch):
    """历史足够时只拉 20 条, 34 只 × 4 页的日更请求量会被东财限流。"""
    svc = make_service(tmp_path)
    days = [DAY16 - timedelta(days=i) for i in range(50)]
    svc.store.save_nav(
        pl.DataFrame(
            {
                "code": ["510300"] * 50,
                "trade_date": days,
                "nav_unit": [1.0] * 50,
                "source": ["eastmoney"] * 50,
                "fetched_at": ["x"] * 50,
            }
        )
    )
    depths: list[int] = []
    monkeypatch.setattr(
        sources,
        "fetch_nav",
        lambda code, **kwargs: (depths.append(kwargs["max_rows"]) or [(DAY18, 1.1)]),
    )
    svc._update_nav(NOW_CLOSE, [{"code": "510300"}], [])

    assert depths == [20]


def test_nav_payload_parses_and_sorts():
    rows = sources.parse_nav_payload(
        {
            "Data": {
                "LSJZList": [
                    {"FSRQ": "2026-11-17", "DWJZ": "4.0513"},
                    {"FSRQ": "2026-11-18", "DWJZ": "4.0585"},
                    {"FSRQ": "bad", "DWJZ": "x"},
                ]
            }
        }
    )
    assert rows == [(DAY17, 4.0513), (DAY18, 4.0585)]


def _seed_shares_nav(svc: WideBaseService, shares: dict[date, float], nav: dict[date, float]):
    svc.store.save_shares(
        pl.DataFrame(
            {
                "code": ["510300"] * len(shares),
                "trade_date": list(shares),
                "shares": list(shares.values()),
                "source": ["bootstrap"] * len(shares),
                "observed_at": ["x"] * len(shares),
                "gap": [False] * len(shares),
            }
        )
    )
    svc.store.save_nav(
        pl.DataFrame(
            {
                "code": ["510300"] * len(nav),
                "trade_date": list(nav),
                "nav_unit": list(nav.values()),
                "source": ["eastmoney"] * len(nav),
                "fetched_at": ["x"] * len(nav),
            }
        )
    )


def test_recompute_b_layer_exact_value(tmp_path):
    svc = make_service(tmp_path)
    _seed_shares_nav(svc, {DAY16: 100.0, DAY17: 110.0}, {DAY16: 1.0, DAY17: 2.0})
    bars = {"510300": bars_for("510300.SH", {DAY16: 2.0, DAY17: 2.2})}
    codes = [{"code": "510300", "symbol": "510300.SH", "name": "ETF", "category": "沪深300"}]

    svc._recompute([DAY16, DAY17], bars, codes, NOW_CLOSE, include_today=False)
    row = svc.store.load_daily().filter(pl.col("trade_date") == DAY17).to_dicts()[0]

    assert row["share_change"] == pytest.approx(10.0)
    assert row["primary_flow"] == pytest.approx(20.0)
    assert row["quality"] == "ok"


def test_recompute_pending_and_split_guard(tmp_path):
    svc = make_service(tmp_path)
    bars = {"510300": bars_for("510300.SH", {DAY16: 2.0, DAY17: 2.2})}
    codes = [{"code": "510300", "symbol": "510300.SH", "name": "ETF", "category": "沪深300"}]

    # 净值缺当日 → nav_pending, 金额 null
    _seed_shares_nav(svc, {DAY16: 100.0, DAY17: 110.0}, {DAY16: 1.0})
    svc._recompute([DAY16, DAY17], bars, codes, NOW_CLOSE, include_today=False)
    row = svc.store.load_daily().filter(pl.col("trade_date") == DAY17).to_dicts()[0]
    assert row["quality"] == "nav_pending"
    assert row["primary_flow"] is None

    # 份额缺最新日 → share_pending, 不是 0
    _seed_shares_nav(svc, {DAY16: 100.0}, {DAY16: 1.0, DAY17: 2.0})
    svc._recompute([DAY16, DAY17], bars, codes, NOW_CLOSE, include_today=False)
    row = svc.store.load_daily().filter(pl.col("trade_date") == DAY17).to_dicts()[0]
    assert row["quality"] == "share_pending"
    assert row["primary_flow"] is None

    # 折算守卫: 份额 100→40, 净值 2→3 → 0 + split_merge
    _seed_shares_nav(svc, {DAY16: 100.0, DAY17: 40.0}, {DAY16: 2.0, DAY17: 3.0})
    svc._recompute([DAY16, DAY17], bars, codes, NOW_CLOSE, include_today=False)
    row = svc.store.load_daily().filter(pl.col("trade_date") == DAY17).to_dicts()[0]
    assert row["quality"] == "split_merge"
    assert row["primary_flow"] == 0.0


def test_window_ignores_null_and_reports_coverage():
    rows = {
        DAY16: {"primary_flow": None},
        DAY17: {"primary_flow": 10.0},
        DAY18: {"primary_flow": None},
    }
    assert _window_value(rows, [DAY16, DAY17, DAY18]) == {
        "value": 10.0,
        "covered": 1,
        "total": 3,
    }
    assert _window_value({}, [DAY16]) == {"value": None, "covered": 0, "total": 1}


def test_refresh_then_snapshot_is_read_only(tmp_path, monkeypatch):
    write_upstream(
        tmp_path,
        {
            "shares": {
                "20261116": {"510300": 100.0, "159919": 200.0},
                "20261117": {"510300": 110.0, "159919": 210.0},
            }
        },
    )
    monkeypatch.setenv("WIDE_BASE_UPSTREAM_DIR", str(tmp_path / "upstream"))
    repo = FakeRepo(
        bars={
            "510300.SH": bars_for("510300.SH", {DAY16: 2.0, DAY17: 2.2, DAY18: 2.3}),
            "159919.SZ": bars_for("159919.SZ", {DAY16: 3.0, DAY17: 3.3, DAY18: 3.4}),
        },
        index_dates=[DAY16, DAY17, DAY18],
    )
    svc = make_service(tmp_path, repo)
    monkeypatch.setattr(service, "cn_now", lambda: NOW_CLOSE)
    # 官方还没披露当日份额 → 当日 share_pending
    monkeypatch.setattr(sources, "fetch_official_shares", lambda days, symbols: {})
    monkeypatch.setattr(
        sources,
        "fetch_nav",
        lambda code, **kwargs: [
            (DAY16, 1.0 if code == "510300" else 2.0),
            (DAY17, 2.0 if code == "510300" else 2.1),
            (DAY18, 2.5 if code == "510300" else 2.2),
        ],
    )

    result = svc.refresh("manual")
    assert result["status"] == "ready", result
    daily = svc.store.load_daily()
    latest = daily.filter(pl.col("trade_date") == DAY18)
    assert set(latest["quality"].unique().to_list()) == {"share_pending"}
    assert latest["primary_flow"].to_list() == [None, None]

    # GET 纯读: 任何外采都视为失败
    monkeypatch.setattr(
        sources, "fetch_official_shares", lambda days, symbols: pytest.fail("GET 不应请求官方份额")
    )
    monkeypatch.setattr(sources, "fetch_nav", lambda code, **kwargs: pytest.fail("GET 不应请求净值"))
    snapshot = svc.snapshot()

    assert snapshot["upstream"]["state"] == "ready"
    # 当日估算在 refresh 里算过一次; 无历史序列 → no_baseline, 不填假数
    assert snapshot["estimate"]["status"] == "no_baseline"
    assert snapshot["estimate"]["value"] is None
    # 分类独立估算随快照一并返回; 无历史 → 各分类同样不给金额
    cats = snapshot["estimate"]["categories"]
    assert isinstance(cats, dict) and cats
    assert all(c["value"] is None for c in cats.values())
    assert snapshot["estimate"]["as_of"] == NOW_CLOSE.isoformat()
    assert snapshot["latest_date"] == DAY18.isoformat()
    assert snapshot["quality"]["pending"] == 2
    by_code = {etf["code"]: etf for etf in snapshot["etfs"]}
    assert by_code["510300"]["windows"]["5"] == {
        "value": 20.0,
        "covered": 1,
        "total": 3,
    }
    assert by_code["159919"]["windows"]["5"]["value"] == pytest.approx(21.0)
    assert snapshot["refresh_state"]["running"] is False


def test_refresh_lock_returns_busy(tmp_path):
    svc = make_service(tmp_path)
    svc._refresh_lock.acquire()
    try:
        assert svc.refresh("manual")["status"] == "busy"
    finally:
        svc._refresh_lock.release()


def test_snapshot_exposes_kpi_and_full_history_series(tmp_path):
    repo = FakeRepo()
    svc = make_service(tmp_path, repo)
    svc.store.save_shares(
        pl.DataFrame(
            {
                "code": ["510300"] * 3 + ["159919"] * 3,
                "trade_date": [DAY16, DAY17, DAY18] * 2,
                "shares": [100.0, 110.0, 110.0, 200.0, 210.0, 210.0],
                "source": ["test"] * 6,
                "observed_at": ["2026-11-18T15:10:00+08:00"] * 6,
                "gap": [False] * 6,
            }
        )
    )
    # 净值只到 DAY17: DAY18 无买卖额 (None), 但持仓市值沿用最近净值前推
    svc.store.save_nav(
        pl.DataFrame(
            {
                "code": ["510300", "159919", "510300", "159919"],
                "trade_date": [DAY16, DAY16, DAY17, DAY17],
                "nav_unit": [1.0, 2.0, 2.0, 2.1],
                "source": ["test"] * 4,
                "fetched_at": ["2026-11-18T15:10:00+08:00"] * 4,
            }
        )
    )
    seed_meta(svc, trading_days=[d.isoformat() for d in (DAY16, DAY17, DAY18)])

    snap = svc.snapshot()
    ser = snap["series"]
    assert ser["dates"] == [d.isoformat() for d in (DAY16, DAY17, DAY18)]
    assert ser["total"] == [None, pytest.approx(41.0), None]
    assert ser["holdings"] == [pytest.approx(500.0), pytest.approx(661.0), pytest.approx(661.0)]
    assert ser["categories"]["沪深300"] == [None, pytest.approx(41.0), None]
    assert snap["kpi"]["current"] == {"date": DAY18.isoformat(), "value": None, "covered": 0, "total": 1}
    assert snap["kpi"]["previous"] == {"date": DAY17.isoformat(), "value": pytest.approx(41.0), "covered": 1, "total": 1}
    assert snap["kpi"]["windows"]["5"] == {"value": pytest.approx(41.0), "covered": 1, "total": 5}


def test_upstream_history_is_parsed_and_backfilled(tmp_path):
    upstream_index = tmp_path / "index.html"
    upstream_index.write_text(
        'const YPT=[{"d": "2026-11-16", "v": 100.0}, {"d": "2026-11-17", "v": 110.0}];\n'
        'var IDX_NAMES=["中证全指","沪深300"];\n'
        'var IDX_Q=[[1.0, 2.0],[0.4, 0.6]];\n'
        'var DATA_D=["2026-11-16","2026-11-17"];\n',
        encoding="utf-8",
    )
    hist = sources.load_upstream_history(upstream_index)
    assert hist["dates"] == ["2026-11-16", "2026-11-17"]
    assert hist["total"] == [1e8, 2e8]
    assert hist["holdings"] == [100e8, 110e8]
    assert hist["categories"] == {"沪深300": [0.4e8, 0.6e8]}

    shares = pl.DataFrame(
        {"code": ["510300", "510300"], "trade_date": [DAY17, DAY18], "shares": [100.0, 110.0]}
    )
    nav = pl.DataFrame(schema={"code": pl.Utf8, "trade_date": pl.Date, "nav_unit": pl.Float64})
    ser = _build_flow_series([DAY16, DAY17, DAY18], shares, nav, [], hist)
    # 上游历史覆盖早期两天; 自算缺失的 DAY18 保持 None, 不填 0
    assert ser["dates"] == ["2026-11-16", "2026-11-17", "2026-11-18"]
    assert ser["total"] == [1e8, 2e8, None]
    assert ser["holdings"] == [100e8, 110e8, None]
    assert ser["categories"]["沪深300"] == [0.4e8, 0.6e8, None]


def test_refresh_debounced_within_60s(tmp_path, monkeypatch):
    svc = make_service(tmp_path)
    monkeypatch.setattr(service, "cn_now", lambda: NOW_CLOSE)
    svc.store.update_meta(
        last_refresh_at=NOW_CLOSE.isoformat(),
        last_refresh_result={"ok": True, "status": "ready"},
    )
    result = svc.refresh("manual")
    assert result["status"] == "debounced"
    assert result["ok"] is True


def test_needs_pre_open_refresh_checks_previous_day(tmp_path):
    svc = make_service(tmp_path)
    svc.store.update_meta(
        trading_days=[DAY16.isoformat(), DAY17.isoformat()],
        codes=[{"code": "510300", "symbol": "510300.SH", "name": "ETF", "category": "沪深300"}],
    )
    _seed_shares_nav(svc, {DAY16: 100.0}, {DAY16: 1.0})
    now = datetime(2026, 11, 18, 8, 40, tzinfo=CN_TZ)
    assert svc.needs_pre_open_refresh(now) is True

    _seed_shares_nav(svc, {DAY16: 100.0, DAY17: 110.0}, {DAY16: 1.0, DAY17: 2.0})
    assert svc.needs_pre_open_refresh(now) is False


class StubService:
    def __init__(self, store: WideBaseStore, needs: bool):
        self.store = store
        self.needs = needs
        self.calls: list[str] = []

    def needs_pre_open_refresh(self, now=None):
        return self.needs

    def refresh(self, trigger="manual"):
        self.calls.append(trigger)
        return {"ok": True, "status": "ready", "trigger": trigger}


def test_scheduler_post_close_once_and_pre_open_gap(tmp_path, monkeypatch):
    svc = StubService(WideBaseStore(tmp_path), needs=False)
    sched = WideBaseScheduler(svc)
    monkeypatch.setattr(schedule, "is_trading_day", lambda now: True)

    assert sched.tick(datetime(2026, 11, 18, 15, 30, tzinfo=CN_TZ)) == "post_close"
    assert sched.tick(datetime(2026, 11, 18, 16, 30, tzinfo=CN_TZ)) is None
    assert svc.calls == ["post_close"]

    # 次日盘前: 数据齐了 → 只记状态, 不再取数
    assert sched.tick(datetime(2026, 11, 19, 8, 40, tzinfo=CN_TZ)) == "pre_open_complete"
    assert svc.calls == ["post_close"]

    # 再下一日: 有缺口 → 补一次
    svc.needs = True
    assert sched.tick(datetime(2026, 11, 20, 8, 40, tzinfo=CN_TZ)) == "pre_open"
    assert svc.calls == ["post_close", "pre_open"]


def test_universe_codes_match_bootstrap_shape():
    assert len(ALL_CODES) == 34
    assert len(set(ALL_CODES)) == 34


def test_fetch_nav_paginates_past_20_rows(monkeypatch):
    """lsjz 单页硬上限 20 条 (pageSize 不生效), 60 日窗口必须翻页。"""
    from datetime import timedelta

    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(90)]
    newest_first = sorted(days, reverse=True)
    pages = {}
    for i in range(0, len(newest_first), 20):
        chunk = newest_first[i:i + 20]
        pages[i // 20 + 1] = {
            "Data": {"LSJZList": [{"FSRQ": d.isoformat(), "DWJZ": "1.0"} for d in chunk]}
        }

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    pages_requested: list[int] = []

    def fake_get_json(url, *, params, headers, **kwargs):
        pages_requested.append(params["pageIndex"])
        return pages.get(params["pageIndex"], {"Data": {"LSJZList": []}})

    monkeypatch.setattr(sources, "_get_json", fake_get_json)
    rows = sources.fetch_nav("510300")

    assert len(rows) == 80
    assert rows == sorted(rows)
    assert pages_requested == [1, 2, 3, 4]


def test_update_nav_backfills_history_before_latest(tmp_path, monkeypatch):
    svc = make_service(tmp_path)
    svc.store.save_nav(
        pl.DataFrame(
            {
                "code": ["510300"],
                "trade_date": [DAY17],
                "nav_unit": [1.0],
                "source": ["eastmoney"],
                "fetched_at": ["x"],
            }
        )
    )
    monkeypatch.setattr(
        sources, "fetch_nav", lambda code, **kwargs: [(DAY16, 0.9), (DAY17, 1.0), (DAY18, 1.1)]
    )
    now = datetime(2026, 11, 18, 21, 0, tzinfo=CN_TZ)
    added = svc._update_nav(now, [{"code": "510300"}], [])

    assert added == 2
    dates = set(svc.store.load_nav()["trade_date"].to_list())
    assert dates == {DAY16, DAY17, DAY18}


def test_get_json_falls_back_to_next_address_then_retries(monkeypatch):
    """死节点排在第一位时换下一个地址; 全地址都失败才睡一段时间重试。"""
    dead = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))
    alive = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 443))
    monkeypatch.setattr(sources.socket, "getaddrinfo", lambda *a, **k: [dead, alive])

    seen: list[str] = []
    sleeps: list[float] = []

    def fake_request(host, target, headers, addrinfo, *, timeout):
        seen.append(addrinfo[4][0])
        if addrinfo[4][0] == "1.1.1.1":
            raise ConnectionResetError("dead vip")
        if len(seen) < 3:
            raise ConnectionResetError("transient")
        return {"ok": True}

    monkeypatch.setattr(sources, "_request_json", fake_request)
    monkeypatch.setattr(sources.time, "sleep", lambda seconds: sleeps.append(seconds))

    payload = sources._get_json("https://push2.eastmoney.com/x", params={}, headers={})

    assert payload == {"ok": True}
    assert seen == ["1.1.1.1", "::1", "1.1.1.1", "::1"]
    assert sleeps == [1.5]


def test_each_connection_gets_a_fresh_ssl_context(monkeypatch):
    """进程级 SSLContext 会复用 TLS 会话, 而它的 ticket 对端不认 (实测 1/4 成功)。"""
    contexts: list[object] = []

    class Ctx:
        def wrap_socket(self, sock, server_hostname=None):
            return sock

    class Sock:
        def __init__(self, *args):
            pass

        def settimeout(self, value):
            pass

        def connect(self, addr):
            pass

        def close(self):
            pass

    monkeypatch.setattr(sources.ssl, "create_default_context", lambda: contexts.append(1) or Ctx())
    monkeypatch.setattr(sources.socket, "socket", Sock)

    conn = sources._PinnedHTTPSConnection(
        "push2.eastmoney.com",
        ("1.1.1.1", 443),
        socket.AF_INET,
        socket.SOCK_STREAM,
        6,
        timeout=1.0,
    )
    conn.connect()
    conn.connect()

    assert len(contexts) == 2


