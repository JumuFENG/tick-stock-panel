import json
from datetime import date, datetime

import pytest

from app.services import market_amount as ma


def _freeze(monkeypatch, when: datetime) -> None:
    monkeypatch.setattr(ma, "cn_now", lambda: when)


def test_observe_records_minute_and_compares_with_previous_day(tmp_path, monkeypatch):
    _freeze(monkeypatch, datetime(2026, 11, 12, 10, 0))
    assert ma.observe(tmp_path, 100.0, live=True) is None  # 首日: 没有昨日样本

    _freeze(monkeypatch, datetime(2026, 11, 13, 10, 0))
    assert ma.observe(tmp_path, 120.0, live=True) == 100.0


def test_observe_ignores_samples_far_from_current_minute(tmp_path, monkeypatch):
    _freeze(monkeypatch, datetime(2026, 11, 12, 10, 0))
    ma.observe(tmp_path, 100.0, live=True)

    _freeze(monkeypatch, datetime(2026, 11, 13, 10, 5))
    assert ma.observe(tmp_path, 120.0, live=True) is None


def test_observe_after_close_uses_last_sample_of_today(tmp_path, monkeypatch):
    _freeze(monkeypatch, datetime(2026, 11, 12, 14, 59))
    ma.observe(tmp_path, 100.0, live=True)

    _freeze(monkeypatch, datetime(2026, 11, 13, 14, 30))
    ma.observe(tmp_path, 110.0, live=True)

    # 收盘后不采样, 拿当天最后一条(14:30)去比昨日同一时刻
    _freeze(monkeypatch, datetime(2026, 11, 13, 16, 0))
    assert ma.observe(tmp_path, 900.0, live=False) is None  # 昨日没有 14:30 样本

    _freeze(monkeypatch, datetime(2026, 11, 13, 14, 59))
    assert ma.observe(tmp_path, 111.0, live=True) == 100.0


@pytest.mark.parametrize("weekend", [date(2026, 11, 14), date(2026, 11, 15)])
def test_prev_same_time_skips_days_without_samples(tmp_path, weekend):
    (tmp_path / "market_amount").mkdir()
    (tmp_path / "market_amount" / "date=2026-11-13.json").write_text('{"10:00": 88.0}', encoding="utf-8")

    assert ma.prev_same_time(tmp_path, weekend, "10:00") == 88.0
    assert ma.prev_same_time(tmp_path, date(2026, 11, 14), "13:00") is None


def test_prev_same_time_without_any_history(tmp_path):
    assert ma.prev_same_time(tmp_path, date(2026, 11, 13), "10:00") is None


def test_poll_round_samples_market_amount(tmp_path, monkeypatch):
    """轮询每轮顺手采样, 不依赖看板请求打开才有昨日样本。"""
    from types import SimpleNamespace

    import polars as pl

    from app.services import quote_service as qs

    _freeze(monkeypatch, datetime(2026, 11, 13, 10, 0))
    monkeypatch.setattr(qs, "cn_now", lambda: datetime(2026, 11, 13, 10, 0))
    service = qs.QuoteService()
    service._repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))

    rows = pl.DataFrame({"symbol": ["600519.SH", "000001.SZ"], "amount": [1234.0, 66.0]})
    service._sample_market_amount(rows, None)

    samples = json.loads((tmp_path / "market_amount" / "date=2026-11-13.json").read_text())
    assert samples == {"10:00": 1300.0}

    # 部分源补拉的轮次只含子集股票, 不能当成全市场成交额
    service._sample_market_amount(rows, {"stock"})
    assert json.loads((tmp_path / "market_amount" / "date=2026-11-13.json").read_text()) == {"10:00": 1300.0}
