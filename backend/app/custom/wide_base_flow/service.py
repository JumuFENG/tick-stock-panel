"""宽基动向: 采集、派生、聚合与只读快照。

数据流:
  一次性份额导入 (bootstrap) → 本项目 ETF 日线 → 交易所官方份额 (自带交易日) / lsjz 净值
  → 最近 60 个交易日的派生日线 (share_change / primary_flow / quality)
  → GET 只读本地 parquet。

口径红线:
  - 份额变化 ≠ 国家队买卖; 本模块只输出一级净申购, 不做归因。
  - 缺失/待更新一律 None, 不填 0。
  - 净值日期必须等于份额日期, 否则 nav_pending。
"""

from __future__ import annotations

import logging
import statistics
import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path

import polars as pl

from app.market_time import cn_now, in_continuous_session
from app.services.trading_day import cached_verdict

from . import estimate, sources
from .store import DAILY_SCHEMA, SHARES_SCHEMA, WideBaseStore
from .universe import ALL_CODES, CATEGORIES, UNKNOWN_CATEGORY, category_of

logger = logging.getLogger(__name__)

WINDOWS = (5, 20, 60)
KPI_WINDOWS = (5, 21, 120, 242)
HISTORY_DAYS = 120
POST_CLOSE = dt_time(15, 10)
REFRESH_DEBOUNCE_S = 60.0
BAR_SYNC_DAYS = HISTORY_DAYS * 2

_BAR_COLS = ["symbol", "date", "open", "high", "low", "close", "volume", "amount"]


def _is_split_merge(rs: float | None, rn: float | None) -> bool:
    if rs is None or rn is None:
        return False
    return abs(rs - 1) > 0.30 and (rs - 1) * (rn - 1) < 0 and 0.6 < rs * rn < 1.6


class WideBaseService:
    def __init__(self, data_dir: Path, repo, *, capset=None) -> None:
        self._data_dir = Path(data_dir)
        self.repo = repo
        self.store = WideBaseStore(self._data_dir)
        self._capset = capset
        self._refresh_lock = threading.Lock()
        # 当日二级估算: 只在 refresh 里算一次, GET 纯读最近一次结果 (进程重启后为空)。
        self._last_estimate: dict | None = None
        # 测试置 0, 避免 34 次净值请求真的等 34 秒。
        self.nav_interval = 1.0

    # ------------------------------------------------------------------
    # 生命周期 / 门控
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._refresh_lock.locked()

    def _capabilities(self):
        if self._capset is not None:
            return self._capset
        try:
            from app.tickflow.policy import detect_capabilities

            return detect_capabilities()
        except Exception as exc:  # noqa: BLE001 — 探测失败按无能力降级
            logger.warning("wide-base: 能力探测失败: %s", exc)
            from app.tickflow.capabilities import CapabilitySet

            return CapabilitySet()

    # ------------------------------------------------------------------
    # refresh
    # ------------------------------------------------------------------

    def refresh(self, trigger: str = "manual") -> dict:
        if not self._refresh_lock.acquire(blocking=False):
            return {"ok": False, "status": "busy", "trigger": trigger}
        try:
            now = cn_now()
            debounced = self._debounced(now, trigger)
            if debounced is not None:
                return debounced
            result = self._execute(trigger, now)
            self.store.update_meta(
                last_refresh_at=now.isoformat(),
                last_refresh_result=result,
            )
            return result
        finally:
            self._refresh_lock.release()

    def _debounced(self, now: datetime, trigger: str):
        last_at = self.store.read_meta().get("last_refresh_at")
        if not isinstance(last_at, str):
            return None
        try:
            last = datetime.fromisoformat(last_at)
        except ValueError:
            return None
        if last.tzinfo is None:
            last = last.replace(tzinfo=now.tzinfo)
        if (now - last).total_seconds() >= REFRESH_DEBOUNCE_S:
            return None
        previous = self.store.read_meta().get("last_refresh_result") or {}
        return {**previous, "status": "debounced", "debounced": True, "trigger": trigger}

    def needs_pre_open_refresh(self, now: datetime | None = None) -> bool:
        """盘前检查: 上一交易日的份额/净值是否齐了。"""
        now = now or cn_now()
        meta = self.store.read_meta()
        past = [d for d in _parse_days(meta.get("trading_days")) if d < now.date()]
        if not past:
            return True
        prev = past[-1]
        codes = meta.get("codes") or [{"code": code} for code in ALL_CODES]
        shares = _latest_by_code(self.store.load_shares(), "trade_date")
        nav = _latest_by_code(self.store.load_nav(), "trade_date")
        for entry in codes:
            code = entry["code"]
            if shares.get(code) is None or shares[code] < prev:
                return True
            if nav.get(code) is None or nav[code] < prev:
                return True
        return False

    def _execute(self, trigger: str, now: datetime) -> dict:
        started = now.isoformat()
        try:
            body = self._run(trigger, now)
        except Exception as exc:  # noqa: BLE001 — 失败保留旧数据, 不整页 500
            logger.warning("wide-base: refresh 失败: %s", exc)
            body = {"ok": False, "status": "error", "errors": [str(exc)]}
        body["trigger"] = trigger
        body["started_at"] = started
        body["finished_at"] = cn_now().isoformat()
        return body

    def _run(self, trigger: str, now: datetime) -> dict:
        notes: list[str] = []
        errors: list[str] = []

        bootstrap = self._ensure_bootstrap()
        if bootstrap == "uninitialized":
            return {
                "ok": False,
                "status": "uninitialized",
                "errors": ["未找到 _etf_shares_cache.json, 无法初始化份额"],
            }
        self._ensure_history(notes)

        codes = self._resolve_pool(notes)
        if not codes:
            return {"ok": False, "status": "no_pool", "errors": ["ETF 维表为空, 无法解析标的"]}

        bar_dates, bars = self._load_bars(codes, now, errors)
        if self._sync_daily_bars(codes, bars, now, notes):
            bar_dates, bars = self._load_bars(codes, now, errors)

        index_dates = self._index_dates(now, errors)
        today = now.date()
        calendar = sorted({d for d in (bar_dates | index_dates) if d <= today})[-HISTORY_DAYS:]
        if not calendar:
            return {"ok": False, "status": "no_calendar", "errors": ["本地无日线, 请先同步"]}

        self.store.update_meta(
            trading_days=[d.isoformat() for d in calendar],
            codes=codes,
        )

        shares_added = self._update_shares(now, calendar, bar_dates, codes, errors)
        nav_added = self._update_nav(now, codes, errors)
        include_today = today in bar_dates and now.weekday() < 5 and now.time() >= POST_CLOSE
        rows = self._recompute(calendar, bars, codes, now, include_today=include_today)
        self._update_estimate(now, codes, bars)

        return {
            "ok": True,
            "status": "ready",
            "bootstrap": bootstrap,
            "bars": len(bars),
            "calendar_days": len(calendar),
            "calendar_latest": calendar[-1].isoformat(),
            "shares_added": shares_added,
            "nav_added": nav_added,
            "daily_rows": rows,
            "notes": notes,
            "errors": errors,
        }

    # ------------------------------------------------------------------
    # 标的 / 份额初始化
    # ------------------------------------------------------------------

    def _ensure_bootstrap(self) -> str:
        meta = self.store.read_meta()
        if meta.get("bootstrapped_at"):
            return "ready"
        path = sources.bootstrap_path(self._data_dir)
        if not path.exists():
            return "uninitialized"
        try:
            data = sources.load_bootstrap(path)
        except Exception as exc:  # noqa: BLE001 — 坏文件不清表, 下次再试
            logger.warning("wide-base: 份额缓存导入失败: %s", exc)
            return "uninitialized"

        now = cn_now()
        today = now.date()
        rows = []
        for day_str, values in data.items():
            try:
                day = datetime.strptime(day_str, "%Y%m%d").date()
            except ValueError:
                continue
            if day > today:
                continue
            for code, value in values.items():
                rows.append(
                    {
                        "code": code,
                        "trade_date": day,
                        "shares": value,
                        "source": "bootstrap",
                        "observed_at": now.isoformat(),
                        "gap": False,
                    }
                )
        if not rows:
            logger.warning("wide-base: 份额缓存没有可用行: %s", path)
            return "uninitialized"
        incoming = pl.DataFrame(rows).cast(
            {
                "code": pl.Utf8,
                "trade_date": pl.Date,
                "shares": pl.Float64,
                "source": pl.Utf8,
                "observed_at": pl.Utf8,
                "gap": pl.Boolean,
            }
        )

        existing = self.store.load_shares()
        merged = (
            pl.concat([incoming, existing]).unique(
                subset=["code", "trade_date"], keep="last", maintain_order=True
            )
            if not existing.is_empty()
            else incoming
        )
        self.store.save_shares(merged)
        stat = path.stat()
        self.store.update_meta(
            bootstrapped_at=now.isoformat(),
            bootstrap_source={"path": str(path), "mtime": stat.st_mtime, "size": stat.st_size},
        )
        return "ready"

    def _ensure_history(self, notes: list[str]) -> None:
        """首次从上游 index.html 导入 2021 年起的净买卖/持仓历史; 之后只读本地副本。"""
        if self.store.load_series_history():
            return
        # 上游目录以首次份额导入记录的来源为准 (默认 import/ 目录通常不存在)
        source = self.store.read_meta().get("bootstrap_source") or {}
        upstream = source.get("path")
        path = (
            Path(upstream).parent / "index.html"
            if upstream
            else sources.bootstrap_path(self._data_dir).parent / "index.html"
        )
        if not path.exists():
            notes.append("未找到上游 index.html, 历史序列仅覆盖净值区间")
            return
        try:
            data = sources.load_upstream_history(path)
        except Exception as exc:  # noqa: BLE001 — 导入失败不影响当日刷新
            notes.append(f"上游历史序列导入失败: {exc}")
            return
        self.store.save_series_history(data)
        stat = path.stat()
        self.store.update_meta(
            history_source={"path": str(path), "mtime": stat.st_mtime, "size": stat.st_size}
        )
        notes.append(f"上游历史序列已导入 {len(data['dates'])} 日")

    def _resolve_pool(self, notes: list[str]) -> list[dict]:
        try:
            instruments = self.repo.get_etf_instruments()
        except Exception as exc:  # noqa: BLE001 — 维表失败按空池处理
            notes.append(f"ETF 维表读取失败: {exc}")
            return []
        mapping: dict[str, dict] = {}
        if not instruments.is_empty() and "code" in instruments.columns:
            for row in instruments.iter_rows(named=True):
                code = str(row.get("code") or "")
                if code:
                    mapping[code] = {
                        "symbol": row.get("symbol"),
                        "name": row.get("name") or code,
                    }

        codes = []
        for code in ALL_CODES:
            found = mapping.get(code)
            if not found or not found.get("symbol"):
                notes.append(f"{code} 无 ETF symbol, 跳过")
                continue
            codes.append(
                {
                    "code": code,
                    "symbol": found["symbol"],
                    "name": found.get("name") or code,
                    "category": category_of(code),
                }
            )

        shares = self.store.load_shares()
        if not shares.is_empty():
            latest = shares["trade_date"].max()
            unknown = sorted(
                set(shares.filter(pl.col("trade_date") == latest)["code"].to_list()) - set(ALL_CODES)
            )
            for code in unknown:
                found = mapping.get(code)
                if not found or not found.get("symbol"):
                    notes.append(f"未分类代码 {code} 无 ETF symbol, 跳过")
                    continue
                notes.append(f"未分类代码 {code}")
                codes.append(
                    {
                        "code": code,
                        "symbol": found["symbol"],
                        "name": found.get("name") or code,
                        "category": UNKNOWN_CATEGORY,
                    }
                )
        return codes

    # ------------------------------------------------------------------
    # 行情
    # ------------------------------------------------------------------

    def _load_bars(self, codes: list[dict], now: datetime, errors: list[str]):
        from app.services.daily_health import DailyIntegrityError

        start = now.date() - timedelta(days=BAR_SYNC_DAYS)
        end = now.date()
        bars: dict[str, pl.DataFrame] = {}
        dates: set[date] = set()
        for entry in codes:
            try:
                df = self.repo.get_etf_daily(entry["symbol"], start, end, columns=_BAR_COLS)
            except DailyIntegrityError as exc:
                errors.append(f"{entry['code']} 日线不可用: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001 — 单只失败不整页失败
                errors.append(f"{entry['code']} 日线读取失败: {exc}")
                continue
            if df.is_empty() or "date" not in df.columns:
                continue
            for col in ("open", "high", "low", "close", "volume", "amount"):
                if col in df.columns:
                    df = df.with_columns(pl.col(col).cast(pl.Float64))
            bars[entry["code"]] = df
            dates.update(df["date"].to_list())
        return dates, bars

    def _sync_daily_bars(
        self, codes: list[dict], bars: dict[str, pl.DataFrame], now: datetime, notes: list[str]
    ) -> bool:
        expected_prev = now.date() - timedelta(days=1)
        while expected_prev.weekday() >= 5:
            expected_prev -= timedelta(days=1)
        stale = [
            entry
            for entry in codes
            if bars.get(entry["code"]) is None
            or bars[entry["code"]].is_empty()
            or bars[entry["code"]]["date"].max() < expected_prev
        ]
        if not stale:
            return False
        symbols = [entry["symbol"] for entry in codes if entry.get("symbol")]
        if not symbols:
            return False
        try:
            from app.services.index_sync import sync_and_persist_etf_daily

            written = sync_and_persist_etf_daily(
                self.repo,
                self._capabilities(),
                count=BAR_SYNC_DAYS,
                symbols_override=symbols,
            )
        except Exception as exc:  # noqa: BLE001 — 回补失败沿用本地数据
            notes.append(f"ETF 日线回补失败: {exc}")
            return False
        notes.append(f"ETF 日线回补 {written} 行")
        return written > 0

    def _index_dates(self, now: datetime, errors: list[str]) -> set[date]:
        from app.services.daily_health import DailyIntegrityError

        try:
            df = self.repo.get_index_daily(
                "000001.SH",
                now.date() - timedelta(days=BAR_SYNC_DAYS),
                now.date(),
                columns=["date"],
            )
        except DailyIntegrityError as exc:
            errors.append(f"指数日线不可用: {exc}")
            return set()
        except Exception as exc:  # noqa: BLE001 — 日历退化到 ETF 日期集合
            errors.append(f"指数日线读取失败: {exc}")
            return set()
        if df.is_empty() or "date" not in df.columns:
            return set()
        return set(df["date"].to_list())

    # ------------------------------------------------------------------
    # 份额 (交易所官方, 带交易日)
    # ------------------------------------------------------------------

    def _update_shares(
        self,
        now: datetime,
        calendar: list[date],
        bar_dates: set[date],
        codes: list[dict],
        errors: list[str],
    ) -> int:
        """用交易所官方份额补齐缺口; 官方行自带交易日, 不按抓取时刻猜日期。"""
        shares = self.store.load_shares()
        # 旧 f84 行的日期是猜的 (整体错位一天), 不可信 — 清掉重建。
        if not shares.is_empty():
            shares = shares.filter(pl.col("source") != "f84")

        # 起点取各 code 最后份额日期的最小值, 保证每只标的的缺口都被补齐。
        start: date | None = None
        if not shares.is_empty():
            last = shares.group_by("code").agg(pl.col("trade_date").max())["trade_date"].to_list()
            start = min(last)
        days = [d for d in calendar if d <= now.date() and (start is None or d > start)][-60:]
        if not days:
            return 0

        official = sources.fetch_official_shares(
            days, {entry["code"]: entry["symbol"] for entry in codes}
        )
        market = {entry["code"]: ("sse" if entry["symbol"].endswith(".SH") else "szse") for entry in codes}
        prev_date: dict[str, date] = {}
        if not shares.is_empty():
            for row in shares.iter_rows(named=True):
                code, day = row["code"], row["trade_date"]
                if code not in prev_date or day > prev_date[code]:
                    prev_date[code] = day

        rows: list[dict] = []
        observed = now.isoformat()
        for day in days:
            index = calendar.index(day) if day in calendar else -1
            cal_prev = calendar[index - 1] if index > 0 else None
            for code, value in sorted(official.get(day, {}).items()):
                old = prev_date.get(code)
                if old is not None and old >= day:
                    continue
                rows.append(
                    {
                        "code": code,
                        "trade_date": day,
                        "shares": value,
                        "source": market.get(code, "official"),
                        "observed_at": observed,
                        "gap": old is not None and old != cal_prev,
                    }
                )
                prev_date[code] = day

        if not rows:
            return 0
        incoming = pl.DataFrame(rows).cast(SHARES_SCHEMA)
        merged = (
            pl.concat([shares, incoming]).unique(
                subset=["code", "trade_date"], keep="last", maintain_order=True
            )
            if not shares.is_empty()
            else incoming
        )
        self.store.save_shares(merged)
        return len(rows)

    # ------------------------------------------------------------------
    # 净值 (lsjz)
    # ------------------------------------------------------------------

    def _update_nav(self, now: datetime, codes: list[dict], errors: list[str]) -> int:
        nav = self.store.load_nav()
        existing: dict[str, set[date]] = {}
        if not nav.is_empty():
            grouped = nav.group_by("code").agg(pl.col("trade_date").unique().alias("days"))
            existing = {
                code: set(days)
                for code, days in zip(
                    grouped["code"].to_list(), grouped["days"].to_list(), strict=True
                )
            }

        meta = self.store.read_meta()
        checked: dict[str, str] = dict(meta.get("nav_checked") or {})
        today = now.date().isoformat()
        rows: list[dict] = []
        fetched_at = now.isoformat()
        for entry in codes:
            code = entry["code"]
            if checked.get(code) == today:
                continue
            try:
                # 历史不足才深拉 80 条; 日常只需补 1 条, 请求越少越不容易被东财断连
                known = existing.get(code, set())
                fetched = sources.fetch_nav(code, max_rows=80 if len(known) < 40 else 20)
            except Exception as exc:  # noqa: BLE001 — 单只失败只影响该只 B 层
                errors.append(f"{code} 净值获取失败: {exc}")
                continue
            if not fetched:
                errors.append(f"{code} 净值为空")
                continue
            checked[code] = today
            for day, value in fetched:
                # 首次导入只有份额没有净值, 必须回补早于最新日的历史, 否则窗口永远只有 20 天
                if day in known:
                    continue
                rows.append(
                    {
                        "code": code,
                        "trade_date": day,
                        "nav_unit": value,
                        "source": "eastmoney",
                        "fetched_at": fetched_at,
                    }
                )
            if self.nav_interval:
                time.sleep(self.nav_interval)

        if checked:
            self.store.update_meta(nav_checked=checked)
        if not rows:
            return 0
        incoming = pl.DataFrame(rows).cast(
            {
                "code": pl.Utf8,
                "trade_date": pl.Date,
                "nav_unit": pl.Float64,
                "source": pl.Utf8,
                "fetched_at": pl.Utf8,
            }
        )
        merged = (
            pl.concat([nav, incoming]).unique(
                subset=["code", "trade_date"], keep="last", maintain_order=True
            )
            if not nav.is_empty()
            else incoming
        )
        self.store.save_nav(merged)
        return len(rows)

    # ------------------------------------------------------------------
    # 派生
    # ------------------------------------------------------------------

    def _recompute(
        self,
        calendar: list[date],
        bars: dict[str, pl.DataFrame],
        codes: list[dict],
        now: datetime,
        *,
        include_today: bool,
    ) -> int:
        today = now.date()
        effective = [d for d in calendar if d < today or (include_today and d == today)]
        window_dates = effective[-60:]
        if not window_dates:
            return 0

        shares = self.store.load_shares()
        nav = self.store.load_nav()
        updated = now.isoformat()
        last_day = window_dates[-1]
        rows: list[dict] = []

        for entry in codes:
            code = entry["code"]
            share_rows = shares.filter(pl.col("code") == code).sort("trade_date")
            shares_map = dict(zip(share_rows["trade_date"].to_list(), share_rows["shares"].to_list(), strict=True))
            share_gap_map = dict(
                zip(share_rows["trade_date"].to_list(), share_rows["gap"].to_list(), strict=True)
            )
            share_prev: dict[date, date] = {}
            share_dates = sorted(shares_map)
            for i in range(1, len(share_dates)):
                share_prev[share_dates[i]] = share_dates[i - 1]

            nav_rows = nav.filter(pl.col("code") == code).sort("trade_date")
            nav_map = dict(zip(nav_rows["trade_date"].to_list(), nav_rows["nav_unit"].to_list(), strict=True))

            bar = bars.get(code)
            close_map: dict[date, float] = {}
            bar_map: dict[date, dict] = {}
            change_map: dict[date, float] = {}
            if bar is not None and not bar.is_empty():
                ordered = bar.sort("date").unique(subset=["date"], keep="last")
                prev_close = None
                for item in ordered.iter_rows(named=True):
                    day = item["date"]
                    close = item.get("close")
                    close_map[day] = close
                    bar_map[day] = item
                    if close is not None and prev_close not in (None, 0):
                        change_map[day] = close / prev_close - 1
                    if close is not None:
                        prev_close = close

            for day in window_dates:
                shares_t = shares_map.get(day)
                nav_t = nav_map.get(day)
                prev_date = share_prev.get(day)
                shares_prev = shares_map.get(prev_date) if prev_date else None
                share_change = None
                primary_flow = None
                quality = "missing"
                if shares_t is None:
                    quality = "share_pending" if day == last_day else "missing"
                elif prev_date is None or shares_prev is None:
                    quality = "no_baseline"
                else:
                    share_change = shares_t - shares_prev
                    if nav_t is None:
                        quality = "nav_pending"
                    else:
                        nav_prev = nav_map.get(prev_date)
                        rs = shares_t / shares_prev if shares_prev else None
                        rn = nav_t / nav_prev if nav_prev else None
                        if _is_split_merge(rs, rn):
                            primary_flow = 0.0
                            quality = "split_merge"
                        else:
                            primary_flow = share_change * nav_t
                            quality = "ok"

                price = bar_map.get(day) or {}
                rows.append(
                    {
                        "code": code,
                        "trade_date": day,
                        "open": price.get("open"),
                        "high": price.get("high"),
                        "low": price.get("low"),
                        "close": price.get("close"),
                        "volume": price.get("volume"),
                        "amount": price.get("amount"),
                        "change_pct": change_map.get(day),
                        "shares": shares_t,
                        "nav": nav_t,
                        "share_change": share_change,
                        "primary_flow": primary_flow,
                        "share_gap": bool(share_gap_map.get(day, False)),
                        "quality": quality,
                        "updated_at": updated,
                    }
                )

        if not rows:
            return 0
        self.store.save_daily(pl.DataFrame(rows).cast(DAILY_SCHEMA))
        return len(rows)

    def _update_estimate(self, now: datetime, codes: list[dict], bars: dict[str, pl.DataFrame]) -> None:
        """盘中/盘后只算一次二级估算; 任何取数失败都降级为状态位, 不影响主刷新。"""
        try:
            verdict = cached_verdict(now)
            is_td = verdict if verdict is not None else now.weekday() < 5
            session_state = "holiday" if not is_td else ("open" if in_continuous_session(now) else "closed")
            index_closes: list[float] = []
            try:
                idx = self.repo.get_index_daily(
                    "000300.SH",
                    now.date() - timedelta(days=BAR_SYNC_DAYS),
                    now.date(),
                    columns=["date", "close"],
                )
                if not idx.is_empty() and "close" in idx.columns:
                    index_closes = [float(v) for v in idx["close"].to_list() if v is not None]
            except Exception as exc:  # noqa: BLE001 — 指数日线缺失只影响方向
                logger.warning("wide-base: 估算用沪深300日线读取失败: %s", exc)
            history = self.store.load_series_history()
            ctx = estimate.build_context(
                now=now,
                session_state=session_state,
                bars=bars,
                history=history,
                index_closes=index_closes,
            )
            result = estimate.compute(ctx)
            result["categories"] = estimate.compute_categories(
                now=now,
                session_state=session_state,
                bars=bars,
                history=history,
                index_closes=index_closes,
                cat_by_code={
                    entry["code"]: entry.get("category") or category_of(entry["code"])
                    for entry in codes
                },
            )
            self._last_estimate = result
        except Exception as exc:  # noqa: BLE001 — 估算永不阻断份额/净值主流程
            logger.warning("wide-base: 当日估算失败: %s", exc)
            self._last_estimate = {"status": "error", "as_of": now.isoformat(), "value": None}

    # ------------------------------------------------------------------
    # 只读快照
    # ------------------------------------------------------------------

    def snapshot(self) -> dict:
        now = cn_now()
        meta = self.store.read_meta()
        daily = self.store.load_daily()
        shares = self.store.load_shares()
        nav = self.store.load_nav()
        codes = meta.get("codes") or [
            {"code": code, "symbol": "", "name": code, "category": category_of(code)}
            for code in ALL_CODES
        ]

        calendar_days = _parse_days(meta.get("trading_days"))
        calendar_latest = calendar_days[-1] if calendar_days else None
        latest_date = daily["trade_date"].max() if not daily.is_empty() else None

        etfs = []
        for entry in codes:
            code = entry["code"]
            own = (
                daily.filter(pl.col("code") == code).sort("trade_date")
                if not daily.is_empty()
                else daily
            )
            own_rows = {row["trade_date"]: row for row in own.iter_rows(named=True)}
            latest_row = own_rows[max(own_rows)] if own_rows else None
            share_row = _last_row(shares, code)
            nav_row = _last_row(nav, code)
            windows = {
                str(n): _window_value(own_rows, window_dates(calendar_days, n)) for n in WINDOWS
            }
            etfs.append(
                {
                    "code": code,
                    "symbol": entry.get("symbol") or "",
                    "name": entry.get("name") or code,
                    "category": entry.get("category") or category_of(code),
                    "close": latest_row.get("close") if latest_row else None,
                    "change_pct": latest_row.get("change_pct") if latest_row else None,
                    "amount": latest_row.get("amount") if latest_row else None,
                    "shares": share_row.get("shares") if share_row else None,
                    "share_date": _iso(share_row.get("trade_date")) if share_row else None,
                    "share_gap": bool(share_row.get("gap")) if share_row else False,
                    "share_change": latest_row.get("share_change") if latest_row else None,
                    "nav": nav_row.get("nav_unit") if nav_row else None,
                    "nav_date": _iso(nav_row.get("trade_date")) if nav_row else None,
                    "primary_flow": latest_row.get("primary_flow") if latest_row else None,
                    "quality": latest_row.get("quality") if latest_row else "missing",
                    "windows": windows,
                }
            )

        categories = _build_categories(etfs)
        totals = {
            str(n): _aggregate_window([etf["windows"][str(n)] for etf in etfs])
            for n in WINDOWS
        }
        # KPI / 图表序列: 上游导入的长历史 + 份额×净值自算的近期值, 不受 daily.parquet 仅存 60 天限制
        series = _build_flow_series(
            calendar_days, shares, nav, codes, self.store.load_series_history()
        )
        # 上一日 = 当前日之前最近一个有实际买卖额的交易日 (披露滞后时不取空值日)
        previous_idx = next(
            (i for i in range(len(series["total"]) - 2, -1, -1) if series["total"][i] is not None),
            None,
        )
        kpi = {
            "current": _series_point(series, len(series["total"]) - 1),
            "previous": _series_point(series, previous_idx),
            "windows": {str(n): _window_total(series["total"], n) for n in KPI_WINDOWS},
        }
        quality = {"ok": 0, "pending": 0, "missing": 0, "split_merge": 0}
        for etf in etfs:
            mark = etf["quality"]
            if mark == "ok":
                quality["ok"] += 1
            elif mark in {"share_pending", "nav_pending"}:
                quality["pending"] += 1
            elif mark == "split_merge":
                quality["split_merge"] += 1
            else:
                quality["missing"] += 1

        verdict = cached_verdict(now)
        is_td = verdict if verdict is not None else now.weekday() < 5
        session_state = "holiday" if not is_td else ("open" if in_continuous_session(now) else "closed")

        bootstrapped_at = meta.get("bootstrapped_at")
        return {
            "as_of": now.isoformat(),
            "today": now.date().isoformat(),
            "latest_date": _iso(latest_date),
            "session": {"state": session_state, "is_trading_day": is_td},
            "upstream": {
                "state": "ready" if bootstrapped_at else "uninitialized",
                "bootstrapped_at": bootstrapped_at,
            },
            "calendar": {
                "state": "ready" if calendar_days else "empty",
                "latest": _iso(calendar_latest),
                "days": len(calendar_days),
            },
            "categories": categories,
            "etfs": etfs,
            "windows": totals,
            "kpi": kpi,
            "series": series,
            "quality": quality,
            "estimate": self._last_estimate or {"status": "not_implemented"},
            "refresh_state": {
                "last_at": meta.get("last_refresh_at"),
                "last_result": meta.get("last_refresh_result"),
                "running": self.running,
                "schedule": meta.get("schedule") or {},
            },
        }


# ----------------------------------------------------------------------
# 快照辅助
# ----------------------------------------------------------------------


def _parse_days(values) -> list[date]:
    if not isinstance(values, list):
        return []
    out = []
    for value in values:
        try:
            out.append(date.fromisoformat(str(value)))
        except ValueError:
            continue
    return sorted(out)


def _iso(value) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _latest_by_code(df: pl.DataFrame, column: str) -> dict:
    if df.is_empty():
        return {}
    grouped = df.group_by("code").agg(pl.col(column).max())
    return dict(zip(grouped["code"].to_list(), grouped[column].to_list(), strict=True))


def _last_row(df: pl.DataFrame, code: str) -> dict | None:
    if df.is_empty():
        return None
    sub = df.filter(pl.col("code") == code).sort("trade_date")
    if sub.is_empty():
        return None
    return sub.tail(1).to_dicts()[0]


def window_dates(calendar: list[date], size: int) -> list[date]:
    return calendar[-size:] if calendar else []


def _window_value(rows: dict[date, dict], days: list[date]) -> dict:
    values = [
        rows[day]["primary_flow"]
        for day in days
        if day in rows and rows[day].get("primary_flow") is not None
    ]
    return {
        "value": sum(values) if values else None,
        "covered": len(values),
        "total": len(days),
    }


def _aggregate_window(windows: list[dict]) -> dict:
    present = [w for w in windows if w.get("value") is not None]
    return {
        "value": sum(w["value"] for w in present) if present else None,
        "covered": len(present),
        "total": len(windows),
    }


def _window_total(total: list[float | None], size: int) -> dict:
    values = total[-size:]
    present = [v for v in values if v is not None]
    return {
        "value": sum(present) if present else None,
        "covered": len(present),
        "total": size,
    }


def _series_point(series: dict, index: int | None) -> dict:
    dates, total = series["dates"], series["total"]
    in_range = index is not None and 0 <= index < len(dates)
    value = total[index] if in_range else None
    return {
        "date": dates[index] if in_range else None,
        "value": value,
        "covered": 1 if value is not None else 0,
        "total": 1,
    }


def _build_flow_series(
    calendar: list[date],
    shares: pl.DataFrame,
    nav: pl.DataFrame,
    codes: list[dict],
    history: dict | None = None,
) -> dict:
    """逐日净申购 / 持仓市值序列, 口径同上游 refresh.py:
    flow = (份额_t - 份额_prev) × 净值_t (必须同日有净值, 缺失留 None);
    holdings = Σ 份额_t × 最近已知净值 (净值缺失向前填充)。
    金额单位 = 元; 上游导入的长历史覆盖早期, 近期仍用份额+净值自算。
    """
    share_dates = set(shares["trade_date"].to_list()) if not shares.is_empty() else set()
    dates = sorted(set(calendar) | share_dates)
    if not dates:
        return {"dates": [], "total": [], "holdings": [], "categories": {}}

    shares_by_code: dict[str, dict[date, float]] = {}
    nav_by_code: dict[str, dict[date, float]] = {}
    if not shares.is_empty():
        for row in shares.iter_rows(named=True):
            shares_by_code.setdefault(row["code"], {})[row["trade_date"]] = row["shares"]
    if not nav.is_empty():
        for row in nav.iter_rows(named=True):
            nav_by_code.setdefault(row["code"], {})[row["trade_date"]] = row["nav_unit"]
    cat_by_code = {
        entry["code"]: entry.get("category") or category_of(entry["code"]) for entry in codes
    }

    flow_by_code: dict[str, dict[date, float | None]] = {}
    hold_by_code: dict[str, dict[date, float]] = {}
    for code, share_map in shares_by_code.items():
        nav_map = nav_by_code.get(code, {})
        flows: dict[date, float | None] = {}
        holds: dict[date, float] = {}
        prev_share_day: date | None = None
        last_nav: float | None = None
        for day in dates:
            shares_t = share_map.get(day)
            nav_t = nav_map.get(day)
            flow = None
            if shares_t is not None and prev_share_day is not None and nav_t is not None:
                shares_prev = share_map.get(prev_share_day)
                nav_prev = nav_map.get(prev_share_day)
                if shares_prev:
                    rn = nav_t / nav_prev if nav_prev else None
                    if _is_split_merge(shares_t / shares_prev, rn):
                        flow = 0.0
                    else:
                        flow = (shares_t - shares_prev) * nav_t
            flows[day] = flow
            if shares_t is not None:
                prev_share_day = day
            if nav_t is not None:
                last_nav = nav_t
            if shares_t is not None and last_nav is not None:
                holds[day] = shares_t * last_nav
        flow_by_code[code] = flows
        hold_by_code[code] = holds

    total: list[float | None] = []
    holdings: list[float | None] = []
    for day in dates:
        day_flows = [flow_by_code[c][day] for c in flow_by_code if flow_by_code[c][day] is not None]
        day_holds = [hold_by_code[c][day] for c in hold_by_code if day in hold_by_code[c]]
        total.append(sum(day_flows) if day_flows else None)
        holdings.append(sum(day_holds) if day_holds else None)

    categories: dict[str, list[float | None]] = {}
    for cat in sorted(set(cat_by_code.values())):
        members = [c for c in flow_by_code if cat_by_code.get(c) == cat]
        col: list[float | None] = []
        for day in dates:
            vals = [flow_by_code[c][day] for c in members if flow_by_code[c][day] is not None]
            col.append(sum(vals) if vals else None)
        categories[cat] = col

    if history:
        iso_dates = [_iso(d) for d in dates]
        pos = {d: i for i, d in enumerate(history.get("dates") or [])}
        h_total = history.get("total") or []
        h_hold = history.get("holdings") or []
        for i, day in enumerate(iso_dates):
            j = pos.get(day)
            if j is None:
                continue
            if j < len(h_total):
                total[i] = h_total[j]
            if j < len(h_hold):
                holdings[i] = h_hold[j]
        for cat, vals in (history.get("categories") or {}).items():
            col = categories.setdefault(cat, [None] * len(dates))
            for i, day in enumerate(iso_dates):
                j = pos.get(day)
                if j is not None and j < len(vals):
                    col[i] = vals[j]

    return {
        "dates": [_iso(d) for d in dates],
        "total": total,
        "holdings": holdings,
        "categories": categories,
    }


def _build_categories(etfs: list[dict]) -> list[dict]:
    order = [*CATEGORIES, UNKNOWN_CATEGORY]
    out = []
    for name in order:
        members = [etf for etf in etfs if etf["category"] == name]
        if not members:
            continue
        changes = [etf["change_pct"] for etf in members if etf["change_pct"] is not None]
        latest_values = [etf["primary_flow"] for etf in members if etf["primary_flow"] is not None]
        out.append(
            {
                "name": name,
                "codes": len(members),
                "primary_flow": sum(latest_values) if latest_values else None,
                "valid": len(latest_values),
                "pending": sum(
                    1 for etf in members if etf["quality"] in {"share_pending", "nav_pending"}
                ),
                "median_change_pct": statistics.median(changes) if changes else None,
                "windows": {
                    str(n): _aggregate_window([etf["windows"][str(n)] for etf in members])
                    for n in WINDOWS
                },
            }
        )
    return out


_SERVICE: WideBaseService | None = None


def set_service(service: WideBaseService) -> WideBaseService:
    global _SERVICE
    _SERVICE = service
    return service


def get_service(repo) -> WideBaseService:
    global _SERVICE
    if _SERVICE is None:
        from app.config import settings

        _SERVICE = WideBaseService(settings.data_dir, repo)
    return _SERVICE
