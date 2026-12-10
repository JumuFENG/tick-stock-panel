"""自选兜底同步: 数据范围 (A股/指数/ETF) 未勾选时, 自选里的对应标的仍要同步。"""
from __future__ import annotations

from types import SimpleNamespace

import polars as pl

from app.tickflow.capabilities import Cap

WATCH_STOCK = "600001.SH"
WATCH_ETF = "510300.SH"
WATCH_INDEX = "000001.SH"


def _write_watchlist(tmp_path, symbols: list[str]) -> None:
    d = tmp_path / "user_data"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": symbols}).write_parquet(d / "watchlist.parquet")


def _write_instruments(tmp_path, folder: str, symbols: list[str], asset_type: str) -> None:
    d = tmp_path / folder
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({"symbol": symbols, "asset_type": [asset_type] * len(symbols)}).write_parquet(
        d / f"{folder}.parquet")


def _env(tmp_path, monkeypatch, *, prefs_overrides: dict | None = None):
    """离线管道环境: 伪造数据源入口并记录调用, 仓库/维表/自选走真实读取路径。"""
    from app.config import settings as app_settings
    from app.jobs import daily_pipeline
    from app.services import index_sync, instrument_sync, kline_sync, preferences
    from app.tickflow.repository import DataStore, KlineRepository

    monkeypatch.setattr(app_settings, "data_dir", tmp_path)
    monkeypatch.setattr(preferences, "load", lambda: {
        "pipeline_pull_a_share": False, "pipeline_pull_index": False, "pipeline_pull_etf": False,
        "pipeline_regime_enabled": False, "minute_sync_enabled": False,
        "adj_factor_provider": "tickflow", "daily_data_provider": "tickflow",
        **(prefs_overrides or {}),
    })
    monkeypatch.setattr(instrument_sync, "sync_instruments", lambda *_: 0)
    monkeypatch.setattr(daily_pipeline, "run_pipeline", lambda **_: 0)
    monkeypatch.setattr(kline_sync, "sync_adj_factor", lambda *_, **__: (0, []))

    calls: dict[str, list] = {
        "batch": [], "index": [], "etf": [], "index_inst": [], "etf_inst": [], "etf_adj": [],
    }

    def _fake_batch(symbols, *_a, **_k):
        calls["batch"].append(list(symbols))
        return 0

    monkeypatch.setattr(kline_sync, "sync_and_persist_daily_batch", _fake_batch)
    monkeypatch.setattr(
        index_sync, "sync_and_persist_index_daily",
        lambda _repo, _capset, **kw: calls["index"].append(kw) or 0)
    monkeypatch.setattr(
        index_sync, "sync_and_persist_etf_daily",
        lambda _repo, _capset, **kw: calls["etf"].append(kw) or 0)
    monkeypatch.setattr(
        index_sync, "sync_index_instruments",
        lambda *_a, **_k: calls["index_inst"].append(1) or 0)

    def _fake_etf_adj(symbols, *_a, **_k):
        calls["etf_adj"].append(list(symbols))
        return 0, list(symbols)

    monkeypatch.setattr(index_sync, "sync_etf_adj_factor", _fake_etf_adj)

    def _fake_sync_etf_instruments(repo):
        # 模拟真实行为: 维表落盘 + 刷新 repo 缓存, 供 resolve_asset_type 分类
        repo.save_etf_instruments(pl.DataFrame({"symbol": [WATCH_ETF], "asset_type": ["etf"]}))
        calls["etf_inst"].append(1)
        return 1

    monkeypatch.setattr(index_sync, "sync_etf_instruments", _fake_sync_etf_instruments)

    repo = KlineRepository(DataStore(tmp_path))
    capset = SimpleNamespace(has=lambda key: key in {Cap.KLINE_DAILY_BATCH, Cap.ADJ_FACTOR})
    return daily_pipeline, repo, capset, calls


def test_watchlist_all_types_sync_when_scopes_unchecked(tmp_path, monkeypatch):
    _write_watchlist(tmp_path, [WATCH_STOCK, WATCH_ETF, WATCH_INDEX])
    _write_instruments(tmp_path, "instruments_etf", [WATCH_ETF], "etf")
    _write_instruments(tmp_path, "instruments_index", [WATCH_INDEX], "index")
    pipeline, repo, capset, calls = _env(tmp_path, monkeypatch)

    result = pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    # 个股: 只拉自选个股 (ETF/指数已分流, 不进股票批)
    assert calls["batch"] == [[WATCH_STOCK]]
    # 指数: 只拉自选指数
    assert calls["index"][0]["symbols_override"] == [WATCH_INDEX]
    # ETF: 先补自选的除权因子 (复权口径同全量), 再只拉自选 ETF
    assert calls["etf_adj"] == [[WATCH_ETF]]
    assert calls["etf"][0]["symbols_override"] == [WATCH_ETF]
    # 阶段真实跑过不记跳过; 未勾选就不动维表全量
    assert "sync_index" not in result["skipped_stages"]
    assert calls["index_inst"] == []
    assert calls["etf_inst"] == []


def test_watchlist_national_scope_pulls_national_etfs(tmp_path, monkeypatch):
    """自选+国家队: 自选 ETF 与国家队 ETF (code→symbol 走维表) 合并后一起拉。"""
    from app.custom.wide_base_flow.universe import ALL_CODES

    extra_etf = "159999.SZ"
    national_code = ALL_CODES[0]
    national_symbol = f"{national_code}.SH"
    # ETF 维表带 code 列, 供国家队 code→symbol 映射; 自选 ETF 不属国家队
    d = tmp_path / "instruments_etf"
    d.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "code": [national_code, ""],
        "symbol": [national_symbol, extra_etf],
        "asset_type": ["etf", "etf"],
    }).write_parquet(d / "instruments_etf.parquet")
    _write_watchlist(tmp_path, [extra_etf])
    _write_instruments(tmp_path, "instruments_index", [WATCH_INDEX], "index")

    pipeline, repo, capset, calls = _env(
        tmp_path, monkeypatch,
        prefs_overrides={"pipeline_pull_etf": "watchlist_national"},
    )
    pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    # 自选 ETF + 国家队 ETF 都在 symbols_override 里; 未动维表全量
    assert set(calls["etf"][0]["symbols_override"]) == {extra_etf, national_symbol}
    assert calls["etf_adj"] == [sorted({extra_etf, national_symbol})]


def test_watchlist_national_scope_no_symbols_skips_pull(tmp_path, monkeypatch):
    """自选+国家队解析不到标的时不得触发全量拉取 (空 symbols_override 会被当成全量)。"""
    pipeline, repo, capset, calls = _env(
        tmp_path, monkeypatch,
        prefs_overrides={"pipeline_pull_etf": "watchlist_national"},
    )
    pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    assert calls["etf"] == []
    assert calls["etf_adj"] == []


def test_empty_watchlist_no_extra_sync(tmp_path, monkeypatch):
    _write_instruments(tmp_path, "instruments_etf", [WATCH_ETF], "etf")
    _write_instruments(tmp_path, "instruments_index", [WATCH_INDEX], "index")
    pipeline, repo, capset, calls = _env(tmp_path, monkeypatch)

    result = pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    assert calls["batch"] == [] and calls["index"] == [] and calls["etf"] == []
    assert "sync_index" in result["skipped_stages"]


def test_checked_index_stays_full_and_watchlist_etf_falls_back(tmp_path, monkeypatch):
    _write_watchlist(tmp_path, [WATCH_STOCK, WATCH_ETF, WATCH_INDEX])
    _write_instruments(tmp_path, "instruments_etf", [WATCH_ETF], "etf")
    _write_instruments(tmp_path, "instruments_index", [WATCH_INDEX], "index")
    pipeline, repo, capset, calls = _env(
        tmp_path, monkeypatch, prefs_overrides={"pipeline_pull_index": True})

    result = pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    # 勾选的指数走全量: 同步维表、无 symbols_override
    assert calls["index_inst"]
    assert calls["index"][0].get("symbols_override") is None
    # 未勾选的 ETF 仍兜底: 只拉自选 ETF
    assert calls["etf"][0]["symbols_override"] == [WATCH_ETF]
    assert "sync_index" not in result["skipped_stages"]


def test_etf_instruments_backfilled_when_missing(tmp_path, monkeypatch):
    # 从未开启过 ETF 拉取的用户没有 instruments_etf 维表: 兜底先补维表,
    # 自选 ETF 才能被识别并同步 (而不是按个股口径空拉)
    _write_watchlist(tmp_path, [WATCH_ETF])
    _write_instruments(tmp_path, "instruments_index", [WATCH_INDEX], "index")
    pipeline, repo, capset, calls = _env(tmp_path, monkeypatch)

    pipeline.run_now(repo, capset)  # type: ignore[arg-type]

    assert calls["etf_inst"], "ETF 维表缺失时应先补维表"
    assert calls["etf"][0]["symbols_override"] == [WATCH_ETF]
    assert calls["batch"] == [], "维表补齐后自选 ETF 不应再按个股口径拉取"
