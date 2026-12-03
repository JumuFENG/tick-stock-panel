"""宽基动向本地存储: 份额 / 净值 / 派生日线 / 元数据。

目录固定 `data/user_data/extensions/wide_base_flow/`; parquet 与 JSON 都走
仓库的原子写, 读者不会看到半截文件。
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

import polars as pl

from app.services.fs_utils import atomic_write_parquet, atomic_write_text

logger = logging.getLogger(__name__)

SHARES_SCHEMA: dict[str, pl.DataType] = {
    "code": pl.Utf8,
    "trade_date": pl.Date,
    "shares": pl.Float64,
    "source": pl.Utf8,
    "observed_at": pl.Utf8,
    "gap": pl.Boolean,
}

NAV_SCHEMA: dict[str, pl.DataType] = {
    "code": pl.Utf8,
    "trade_date": pl.Date,
    "nav_unit": pl.Float64,
    "source": pl.Utf8,
    "fetched_at": pl.Utf8,
}

DAILY_SCHEMA: dict[str, pl.DataType] = {
    "code": pl.Utf8,
    "trade_date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "amount": pl.Float64,
    "change_pct": pl.Float64,
    "shares": pl.Float64,
    "nav": pl.Float64,
    "share_change": pl.Float64,
    "primary_flow": pl.Float64,
    "share_gap": pl.Boolean,
    "quality": pl.Utf8,
    "updated_at": pl.Utf8,
}

_META_LOCK = threading.RLock()


class WideBaseStore:
    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir) / "user_data" / "extensions" / "wide_base_flow"
        self.shares_path = self.root / "shares.parquet"
        self.nav_path = self.root / "nav.parquet"
        self.daily_path = self.root / "daily.parquet"
        self.series_history_path = self.root / "series_history.json"
        self.meta_path = self.root / "meta.json"

    # -- parquet -------------------------------------------------------

    def _read(self, path: Path, schema: dict[str, pl.DataType]) -> pl.DataFrame:
        if not path.exists():
            return pl.DataFrame(schema=schema)
        try:
            return pl.read_parquet(path)
        except Exception as exc:  # noqa: BLE001 — 损坏时降级为空, 由 refresh 重建
            logger.warning("wide-base: 读取 %s 失败: %s", path.name, exc)
            return pl.DataFrame(schema=schema)

    def _write(self, df: pl.DataFrame, path: Path, schema: dict[str, pl.DataType]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write_parquet(df.select(list(schema)), path)

    def load_shares(self) -> pl.DataFrame:
        return self._read(self.shares_path, SHARES_SCHEMA)

    def save_shares(self, df: pl.DataFrame) -> None:
        self._write(df.sort(["code", "trade_date"]), self.shares_path, SHARES_SCHEMA)

    def load_nav(self) -> pl.DataFrame:
        return self._read(self.nav_path, NAV_SCHEMA)

    def save_nav(self, df: pl.DataFrame) -> None:
        self._write(df.sort(["code", "trade_date"]), self.nav_path, NAV_SCHEMA)

    def load_daily(self) -> pl.DataFrame:
        return self._read(self.daily_path, DAILY_SCHEMA)

    def save_daily(self, df: pl.DataFrame) -> None:
        self._write(df.sort(["code", "trade_date"]), self.daily_path, DAILY_SCHEMA)

    # -- 上游历史序列 (一次性导入, 金额单位 = 元) ------------------------

    def load_series_history(self) -> dict:
        if not self.series_history_path.exists():
            return {}
        try:
            value = json.loads(self.series_history_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("wide-base: 读取 series_history.json 失败: %s", exc)
            return {}
        return value if isinstance(value, dict) else {}

    def save_series_history(self, data: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.series_history_path, json.dumps(data, ensure_ascii=False))

    # -- meta ----------------------------------------------------------

    def read_meta(self) -> dict:
        with _META_LOCK:
            if not self.meta_path.exists():
                return {}
            try:
                value = json.loads(self.meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("wide-base: 读取 meta.json 失败: %s", exc)
                return {}
            return value if isinstance(value, dict) else {}

    def update_meta(self, **fields) -> dict:
        with _META_LOCK:
            meta = self.read_meta()
            meta.update(fields)
            self.root.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.meta_path, json.dumps(meta, ensure_ascii=False, indent=2))
            return meta
