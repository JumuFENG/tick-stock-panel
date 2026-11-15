"""盘后管道分时阶段: 核心指数每天补齐 + 只补「盘中被看过而落了部分分时」的标的。

分时缺失不算致命 (图表回落分钟K), 所以门控只看「有没有配置分时源」,
拉取失败进 stage_errors 但管道继续。
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from app.jobs import daily_pipeline
from app.services import data_integrity, preferences
from app.services.index_const import CORE_INDEX_SYMBOLS
from app.tickflow.capabilities import CapabilitySet


def _run(tmp_path: Path, monkeypatch, *, timeshare_provider: str | None,
         pending: list[str] | None = None, fail: Exception | None = None):
    monkeypatch.setattr(daily_pipeline.settings, "data_dir", tmp_path)
    monkeypatch.setattr(preferences, "load", lambda: {
        "pipeline_pull_a_share": False, "pipeline_pull_etf": False,
        "pipeline_regime_enabled": False, "minute_sync_enabled": False,
    })
    monkeypatch.setattr(daily_pipeline.instrument_sync, "sync_instruments", lambda *_: 0)
    monkeypatch.setattr(daily_pipeline, "_resolve_universe", lambda *_: [])
    monkeypatch.setattr(daily_pipeline, "_invalidate", lambda *_: None)
    monkeypatch.setattr(daily_pipeline, "_refresh_views", lambda *_: None)
    monkeypatch.setattr(daily_pipeline, "_refresh_single_view", lambda *_: None)
    monkeypatch.setattr(data_integrity, "scan_recent_integrity", lambda *_, **__: [])

    if timeshare_provider is None:
        monkeypatch.setattr(daily_pipeline.timeshare, "resolve_provider", lambda: (None, None))
    else:
        monkeypatch.setattr(
            daily_pipeline.timeshare, "resolve_provider", lambda: (object(), None),
        )
    monkeypatch.setattr(
        daily_pipeline.timeshare, "pending_symbols",
        lambda repo, day: list(pending or []),
    )
    calls: list[list[str]] = []

    def fake_complete(repo, day, symbols, **kwargs):
        calls.append(list(symbols))
        if fail is not None:
            raise fail
        return len(symbols)

    monkeypatch.setattr(daily_pipeline.timeshare, "complete_day", fake_complete)
    repo = SimpleNamespace(
        store=SimpleNamespace(data_dir=tmp_path),
        latest_daily_date=lambda: date(2026, 11, 13),
    )
    return daily_pipeline.run_now(repo, CapabilitySet(set())), calls


def test_timeshare_stage_pulls_core_indexes_plus_pending(tmp_path, monkeypatch):
    result, calls = _run(tmp_path, monkeypatch, timeshare_provider="pylone",
                         pending=["600519.SH", "000001.SH"])
    assert len(calls) == 1
    # 核心指数都在; 盘中被看过的个股补进来; 与核心指数重合的不重复
    assert set(CORE_INDEX_SYMBOLS) <= set(calls[0])
    assert "600519.SH" in calls[0]
    assert calls[0].count("000001.SH") == 1
    assert "sync_timeshare" not in result["skipped_stages"]


def test_timeshare_stage_skipped_without_provider(tmp_path, monkeypatch):
    result, calls = _run(tmp_path, monkeypatch, timeshare_provider=None)
    assert calls == []
    assert "sync_timeshare" in result["skipped_stages"]


def test_timeshare_stage_failure_is_soft_but_reported(tmp_path, monkeypatch):
    """分时失败不中断管道, 但如实进 stage_errors → 任务终态标记 failed。"""
    import pytest

    with pytest.raises(daily_pipeline.PipelineStageError, match="timeshare"):
        _run(tmp_path, monkeypatch, timeshare_provider="pylone",
             fail=RuntimeError("upstream down"))
