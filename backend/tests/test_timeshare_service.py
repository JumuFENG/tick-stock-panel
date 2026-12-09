"""分时服务 (services/timeshare) 契约测试。

分时的三条硬约束: 只拉最近交易日 (历史日期不打上游)、按 (symbol, datetime)
幂等合并、上游失败降级为「已有本地数据/空」而不是抛错。
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import polars as pl
import pytest

from app.data_providers import custom as custom_sources
from app.services import preferences, timeshare
from app.tickflow.repository import DataStore, KlineRepository


class _FakeRepo:
    """只实现分时需要的两个入口 (store.data_dir + get_timeshare_batch)。"""

    def __init__(self, data_dir: Path):
        self.store = type("_Store", (), {"data_dir": data_dir})()

    def get_timeshare_batch(self, day: date, symbols: list[str]) -> pl.DataFrame:
        part = self.store.data_dir / timeshare.TIMESHARE_DIR / f"date={day.isoformat()}" / "part.parquet"
        if not part.exists():
            return pl.DataFrame()
        lf = pl.scan_parquet(str(part))
        if symbols:
            lf = lf.filter(pl.col("symbol").is_in(symbols))
        return lf.collect().sort(["symbol", "datetime"])


def test_fetch_skips_upstream_on_non_trading_day():
    """休市日上游只回已定版的最近交易日, 不打 pylone tlines。"""
    with patch.object(timeshare, "resolve_provider") as resolve, \
            patch("app.services.trading_day.is_trading_day", return_value=False):
        assert timeshare._fetch(["600519.SH"], "stock").is_empty()
    resolve.assert_not_called()


@pytest.fixture
def repo(tmp_path):
    return _FakeRepo(tmp_path)


def _df(symbol: str, closes: list[tuple[str, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": [symbol] * len(closes),
            "datetime": [datetime.fromisoformat(t) for t, _ in closes],
            "close": [c for _, c in closes],
            "volume": [100.0] * len(closes),
            "amount": [1.0e5] * len(closes),
            "avg_price": [c for _, c in closes],
        },
    )


def test_eastmoney_rows_builds_timeshare_rows_and_skips_missing_volume_amount():
    """东财点位/均价/量/额直接构成分时行; 量额缺失的分钟整根跳过。"""
    day = date(2026, 11, 13)
    points = {
        "09:31": (30.0, 29.0, 700.0, 8.0e6),
        "09:32": (31.0, 30.0, None, None),
    }
    out = timeshare.eastmoney_rows("000001.SH", day, points)
    assert out.height == 1
    assert out.to_dicts()[0] == {
        "symbol": "000001.SH", "datetime": datetime(2026, 11, 13, 9, 31),
        "close": 30.0, "volume": 700.0, "amount": 8.0e6, "avg_price": 29.0,
    }
    assert timeshare.eastmoney_rows("000001.SH", day, {}).is_empty()


def test_ensure_day_core_index_uses_only_pylone_last_minute(repo):
    """盘中核心指数: 分时源只更新最后一根, 历史分钟不回写, 不打东财。"""
    today = date(2026, 11, 13)
    timeshare.persist(repo, _df("000001.SH", [("2026-11-13 09:31", 10.0)]))
    fetched = _df("000001.SH", [
        ("2026-11-13 09:30", 9.0), ("2026-11-13 09:31", 99.0),
    ])
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "cn_now", return_value=datetime(2026, 11, 13, 10, 0)), \
         patch.object(timeshare, "_fetch", return_value=fetched) as fetch, \
         patch.object(timeshare, "refresh_core_indices") as refresh, \
         patch("app.services.eastmoney.fetch_index_trends") as em:
        out = timeshare.ensure_day(repo, today, ["000001.SH"], asset_type="index")
    fetch.assert_called_once_with(["000001.SH"], "index")
    refresh.assert_not_called()
    em.assert_not_called()
    assert out["datetime"].to_list() == [datetime(2026, 11, 13, 9, 31)]
    assert out["close"].to_list() == [99.0]


def test_ensure_day_core_index_after_close_only_appends(repo):
    """盘后: 分时源不能覆盖已落的分钟, 缺失键才追加。"""
    today = date(2026, 11, 13)
    timeshare.persist(repo, _df("000001.SH", [("2026-11-13 09:31", 10.0)]))
    fetched = _df("000001.SH", [
        ("2026-11-13 09:30", 9.0), ("2026-11-13 09:31", 99.0),
    ])
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "cn_today", return_value=today), \
         patch.object(timeshare, "cn_now", return_value=datetime(2026, 11, 13, 15, 10)), \
         patch.object(timeshare, "_fetch", return_value=fetched):
        out = timeshare.ensure_day(repo, today, ["000001.SH"], asset_type="index")
    assert out["datetime"].to_list() == [datetime(2026, 11, 13, 9, 31)]
    assert out["close"].to_list() == [10.0]


def test_ensure_day_non_core_does_not_hit_eastmoney(repo):
    today = date(2026, 11, 13)
    fetched = _df("600519.SH", [("2026-11-13 09:31", 10.0)])
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "_fetch", return_value=fetched), \
         patch.object(timeshare, "refresh_core_indices") as refresh, \
         patch("app.services.eastmoney.fetch_index_trends") as em:
        timeshare.ensure_day(repo, today, ["600519.SH"])
    refresh.assert_not_called()
    em.assert_not_called()


def test_ensure_day_core_index_ignores_stale_day_rows(repo):
    """分时源回上一交易日时, 不能覆盖昨日东财已定版的行。"""
    today, prev = date(2026, 11, 13), date(2026, 11, 12)
    timeshare.persist(repo, _df("000001.SH", [("2026-11-12 15:00", 10.0)]))
    fetched = _df("000001.SH", [("2026-11-12 15:00", 99.0)])
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "cn_now", return_value=datetime(2026, 11, 13, 10, 0)), \
         patch.object(timeshare, "_fetch", return_value=fetched):
        out = timeshare.ensure_day(repo, today, ["000001.SH"], asset_type="index")
    assert out.is_empty()
    assert timeshare.read_day(repo, prev, ["000001.SH"])["close"].to_list() == [10.0]


def test_complete_day_core_index_uses_eastmoney_once(repo):
    """盘后单次任务: 核心指数只走东财, 不再拉 pylone 原始值。"""
    today = date(2026, 11, 13)
    with patch.object(timeshare, "refresh_core_indices", return_value=1) as refresh, \
         patch.object(timeshare, "_fetch") as fetch:
        assert timeshare.complete_day(repo, today, ["000001.SH"]) == 1
    refresh.assert_called_once_with(repo.store.data_dir, today, ["000001.SH"])
    fetch.assert_not_called()


def test_complete_day_eastmoney_failure_writes_no_raw_core_rows(repo):
    today = date(2026, 11, 13)
    with patch("app.services.eastmoney.fetch_index_trends", return_value=None), \
         patch.object(timeshare, "_fetch") as fetch:
        assert timeshare.complete_day(repo, today, ["000001.SH"]) == 0
    assert timeshare.read_day(repo, today, ["000001.SH"]).is_empty()
    fetch.assert_not_called()


def test_complete_day_non_core_still_uses_pylone(repo):
    today = date(2026, 11, 13)
    fetched = _df("600519.SH", [("2026-11-13 09:31", 10.0)])
    with patch.object(timeshare, "_fetch", return_value=fetched), \
         patch.object(timeshare, "refresh_core_indices") as refresh:
        assert timeshare.complete_day(repo, today, ["600519.SH"]) == 1
    refresh.assert_not_called()
    assert timeshare.read_day(repo, today, ["600519.SH"])["close"].to_list() == [10.0]


def test_persist_and_read_roundtrip(repo):
    day = date(2026, 11, 13)
    df = _df("600519.SH", [("2026-11-13 09:31", 10.0), ("2026-11-13 09:32", 10.5)])
    assert timeshare.persist(repo, df) == 2
    out = timeshare.read_day(repo, day, ["600519.SH"])
    assert out.height == 2
    assert out["close"].to_list() == [10.0, 10.5]
    # 有 OHLC 兼容补列, 但存储不落 OHLC
    assert "open" not in out.columns
    assert timeshare.add_ohlc_from_close(out).row(0, named=True)["high"] == 10.0


def test_persist_is_idempotent_and_upserts(repo):
    day = date(2026, 11, 13)
    timeshare.persist(repo, _df("600519.SH", [("2026-11-13 09:31", 10.0)]))
    timeshare.persist(repo, _df("600519.SH", [("2026-11-13 09:31", 11.0), ("2026-11-13 09:32", 12.0)]))
    out = timeshare.read_day(repo, day, ["600519.SH"])
    assert out.height == 2  # 同键覆盖, 不重复追加
    assert out["close"].to_list() == [11.0, 12.0]


def test_history_day_never_hits_provider(repo):
    """上游没有历史分时接口: 历史日期只读本地。"""
    day = date(2026, 9, 1)
    with patch.object(timeshare, "_fetch") as fetch, \
         patch.object(timeshare, "latest_day", return_value=date(2026, 11, 13)):
        out = timeshare.ensure_day(repo, day, ["600519.SH"])
    fetch.assert_not_called()
    assert out.is_empty()


def test_today_fetches_persists_and_refetches_until_close(repo):
    """当日未收盘: 每轮重拉全量并原子合并 (分时是累计序列)。"""
    today = date(2026, 11, 13)
    partial = _df("600519.SH", [("2026-11-13 09:31", 10.0)])
    full = _df("600519.SH", [("2026-11-13 09:31", 10.0), ("2026-11-13 09:32", 10.5)])
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "_fetch", side_effect=[partial, full]) as fetch:
        first = timeshare.ensure_day(repo, today, ["600519.SH"])
        second = timeshare.ensure_day(repo, today, ["600519.SH"])
    assert fetch.call_count == 2
    assert first.height == 1
    assert second.height == 2
    assert timeshare.read_day(repo, today, ["600519.SH"]).height == 2


def test_complete_local_day_does_not_refetch(repo):
    """定版后本地已走到 15:00 的标的: 不再打上游、不再重写分区 (分时图盘后仍会轮询)。"""
    today = date(2026, 11, 13)
    timeshare.persist(repo, _df("600519.SH", [("2026-11-13 09:31", 10.0), ("2026-11-13 15:00", 11.0)]))
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "cn_today", return_value=today), \
         patch.object(timeshare, "cn_now", return_value=datetime(2026, 11, 13, 15, 30)), \
         patch.object(timeshare, "_fetch") as fetch:
        out = timeshare.ensure_day(repo, today, ["600519.SH"])
    fetch.assert_not_called()
    assert out.height == 2


def test_close_bar_before_1530_still_refetches(repo):
    """15:00 根 ≠ 定版: 盘后固定价交易到 15:30, 其间量/额还会变, 不能停拉。"""
    today = date(2026, 11, 13)
    timeshare.persist(repo, _df("600519.SH", [("2026-11-13 09:31", 10.0), ("2026-11-13 15:00", 11.0)]))
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "cn_today", return_value=today), \
         patch.object(timeshare, "cn_now", return_value=datetime(2026, 11, 13, 15, 10)), \
         patch.object(timeshare, "_fetch", return_value=pl.DataFrame()) as fetch:
        out = timeshare.ensure_day(repo, today, ["600519.SH"])
    fetch.assert_called_once_with(["600519.SH"], "stock")
    assert out.height == 2


def test_partial_symbol_still_fetched_next_to_complete_one(repo):
    """同一次请求里已走完的标的不能挡住缺尾标的的补拉 (按标的判定, 不按整块)。"""
    today = date(2026, 11, 13)
    timeshare.persist(repo, _df("600519.SH", [("2026-11-13 09:31", 10.0), ("2026-11-13 15:00", 11.0)]))
    timeshare.persist(repo, _df("000001.SZ", [("2026-11-13 09:31", 20.0)]))
    full = _df("000001.SZ", [("2026-11-13 09:31", 20.0), ("2026-11-13 15:00", 21.0)])
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "_fetch", return_value=full) as fetch:
        out = timeshare.ensure_day(repo, today, ["600519.SH", "000001.SZ"])
    fetch.assert_called_once_with(["000001.SZ"], "stock")
    assert out.height == 4


def test_fetch_failure_falls_back_to_local(repo):
    today = date(2026, 11, 13)
    timeshare.persist(repo, _df("600519.SH", [("2026-11-13 09:31", 10.0)]))
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "_fetch", return_value=pl.DataFrame()):
        out = timeshare.ensure_day(repo, today, ["600519.SH"])
    assert out.height == 1  # 拉到空不报错, 回落到已有本地数据


def test_empty_result_negative_cached_within_ttl(repo):
    """上游明确返回空时短时负缓存, 避免分时图轮询把上游打穿。"""
    today = date(2026, 11, 13)
    timeshare._EMPTY_SEEN.clear()
    with patch.object(timeshare, "latest_day", return_value=today), \
         patch.object(timeshare, "_fetch", return_value=pl.DataFrame()) as fetch, \
         patch.object(timeshare, "in_continuous_session", return_value=True):
        timeshare.ensure_day(repo, today, ["600519.SH"])
        timeshare.ensure_day(repo, today, ["600519.SH"])
    assert fetch.call_count == 1
    timeshare._EMPTY_SEEN.clear()


def test_complete_day_unconditional_and_counts_rows(repo):
    """收盘后补完: 不看空缓存、不读本地, 无条件拉一次。"""
    today = date(2026, 11, 13)
    full = _df("600519.SH", [("2026-11-13 09:31", 10.0), ("2026-11-13 15:00", 11.0)])
    with patch.object(timeshare, "_fetch", return_value=full) as fetch:
        assert timeshare.complete_day(repo, today, ["600519.SH"]) == 2
        assert timeshare.complete_day(repo, today, ["600519.SH"]) == 2
    assert fetch.call_count == 2
    assert timeshare.read_day(repo, today, ["600519.SH"]).height == 2


def test_complete_day_clears_negative_cache_by_data_date(repo):
    """盘后管道可能按周末日期调用: 负缓存按数据实际日期清, 才清得掉盘中标记。"""
    full = _df("600519.SH", [("2026-11-13 14:59", 10.0)])
    timeshare._EMPTY_SEEN.clear()
    timeshare._EMPTY_SEEN[("600519.SH", "2026-11-13", "")] = 0.0
    with patch.object(timeshare, "_fetch", return_value=full):
        timeshare.complete_day(repo, date(2026, 11, 15), ["600519.SH"])
    assert ("600519.SH", "2026-11-13", "") not in timeshare._EMPTY_SEEN


def test_pending_symbols_lists_unfinished_only(repo):
    day = date(2026, 11, 13)
    timeshare.persist(repo, _df("600519.SH", [("2026-11-13 09:31", 10.0)]))
    timeshare.persist(repo, _df("000001.SH", [("2026-11-13 15:00", 3000.0)]))
    assert timeshare.pending_symbols(repo, day) == ["600519.SH"]


def test_resolve_provider_requires_timeshare_dataset(monkeypatch):
    monkeypatch.setattr(preferences, "get_timeshare_data_provider", lambda: "tickflow")
    assert timeshare.resolve_provider() == (None, None)

    class _Provider:
        config = type("_C", (), {"datasets": {"daily"}})()

    monkeypatch.setattr(preferences, "get_timeshare_data_provider", lambda: "demo")
    monkeypatch.setattr(custom_sources, "get_provider", lambda name: _Provider())
    provider, reason = timeshare.resolve_provider()
    assert provider is None
    assert "timeshare" in reason


def test_latest_day_falls_back_to_local_index_daily(monkeypatch):
    today = date(2026, 11, 15)

    class _Repo:
        def get_index_daily(self, symbol, start, end, columns=None):
            return pl.DataFrame({"date": [date(2026, 11, 13)]})

    monkeypatch.setattr(timeshare, "cn_today", lambda: today)
    monkeypatch.setattr(timeshare.trading_day, "is_trading_day", lambda now=None: False)
    assert timeshare.latest_day(_Repo()) == date(2026, 11, 13)


def test_latest_day_preopen_uses_previous_trading_day(monkeypatch):
    """盘前 pylone 仍返回上一交易日分时, 必须回退到上一交易日避免串日覆盖。"""
    class _Repo:
        def get_index_daily(self, symbol, start, end, columns=None):
            return pl.DataFrame({"date": [date(2026, 11, 21)]})

    monkeypatch.setattr(timeshare, "cn_today", lambda: date(2026, 11, 24))
    monkeypatch.setattr(timeshare.trading_day, "is_trading_day", lambda now=None: True)
    monkeypatch.setattr(timeshare, "cn_now", lambda: datetime(2026, 11, 24, 9, 29))
    assert timeshare.latest_day(_Repo()) == date(2026, 11, 21)
    monkeypatch.setattr(timeshare, "cn_now", lambda: datetime(2026, 11, 24, 9, 30))
    assert timeshare.latest_day(_Repo()) == date(2026, 11, 24)


def test_partition_with_stale_schema_is_still_readable(tmp_path):
    """多版本先后写过的分区: schema 不一致时读取仍要成功, 不能静默返回空。

    用真实 KlineRepository 而非假实现 —— 回归的正是它的多版本容错读取路径。
    """
    repo = KlineRepository(DataStore(tmp_path))
    part = tmp_path / timeshare.TIMESHARE_DIR / "date=2026-11-13" / "part.parquet"
    part.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "symbol": ["600519.SH"], "datetime": [datetime(2026, 11, 13, 9, 31)],
        "close": [10.0], "volume": [1.0], "amount": [1.0], "avg_price": [10.0],
        "legacy_extra": ["old"],
    }).write_parquet(part)

    out = timeshare.read_day(repo, date(2026, 11, 13), ["600519.SH"])
    assert out.height == 1
    assert out["close"].to_list() == [10.0]
