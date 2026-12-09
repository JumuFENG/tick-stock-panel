commit 801c5700d1d9219e1658dc1443c6fda725c0c362
Author: chuazhou <chuazhou@outlook.com>
Date:   Thu Dec 3 21:30:58 2026 +0800

    feat(data): ETF 数据范围改为全部/自选+国家队/不更新三选一
    
    Signed-off-by: chuazhou <chuazhou@outlook.com>

diff --git a/backend/tests/test_pipeline_watchlist_fallback.py b/backend/tests/test_pipeline_watchlist_fallback.py
index b47ab849..e8b0af50 100644
--- a/backend/tests/test_pipeline_watchlist_fallback.py
+++ b/backend/tests/test_pipeline_watchlist_fallback.py
@@ -102,6 +102,47 @@ def test_watchlist_all_types_sync_when_scopes_unchecked(tmp_path, monkeypatch):
     assert calls["etf_inst"] == []
 
 
+def test_watchlist_national_scope_pulls_national_etfs(tmp_path, monkeypatch):
+    """自选+国家队: 自选 ETF 与国家队 ETF (code→symbol 走维表) 合并后一起拉。"""
+    from app.custom.wide_base_flow.universe import ALL_CODES
+
+    extra_etf = "159999.SZ"
+    national_code = ALL_CODES[0]
+    national_symbol = f"{national_code}.SH"
+    # ETF 维表带 code 列, 供国家队 code→symbol 映射; 自选 ETF 不属国家队
+    d = tmp_path / "instruments_etf"
+    d.mkdir(parents=True, exist_ok=True)
+    pl.DataFrame({
+        "code": [national_code, ""],
+        "symbol": [national_symbol, extra_etf],
+        "asset_type": ["etf", "etf"],
+    }).write_parquet(d / "instruments_etf.parquet")
+    _write_watchlist(tmp_path, [extra_etf])
+    _write_instruments(tmp_path, "instruments_index", [WATCH_INDEX], "index")
+
+    pipeline, repo, capset, calls = _env(
+        tmp_path, monkeypatch,
+        prefs_overrides={"pipeline_pull_etf": "watchlist_national"},
+    )
+    pipeline.run_now(repo, capset)  # type: ignore[arg-type]
+
+    # 自选 ETF + 国家队 ETF 都在 symbols_override 里; 未动维表全量
+    assert set(calls["etf"][0]["symbols_override"]) == {extra_etf, national_symbol}
+    assert calls["etf_adj"] == [sorted({extra_etf, national_symbol})]
+
+
+def test_watchlist_national_scope_no_symbols_skips_pull(tmp_path, monkeypatch):
+    """自选+国家队解析不到标的时不得触发全量拉取 (空 symbols_override 会被当成全量)。"""
+    pipeline, repo, capset, calls = _env(
+        tmp_path, monkeypatch,
+        prefs_overrides={"pipeline_pull_etf": "watchlist_national"},
+    )
+    pipeline.run_now(repo, capset)  # type: ignore[arg-type]
+
+    assert calls["etf"] == []
+    assert calls["etf_adj"] == []
+
+
 def test_empty_watchlist_no_extra_sync(tmp_path, monkeypatch):
     _write_instruments(tmp_path, "instruments_etf", [WATCH_ETF], "etf")
     _write_instruments(tmp_path, "instruments_index", [WATCH_INDEX], "index")
