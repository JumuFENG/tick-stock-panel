"""指数/ETF 全量同步后按 symbol 回补落后标的, 并挡掉停牌/退市。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import polars as pl

from app.data_providers.capability_set import Cap

TODAY = date(2026, 11, 30)
OLD = TODAY - timedelta(days=90)
FAR = TODAY - timedelta(days=12)
MID_2 = TODAY - timedelta(days=8)
MID = TODAY - timedelta(days=4)


def _write_family(tmp_path, table: str, rows: dict[date, list[str]]) -> None:
    for day, symbols in rows.items():
        part = tmp_path / table / f"date={day.isoformat()}"
        part.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"symbol": symbols, "date": [day] * len(symbols)}).write_parquet(
            part / "part.parquet")


def _family_rows(*, laggard: bool = True) -> dict[date, list[str]]:
    # 门槛窗口=3 (测试内缩小): days[-3] = MID_2, OLD 更早视为退市不回补。
    rows = {d: ["FAST"] for d in (FAR, MID_2, MID, TODAY)}
    rows[OLD] = ["FAST", "DEAD"]
    if laggard:
        rows[MID].append("LAGGARD")
    return rows


def _env(tmp_path, monkeypatch, *, prefs: dict):
    from app.config import settings as app_settings
    from app.jobs import daily_pipeline
    from app.services import index_sync, instrument_sync, kline_sync, preferences
    from app.repository import DataStore, KlineRepository

    monkeypatch.setattr(app_settings, "data_dir", tmp_path)
    monkeypatch.setattr(daily_pipeline, "cn_today", lambda: TODAY)
    monkeypatch.setattr(daily_pipeline, "_LAG_RETRY_WINDOW", 3)
    monkeypatch.setattr(preferences, "load", lambda: {
        "pipeline_pull_a_share": False, "pipeline_pull_index": False, "pipeline_pull_etf": False,
        "pipeline_regime_enabled": False, "minute_sync_enabled": False,
        "adj_factor_provider": "tickflow", "daily_data_provider": "tickflow",
        **prefs,
    })
    monkeypatch.setattr(instrument_sync, "sync_instruments", lambda *_: 0)
    monkeypatch.setattr(kline_sync, "sync_adj_factor", lambda *_, **__: (0, []))
    monkeypatch.setattr(index_sync, "sync_index_instruments", lambda *_a, **_k: 0)
    monkeypatch.setattr(index_sync, "sync_etf_instruments", lambda *_a, **_k: 0)
    monkeypatch.setattr(index_sync, "sync_etf_adj_factor", lambda *_, **__: (0, []))

    calls: dict[str, list] = {"index": [], "etf": []}
    monkeypatch.setattr(
        index_sync, "sync_and_persist_index_daily",
        lambda _repo, _capset, **kw: calls["index"].append(kw) or 0)
    monkeypatch.setattr(
        index_sync, "sync_and_persist_etf_daily",
        lambda _repo, _capset, **kw: calls["etf"].append(kw) or 0)

    repo = KlineRepository(DataStore(tmp_path))
    capset = SimpleNamespace(has=lambda key: key in {Cap.KLINE_DAILY_BATCH, Cap.ADJ_FACTOR})
    return daily_pipeline, repo, capset, calls


def test_index_full_sync_retries_only_lagging_symbols(tmp_path, monkeypatch):
    _write_family(tmp_path, "kline_index_enriched", _family_rows())
    pipeline, repo, capset, calls = _env(tmp_path, monkeypatch, prefs={"pipeline_pull_index": True})

    pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    assert len(calls["index"]) == 2
    assert calls["index"][0].get("symbols_override") is None
    assert calls["index"][1]["symbols_override"] == ["LAGGARD"]
    assert calls["index"][1]["start_date"] == datetime.combine(MID, datetime.min.time())


def test_no_retry_when_family_is_fresh(tmp_path, monkeypatch):
    _write_family(tmp_path, "kline_index_enriched", _family_rows(laggard=False))
    pipeline, repo, capset, calls = _env(tmp_path, monkeypatch, prefs={"pipeline_pull_index": True})

    pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    assert len(calls["index"]) == 1


def test_integrity_stale_day_floors_retry_start(tmp_path, monkeypatch):
    from app.services import data_integrity

    _write_family(tmp_path, "kline_index_enriched", _family_rows())
    monkeypatch.setattr(data_integrity, "scan_recent_integrity", lambda *_a, **_k: [
        data_integrity.IntegrityIssue(day=FAR, table="kline_index_daily", kind="missing"),
    ])
    pipeline, repo, capset, calls = _env(tmp_path, monkeypatch, prefs={"pipeline_pull_index": True})

    pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    assert calls["index"][1]["start_date"] == datetime.combine(FAR, datetime.min.time())


def test_etf_full_sync_retries_only_lagging_symbols(tmp_path, monkeypatch):
    _write_family(tmp_path, "kline_etf_enriched", _family_rows())
    pipeline, repo, capset, calls = _env(tmp_path, monkeypatch, prefs={"pipeline_pull_etf": True})

    pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    assert len(calls["etf"]) == 2
    assert calls["etf"][0].get("symbols_override") is None
    assert calls["etf"][1]["symbols_override"] == ["LAGGARD"]
    assert calls["etf"][1]["start_date"] == datetime.combine(MID, datetime.min.time())


def test_laggard_scan_tolerates_extra_columns(tmp_path, monkeypatch):
    _write_family(tmp_path, "kline_index_enriched", _family_rows())
    part = tmp_path / "kline_index_enriched" / f"date={FAR.isoformat()}" / "part.parquet"
    pl.read_parquet(part).with_columns(
        pl.lit(None, dtype=pl.Int64).alias("quote_ts")).write_parquet(part)
    pipeline, repo, capset, calls = _env(tmp_path, monkeypatch, prefs={"pipeline_pull_index": True})

    pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    assert calls["index"][1]["symbols_override"] == ["LAGGARD"]
