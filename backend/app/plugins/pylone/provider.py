"""pylone 本地行情服务内置数据源 provider。

方法签名对齐 custom.GenericHTTPProvider(service 分流点按这套签名调用),
注入 custom loader 注册表后各 service 无需改动即可路由到本 provider。

声明 `daily` / `minute` / `timeshare` / `realtime` / `depth5`: klines / tlines /
quotes 都支持逗号批量 code, 全市场一轮 = 几十个请求(约 10s)。声明 `minute` 但
**不声明** `full_minute`: 上游 1 分钟是逐票读取(无全市场端点), 顶不住
minute_refresh 的全市场修复轮; 盘中分时按可见标的走 `/api/kline/minute-batch`
按需拉取。没有除权因子, `adj_factor` 回退 TickFlow。

`timeshare` = 最近交易日分时(tlines): 每交易日一根/分钟, 时间只有 HH:MM(无日期,
交易日由 /api/tradingdates 给出); 列数随上游源而变 —— 3 列 [时间, 点位, 涨跌幅]
(财联社指数/股票)、5 列 [时间, 点位, 成交量(股), 成交额(元), 均价] (逐笔回退),
4 列 [时间, 点位, 成交量, 成交额] 也兼容。3 列第三位是涨跌幅, 不是成交量;
缺量额/均价就留 null, 不合成。只覆盖最近交易日(无日期参数), 价格是原始价,
所以只走独立分区 `kline_timeshare`, 不混入分钟K。

口径(CONTRIBUTING §3.1, 均按实测 amount÷volume 反算, 不可凭字段名推断):
  - 日K数组列序是 [date, open, close, high, low, volume, amount, ...], 不是 OHLC;
  - pylone 设计上把成交量存成股数(上游源给的“手”在入库前 ×100 归一),
    股票/ETF/LOF 一律如此; 本项目日K契约为手 → 统一 /100, 不按资产类型分支;
  - 上游已知数据缺陷: 2025-12-24 起的股票日K、sh688588 与少量 2005 年前
    历史被存成股数×100(100 倍偏大); 插件不补偿这类坏行, 按设计口径换算,
    坏行需在 pylone 侧修复;
  - 快照 volume 与买卖五档量都是股 → 手 /100; 指数快照无此口径, 透传;
  - amount 单位元, 与内部一致, 直接透传;
  - 快照 change/turnover/amplitude 已是小数制(0.0281 = +2.81%), 与内部
    change_pct/turnover_rate/amplitude 入口契约一致, 直接透传;
  - fqt=0 锁定原始价, 前复权由 indicators.pipeline 用本地因子计算。
  - 分钟K数组列序是 [time, open, close, high, low, volume, amount], 同样不是
    OHLC 顺序; time 是 "YYYY-MM-DD HH:MM" 北京墙钟, volume 同为股 → 手;
    上游没有按日期区间的分钟接口, `length` 只取尾部根数, 当前 1 分钟实际约
    2 个交易日(≈320 根) → 类属性 `minute_history_days = 2` 供前端收窄档位。
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dt_time

import polars as pl

from app.data_providers.normalizer import normalize_daily
from app.market_time import CN_TZ, cn_now
from app.plugins.pylone.client import PyloneClient, PyloneError, base_url
from app.services.index_const import CORE_INDEX_SYMBOLS

logger = logging.getLogger(__name__)

_DATASETS = ("daily", "minute", "timeshare", "realtime", "depth5")
# K线/实时快照单请求批大小; 也决定首次同步每个日期分区留下的 part 文件数,
# 下一次同步会合并成单个 part.parquet。
# 实时不放大批: stockrt 一次 quotes 调用按上游 60 只并发分组, 600 只/批 = 10 组,
# 实测在本机 pylone 上稳定 30s 超时(100 只/批 = 2 组, 正常约 0.2s), 单批失败面
# 也大 6 倍。100 是这台服务上唯一验证过的批大小。
_BATCH = 100
# 1 分钟只取尾部根数(上游无日期区间参数); 实测最多约 320 根/2 个交易日,
# 1000 是"上游将来加深历史也不用改插件"的余量。
_MINUTE_LENGTH = 1000

_MINUTE_SCHEMA = {
    "symbol": pl.String, "datetime": pl.Datetime("us"),
    "open": pl.Float64, "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
    "volume": pl.Float64, "amount": pl.Float64,
}

# 分时不伪造 OHLC (一分时价一行), 均价由上游给出 (指数成交额是点位×量伪值, 禁止合成)
_TIMESHARE_SCHEMA = {
    "symbol": pl.String, "datetime": pl.Datetime("us"),
    "close": pl.Float64, "volume": pl.Float64, "amount": pl.Float64, "avg_price": pl.Float64,
}

# 内部符号 600519.SH <-> pylone sh600519
_PREFIX = {"SH": "sh", "SZ": "sz", "BJ": "bj"}
_EXCHANGE = {v: k for k, v in _PREFIX.items()}
# 实时快照覆盖的资产类型(指数由 get_realtime_indices 单独补拉)
_QUOTE_KINDS = {"ABStock", "BJStock", "ETF", "LOF", "stock"}
# ETF/LOF 快照受 realtime_pull_etf 偏好控制(与 tickflow 的 CN_ETF universe 同义);
# 关闭时整池少约 16 个批次, 也避开上游 SH ETF 批次的 500/超时
_ETF_KINDS = {"ETF", "LOF"}


def _pull_etf() -> bool:
    """是否拉取 ETF/LOF 快照 (偏好默认关)。"""
    from app.services import preferences

    return preferences.get_realtime_pull_etf()


def _pylone_code(symbol: str) -> str:
    code, _, exchange = symbol.partition(".")
    prefix = _PREFIX.get(exchange.upper())
    return f"{prefix}{code}" if prefix else symbol


def _panel_symbol(code: str) -> str | None:
    """pylone sh600519 → 内部 600519.SH; 未知前缀返回 None。"""
    code = str(code)
    exchange = _EXCHANGE.get(code[:2])
    return f"{code[2:]}.{exchange}" if exchange else None


def _bar_row(symbol: str, bar: list) -> dict | None:
    """位置数组 → 内部日K行。列序见模块 docstring; volume 股 → 手。"""
    if len(bar) < 7:
        return None
    try:
        trade_date = date.fromisoformat(str(bar[0]))
    except ValueError:
        return None
    volume = None
    if bar[5] is not None:
        try:
            volume = math.floor(float(bar[5]) / 100.0)
        except (TypeError, ValueError):
            return None
    return {
        "symbol": symbol,
        "date": trade_date,
        "open": bar[1],
        "high": bar[3],
        "low": bar[4],
        "close": bar[2],
        "volume": volume,
        "amount": bar[6],
    }


def _beijing_naive(value: datetime | None) -> datetime | None:
    """取数窗口可能带时区(cn_now/fetch_minute_single), 上游与契约都是北京墙钟 naive。"""
    if value is not None and value.tzinfo is not None:
        return value.astimezone(CN_TZ).replace(tzinfo=None)
    return value


def _minute_row(
    symbol: str, bar: list, start_dt: datetime | None, end_dt: datetime | None,
) -> dict | None:
    """位置数组 → 内部分钟行。列序见模块 docstring; volume 股 → 手, amount 元。"""
    if len(bar) < 7:
        return None
    try:
        stamp = datetime.fromisoformat(str(bar[0]))
    except ValueError:
        return None
    if start_dt is not None and stamp < start_dt:
        return None
    if end_dt is not None and stamp > end_dt:
        return None
    volume = _to_float(bar[5])
    return {
        "symbol": symbol,
        "datetime": stamp,
        "open": _to_float(bar[1]),
        "high": _to_float(bar[3]),
        "low": _to_float(bar[4]),
        "close": _to_float(bar[2]),
        "volume": math.floor(volume / 100.0) if volume is not None else None,
        "amount": _to_float(bar[6]),
    }


def _timeshare_day(client: PyloneClient) -> date:
    """HH:MM 行的归属交易日: pylone 最近交易日; 盘前上游仍回上一交易日。"""
    now = cn_now()
    try:
        days = client.trading_dates(2)
    except PyloneError:
        return now.date()
    if not days:
        return now.date()
    if now.time() < dt_time(9, 30) and len(days) > 1:
        days = days[:-1]  # 盘前/集合竞价: 今天还没生成分时, 上游回的是上一交易日
    try:
        return date.fromisoformat(days[-1])
    except ValueError:
        return now.date()


def _core_avg_prices(client: PyloneClient, symbols: list[str]) -> dict[str, float]:
    """核心指数均价补正: 中证全指均价 × 本指数昨收 / 中证全指昨收。

    3 列分时没有均价; 中证全指快照带真实均价, 按昨收比缩放对齐东财 f58 口径。
    快照失败或缺字段时不补, 保留 null 让上层回落分钟K均价。
    """
    core = [s for s in symbols if s in CORE_INDEX_SYMBOLS]
    if not core:
        return {}
    base_code = _pylone_code("000985.SH")
    codes = [*dict.fromkeys(_pylone_code(s) for s in core), base_code]
    try:
        quotes = client.quotes(codes)
    except PyloneError as e:
        logger.warning("pylone 核心指数均价补正失败: %s", e)
        return {}
    base = quotes.get(base_code) or {}
    base_avg, base_prev = _to_float(base.get("avg_price")), _to_float(base.get("lclose"))
    if not base_avg or not base_prev:
        return {}
    out: dict[str, float] = {}
    for symbol in core:
        prev = _to_float((quotes.get(_pylone_code(symbol)) or {}).get("lclose"))
        if prev:
            out[symbol] = base_avg * prev / base_prev
    return out


def _timeshare_row(symbol: str, bar: list, day: date) -> dict | None:
    """分时位置数组 → 内部行。列数见模块 docstring; volume 股 → 手, amount 元。

    分时价即该分钟点位(无 OHLC); 3 列第三位是涨跌幅, 绝不能当成交量入库。
    指数 amount 是「点位×成交量」伪值, 任何 amount/volume 合成均价都是错的。
    """
    if len(bar) < 3:
        return None
    text = str(bar[0])
    try:
        if len(text) == 5:  # HH:MM → 补上游归属交易日
            hour, minute = (int(part) for part in text.split(":"))
            stamp = datetime.combine(day, dt_time(hour, minute))
        else:  # 兼容旧上游 "YYYY-MM-DD HH:MM"
            stamp = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    volume = _to_float(bar[2]) if len(bar) > 3 else None
    return {
        "symbol": symbol,
        "datetime": stamp,
        "close": _to_float(bar[1]),
        "volume": math.floor(volume / 100.0) if volume is not None else None,
        "amount": _to_float(bar[3]) if len(bar) > 4 else None,
        "avg_price": _to_float(bar[4]) if len(bar) > 4 else None,
    }


def _quote_ms(row: dict) -> int | None:
    """快照 date+time 是北京墙钟 → epoch ms。缺失/解析失败返回 None。"""
    try:
        stamp = datetime.fromisoformat(f"{row.get('date')} {row.get('time')}")
    except (TypeError, ValueError):
        return None
    return int(stamp.replace(tzinfo=CN_TZ).timestamp() * 1000)


def _to_float(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _map_quote(symbol: str, row: dict, fetched_ms: int, *, volume_to_hand: bool) -> dict | None:
    """快照行 → 内部 realtime record。volume_to_hand=False 用于指数(无量口径)。"""
    last = _to_float(row.get("price"))
    if last is None:
        return None
    volume = _to_float(row.get("volume"))
    return {
        "symbol": symbol,
        "name": row.get("name"),
        "last_price": last,
        "prev_close": _to_float(row.get("lclose")),
        "open": _to_float(row.get("open")),
        "high": _to_float(row.get("high")),
        "low": _to_float(row.get("low")),
        "volume": math.floor(volume / 100.0) if (volume is not None and volume_to_hand) else volume,
        "amount": _to_float(row.get("amount")),
        "change_pct": _to_float(row.get("change")),
        "change_amount": _to_float(row.get("change_px")),
        "amplitude": _to_float(row.get("amplitude")),
        "turnover_rate": _to_float(row.get("turnover")),
        "timestamp": _quote_ms(row) or fetched_ms,
        "session": None,
    }


def _depth_entry(row: dict, fallback_ms: int) -> dict | None:
    """快照买卖五档 → 标准盘口字典。数量股 → 手; 无有效盘口(指数/停牌)返回 None。"""
    bid_prices = [_to_float(row.get(f"bid{i}")) or 0.0 for i in range(1, 6)]
    ask_prices = [_to_float(row.get(f"ask{i}")) or 0.0 for i in range(1, 6)]
    if not any(bid_prices) and not any(ask_prices):
        return None
    return {
        "bid_prices": bid_prices,
        "bid_volumes": [math.floor(_to_float(row.get(f"bid{i}_volume")) or 0.0) // 100 for i in range(1, 6)],
        "ask_prices": ask_prices,
        "ask_volumes": [math.floor(_to_float(row.get(f"ask{i}_volume")) or 0.0) // 100 for i in range(1, 6)],
        "timestamp": _quote_ms(row) or fallback_ms,
    }


def availability() -> tuple[bool, str]:
    client = PyloneClient()
    try:
        client.trading_dates(1)
        return True, "ok"
    except PyloneError as e:
        return False, f"pylone 服务不可用 ({base_url()}): {e}"
    finally:
        client.close()


@dataclass
class _PyloneConfig:
    """轻量 config shim, 让 custom loader 的 provider_has_dataset 能识别本 provider。"""

    name: str = "pylone"
    display_name: str = "pylone"
    datasets: dict = field(default_factory=lambda: dict.fromkeys(_DATASETS))
    path: None = None
    builtin: bool = True


class PyloneProvider:
    """pylone 本地行情服务: 日K + 1 分钟K + 全市场实时快照 + 五档盘口, 均走批量端点。"""

    name = "pylone"
    builtin = True
    # 1 分钟实际深度约 2 个交易日(上游只保留尾部根数, 无历史日期参数);
    # 前端分时档位据此收窄, 避免默认 20 日拉不到数据。
    minute_history_days = 2

    def __init__(self) -> None:
        self.config = _PyloneConfig()
        self._client: PyloneClient | None = None
        self._active_codes: list[str] = []  # 实时快照标的池
        self._active_kinds: dict[str, str] = {}  # code → typekind, 按偏好裁剪用

    def close(self) -> None:  # loader.load_all 重建注册表时会对每个 provider 调 close
        if self._client is not None:
            self._client.close()
            self._client = None
        self._active_codes.clear()

    def _get_client(self) -> PyloneClient:
        if self._client is None:
            self._client = PyloneClient()
        return self._client

    def _load_active_codes(self) -> None:
        """实时标的池 = allstockinfo 中未退市的股票/ETF/LOF; 失败时本轮无数据。"""
        if self._active_codes:
            return
        try:
            rows = self._get_client().stock_info()
        except PyloneError as e:
            logger.warning("pylone 标的信息拉取失败: %s", e)
            return
        eligible = [
            r for r in rows
            if r.get("code") and not r.get("quit_date") and str(r.get("typekind")) in _QUOTE_KINDS
        ]
        self._active_codes = [str(r.get("code")) for r in eligible]
        self._active_kinds = {str(r.get("code")): str(r.get("typekind")) for r in eligible}

    def get_daily(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: str = "stock",
        on_chunk_done: Callable[[int, int], None] | None = None,
    ) -> pl.DataFrame:
        chunks = [
            df
            for df in self.iter_daily(
                symbols,
                start_time=start_time,
                end_time=end_time,
                asset_type=asset_type,
                on_chunk_done=on_chunk_done,
            )
            if not df.is_empty()
        ]
        return pl.concat(chunks, how="diagonal_relaxed") if chunks else pl.DataFrame()

    def iter_daily(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: str = "stock",  # pylone 同一端点覆盖股票/ETF/指数, 不做区分
        on_chunk_done: Callable[[int, int], None] | None = None,
    ) -> Iterator[pl.DataFrame]:
        """分批产出日K, 供历史同步逐批落盘, 避免全市场结果累积在内存。"""
        if not symbols:
            return
        end_dt = end_time or datetime.now()
        start_dt = start_time or (end_dt - timedelta(days=365))
        start_d, end_d = start_dt.date(), end_dt.date()
        total = (len(symbols) + _BATCH - 1) // _BATCH

        for index in range(0, len(symbols), _BATCH):
            batch = symbols[index:index + _BATCH]
            code_map = {_pylone_code(s): s for s in batch}
            try:
                data = self._get_client().klines(list(code_map), start=start_d.isoformat())
            except PyloneError as e:
                logger.warning("pylone 日K批次失败(第 %d 批): %s", index // _BATCH + 1, e)
                continue
            rows: list[dict] = []
            for code, bars in data.items():
                symbol = code_map.get(code)
                if symbol is None:
                    continue
                for bar in bars:
                    row = _bar_row(symbol, bar)
                    if row is not None and start_d <= row["date"] <= end_d:
                        rows.append(row)
            df = normalize_daily(rows, source=self.name)
            if on_chunk_done:
                on_chunk_done(index // _BATCH + 1, total)
            if not df.is_empty():
                yield df

    def get_minute(
        self,
        symbols: list[str],
        start_time: datetime | None,
        end_time: datetime | None,
        asset_type: str = "stock",  # 上游同一端点覆盖股票/ETF/指数
        freq: str = "1m",
        on_chunk_done: Callable[[int, int], None] | None = None,
    ) -> pl.DataFrame:
        """1 分钟K → 内部契约(symbol/datetime 北京墙钟 naive/ohlcv/volume 手/amount 元)。

        按 100 只批量取尾部根数, 再按窗口过滤(上游没有日期区间参数)。只有 1m 档位;
        上游实际只留约 2 个交易日, 更早窗口返回空而不报错。
        """
        if not symbols or freq != "1m":
            if on_chunk_done:
                on_chunk_done(0, 0)
            return pl.DataFrame(schema=_MINUTE_SCHEMA)
        start_dt = _beijing_naive(start_time)
        end_dt = _beijing_naive(end_time)
        total = (len(symbols) + _BATCH - 1) // _BATCH
        frames: list[pl.DataFrame] = []
        for index in range(0, len(symbols), _BATCH):
            batch = symbols[index:index + _BATCH]
            code_map = {_pylone_code(s): s for s in batch}
            try:
                data = self._get_client().klines(
                    list(code_map), kltype=1, length=_MINUTE_LENGTH,
                )
            except PyloneError as e:
                logger.warning("pylone 分钟K批次失败(第 %d 批): %s", index // _BATCH + 1, e)
                data = {}
            rows = [
                row
                for code, bars in data.items()
                for bar in bars
                if (symbol := code_map.get(code)) is not None
                if (row := _minute_row(symbol, bar, start_dt, end_dt)) is not None
            ]
            if on_chunk_done:
                on_chunk_done(index // _BATCH + 1, total)
            if rows:
                frames.append(pl.DataFrame(rows, schema=_MINUTE_SCHEMA))
        return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame(schema=_MINUTE_SCHEMA)

    def get_timeshare(
        self,
        symbols: list[str],
        asset_type: str = "stock",  # 上游同一端点覆盖股票/ETF/指数/北证
    ) -> pl.DataFrame:
        """最近交易日分时 → 内部契约(symbol/datetime 北京墙钟 naive/close/volume 手/amount/avg_price)。

        按 100 只批量; 上游时间只有 HH:MM, 交易日由 /api/tradingdates 判定。
        任一批失败跳过该批(不跨源补数据), 全部失败返回空帧。
        """
        if not symbols:
            return pl.DataFrame(schema=_TIMESHARE_SCHEMA)
        client = self._get_client()
        day = _timeshare_day(client)
        core_avg = _core_avg_prices(client, symbols)
        total = (len(symbols) + _BATCH - 1) // _BATCH
        frames: list[pl.DataFrame] = []
        for index in range(0, len(symbols), _BATCH):
            batch = symbols[index:index + _BATCH]
            # 按请求的 code 回填 symbol: 响应 key 是上游回显的原样字符串,
            # 靠前缀反推不如直接查本地映射可靠(无数据的 code 会被上游省略)。
            code_map = {_pylone_code(s): s for s in batch}
            try:
                data = client.tlines(list(code_map))
            except PyloneError as e:
                logger.warning("pylone 分时批次失败(第 %d 批): %s", index // _BATCH + 1, e)
                continue
            rows = []
            for code, bars in data.items():
                symbol = code_map.get(code)
                if symbol is None:
                    continue
                for bar in bars:
                    row = _timeshare_row(symbol, bar, day)
                    if row is not None and row["avg_price"] is None:
                        row["avg_price"] = core_avg.get(symbol)
                    if row is not None:
                        rows.append(row)
            if rows:
                frames.append(pl.DataFrame(rows, schema=_TIMESHARE_SCHEMA))
        if not frames:
            return pl.DataFrame(schema=_TIMESHARE_SCHEMA)
        logger.info("pylone 分时拉取完成: %d 只 / %d 请求", len(symbols), total)
        return pl.concat(frames, how="diagonal_relaxed")

    def get_realtime(self) -> list[dict]:
        """全市场实时快照 → 内部 realtime records。失败软返回空列表(不阻断轮询)。

        ETF/LOF 仅在 realtime_pull_etf 开启时拉取, 与 tickflow 的 universe 口径一致。
        """
        self._load_active_codes()
        if not self._active_codes:
            logger.warning("pylone 实时标的池为空(标的信息拉取失败?)")
            return []
        codes = self._active_codes
        if not _pull_etf():
            codes = [c for c in codes if self._active_kinds.get(c) not in _ETF_KINDS]
        fetched_ms = int(time.time() * 1000)
        records: list[dict] = []
        for index in range(0, len(codes), _BATCH):
            batch = codes[index:index + _BATCH]
            try:
                data = self._get_client().quotes(batch)
            except PyloneError as e:
                logger.warning("pylone 实时行情批次失败(第 %d 批): %s", index // _BATCH + 1, e)
                continue
            for code, row in data.items():
                symbol = _panel_symbol(code)
                rec = _map_quote(symbol, row, fetched_ms, volume_to_hand=True) if symbol else None
                if rec is not None:
                    records.append(rec)
        logger.info("pylone 实时行情拉取完成: %d 条", len(records))
        return records

    def get_realtime_indices(self, symbols: list[str]) -> list[dict] | None:
        """指数实时快照 → 内部 realtime record。失败返回 None 保留上轮指数缓存。"""
        codes = list(dict.fromkeys(_pylone_code(s) for s in symbols if s))
        if not codes:
            return []
        fetched_ms = int(time.time() * 1000)
        records: list[dict] = []
        try:
            for index in range(0, len(codes), _BATCH):
                data = self._get_client().quotes(codes[index:index + _BATCH])
                for code, row in data.items():
                    symbol = _panel_symbol(code)
                    rec = _map_quote(symbol, row, fetched_ms, volume_to_hand=False) if symbol else None
                    if rec is not None:
                        records.append(rec)
        except PyloneError as e:
            logger.warning("pylone 指数行情拉取失败: %s", e)
            return None
        logger.info("pylone 指数行情拉取完成: %d 条(请求 %d 只)", len(records), len(codes))
        return records

    def get_realtime_symbols(self, symbols: list[str], *, asset_type: str = "stock") -> list[dict] | None:
        """按需补拉指定标的快照(自选/监控 demand 缺的标的, 如关闭全量 ETF 后的自选 ETF)。

        与 tdxquant 同签名; 任一批失败返回已拿到的部分, 全失败返回 None 让调用方保留旧数据。
        """
        codes = list(dict.fromkeys(_pylone_code(s) for s in symbols if s))
        if not codes:
            return []
        fetched_ms = int(time.time() * 1000)
        records: list[dict] = []
        for index in range(0, len(codes), _BATCH):
            try:
                data = self._get_client().quotes(codes[index:index + _BATCH])
            except PyloneError as e:
                logger.warning("pylone 按需行情补拉失败: %s", e)
                return records or None
            for code, row in data.items():
                symbol = _panel_symbol(code)
                rec = _map_quote(symbol, row, fetched_ms, volume_to_hand=True) if symbol else None
                if rec is not None:
                    records.append(rec)
        return records

    # ---- 设置页试拉 ----
    def test_dataset(self, dataset: str, symbols: list[str] | None = None) -> dict:
        syms = (symbols or [])[:3] or ["600519.SH"]
        if dataset in ("daily", "minute", "timeshare"):
            df = (
                self.get_daily(syms, datetime.now() - timedelta(days=30), datetime.now())
                if dataset == "daily"
                else self.get_minute(syms, None, None, asset_type="stock", freq="1m")
                if dataset == "minute"
                else self.get_timeshare(syms)
            )
            preview = df.head(5).to_dicts()
            for row in preview:  # date/datetime → ISO 字符串, 保证 JSON 可序列化
                for key, value in list(row.items()):
                    if isinstance(value, (date, datetime)):
                        row[key] = value.isoformat()
            return {
                "provider": self.name,
                "dataset": dataset,
                "rows": df.height,
                "columns": df.columns,
                "preview": preview,
            }
        if dataset not in ("realtime", "depth5"):
            return {
                "provider": self.name,
                "dataset": dataset,
                "rows": 0,
                "error": f"pylone 未接入 {dataset} 数据集(自动回退 TickFlow)",
            }
        fetched_ms = int(time.time() * 1000)
        data = self._get_client().quotes([_pylone_code(s) for s in syms])
        if dataset == "depth5":
            preview = [
                {"symbol": _panel_symbol(code), **entry}
                for code, row in data.items()
                if (entry := _depth_entry(row, fetched_ms)) is not None
            ]
        else:
            preview = [
                rec
                for code, row in data.items()
                if (rec := _map_quote(_panel_symbol(code) or code, row, fetched_ms, volume_to_hand=True))
                is not None
            ]
        return {"provider": self.name, "dataset": dataset, "rows": len(preview), "preview": preview}

    def get_depth_batch(self, symbols: list[str]) -> dict[str, dict]:
        """五档盘口 → {symbol: 标准盘口字典}。数量股 → 手; 批次失败隔离。"""
        codes = {_pylone_code(s): s for s in symbols if s}
        if not codes:
            return {}
        code_list = list(codes)
        fallback_ms = int(time.time() * 1000)
        out: dict[str, dict] = {}
        for index in range(0, len(code_list), _BATCH):
            try:
                data = self._get_client().quotes(code_list[index:index + _BATCH])
            except PyloneError as e:
                logger.warning("pylone 五档批次失败(第 %d 批): %s", index // _BATCH + 1, e)
                continue
            for code, row in data.items():
                entry = _depth_entry(row, fallback_ms)
                if entry is not None and code in codes:
                    out[codes[code]] = entry
        return out
