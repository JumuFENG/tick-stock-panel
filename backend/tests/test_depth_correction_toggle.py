"""「启用真假板修正」关闭时: 不落盘、不应用 sealed, 只按价格判断涨跌停。

价格触板信号 (signal_limit_up/down) 来自 enriched, 与 sealed 独立;
sealed 的写侧 (定版/启动补跑) 和读侧 (查询叠加) 都必须受开关门控。
历史 depth5 不自动重写, 由用户点「立即修正」显式重算。
"""
from __future__ import annotations

import types
from datetime import date
from unittest.mock import patch

import polars as pl

from app.services import preferences
from app.services.depth_service import DepthService

_DAY = date(2026, 11, 18)


def _toggle(enabled: bool):
    return patch.object(preferences, "get_limit_ladder_monitor_enabled", return_value=enabled)


def _service(tmp_path) -> DepthService:
    svc = DepthService()
    svc.set_repo(types.SimpleNamespace(store=types.SimpleNamespace(data_dir=tmp_path)))
    return svc


def _seed_sealed(svc: DepthService, tmp_path) -> None:
    """同时准备内存缓存和 parquet, 覆盖两条读路径。"""
    with svc._lock:
        svc._sealed_cache = {
            "600000.SH": {
                "sealed_up": False, "sealed_down": None,
                "ask1_vol": 10, "bid1_vol": 100,
                "status": "limit_up", "fetched_ts": 1.0,
            },
        }
        svc._sealed_ready = True
        svc._sealed_date = _DAY
    part = tmp_path / "depth5" / f"date={_DAY.isoformat()}" / "part.parquet"
    part.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([{
        "symbol": "600000.SH", "sealed_up": False, "sealed_down": None,
        "ask1_vol": 10, "bid1_vol": 100, "status": "limit_up", "fetched_at": 1.0,
    }], schema={
        "symbol": pl.Utf8, "sealed_up": pl.Boolean, "sealed_down": pl.Boolean,
        "ask1_vol": pl.Int64, "bid1_vol": pl.Int64, "status": pl.Utf8, "fetched_at": pl.Float64,
    }).write_parquet(part)


def test_read_side_ignores_sealed_when_toggle_off(tmp_path):
    svc = _service(tmp_path)
    _seed_sealed(svc, tmp_path)

    with _toggle(False):
        assert svc.get_sealed_map(_DAY, is_down=False) == {}
        assert svc.get_sealed_map(_DAY, is_down=True) == {}
        assert svc.is_sealed_ready(_DAY) is False

    # 开启后立即生效: 已有数据不需重拉即可重新参与修正
    with _toggle(True):
        assert svc.get_sealed_map(_DAY, is_down=False)["600000.SH"]["sealed"] is False
        assert svc.is_sealed_ready(_DAY) is True


def test_read_side_parquet_ignored_when_toggle_off(tmp_path):
    svc = _service(tmp_path)
    _seed_sealed(svc, tmp_path)
    with svc._lock:  # 清内存, 强制走 parquet
        svc._sealed_cache = {}
        svc._sealed_date = None
        svc._sealed_ready = False

    with _toggle(False):
        assert svc.get_sealed_map(_DAY, is_down=False) == {}
        assert svc.is_sealed_ready(_DAY) is False

    with _toggle(True):
        assert svc.get_sealed_map(_DAY, is_down=False)["600000.SH"]["sealed"] is False


def test_finalize_and_boot_check_skip_when_toggle_off(tmp_path):
    svc = _service(tmp_path)
    with _toggle(False), \
            patch.object(svc, "_has_capability", return_value=True), \
            patch.object(svc, "_fetch_and_seal") as fetch, \
            patch.object(svc, "_restore_from_parquet") as restore:
        svc.finalize()
        svc.boot_check()
    fetch.assert_not_called()
    restore.assert_not_called()


def test_manual_recompute_still_works_when_toggle_off(tmp_path):
    """「立即修正」是用户显式重算, 不受开关限制 (历史数据修正入口)。"""
    svc = _service(tmp_path)
    with _toggle(False), \
            patch.object(svc, "_has_capability", return_value=True), \
            patch.object(svc, "_fetch_and_seal") as fetch:
        with svc._lock:
            svc._sealed_cache = {"600000.SH": {}}
        result = svc.run_once()
    assert result["ok"] is True
    fetch.assert_called_once_with(persist=True)
