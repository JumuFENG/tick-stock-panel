"""分时数据 (当日价格 + 均价线) — 取数、落盘与读取的唯一入口。

分时 ≠ 分钟K, 两者分开存:
  - 分时价一分时一行(无 OHLC)、原始价、带 provider 均价;
  - 分钟K 有 OHLC、可能经复权投影、被回测与缺口体检消费。
混存会让缺口体检/复权投影误判分钟历史, 所以分时单列 `kline_timeshare` 分区。

生命周期 (与产品约定一致):
  - 只在需要画分时图时按需拉取, 且只拉最近交易日 (上游无历史分时);
  - 历史日期只读本地已落盘分区, 缺失就返回空 (上层回落分钟K合成);
  - 盘中拉到的部分分时逐日累积, 收盘后由盘后管道 `complete_day` 补完当日。

失败语义: provider 不可用/请求失败只告警并返回已有本地数据, 不抛错 ——
分时是图表的增强, 缺它时上层回落分钟K, 不能因此让请求 500。
"""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path

import polars as pl

from app.data_providers import custom as custom_sources
from app.market_time import CN_TZ, cn_now, cn_today, in_continuous_session
from app.services import eastmoney, preferences, trading_day
from app.services.index_const import CORE_INDEX_SYMBOLS

logger = logging.getLogger(__name__)

# 分时分区目录名 (与 kline_minute 平级, 不挂 DuckDB 视图: 列形状不同, 不能当分钟K查)
TIMESHARE_DIR = "kline_timeshare"
# 连续竞价最后一分钟: 当日 15:00 之前落盘的分区都是「尚未走完」的当日快照
_CLOSE_MINUTE = (15, 0)
# 真正定版: 15:00 收盘后仍可按收盘价成交 (盘后固定价) 至 15:30, 期间量/额还会变。
_CLOSE_SETTLED = dt_time(15, 30)
# provider 明确返回空时的负缓存, 避免分时图轮询把上游打穿 (pylone 无批量以外的节流)
_EMPTY_TTL_S = 60.0
_EMPTY_SEEN: dict[tuple[str, str, str], float] = {}
# 分时分区写入串行化 (见 persist)。只锁本进程线程: 当前 dev.sh 与 Dockerfile 都是
# 单 worker; 若改成 --workers >1 或起多实例, 需换文件锁才能防跨进程覆盖。
_PERSIST_LOCK = threading.Lock()


def resolve_provider() -> tuple[object | None, str | None]:
    """当前分时源: (provider 实例, 不可用原因)。

    返回 (None, None) = 用户没有配置分时源 (TickFlow), 分时缺省不可用;
    返回 (None, reason) = 配置了但源不可用/未声明 timeshare 数据集。
    """
    name = preferences.get_timeshare_data_provider()
    if name == "tickflow":  # TickFlow 无分时端点
        return None, None
    try:
        provider = custom_sources.get_provider(name)
        datasets = provider.config.datasets
    except Exception as e:  # noqa: BLE001
        return None, str(e)
    if "timeshare" not in datasets:
        return None, f"provider {name} does not configure timeshare data"
    return provider, None


def latest_day(repo) -> date:
    """最近有数据的交易日: 开盘后今天, 盘前/休市回退到本地最近交易日。

    探测失败按今天处理 —— 上游只看最近交易日, 拿错一天也只会拿到同一份数据
    (或空), 不致命。盘前 pylone 仍返回上一交易日, 按今天写会覆盖昨日已修正行。
    """
    today = cn_today()
    if trading_day.is_trading_day() is not False and cn_now().time() >= dt_time(9, 30):
        return today
    try:
        df = repo.get_index_daily(
            "000001.SH", today - timedelta(days=30), today, columns=["date"],
        )
    except Exception as e:  # noqa: BLE001
        logger.debug("分时最近交易日探测失败: %s", e)
        return today
    if df is not None and not df.is_empty() and "date" in df.columns:
        return df["date"].max() or today
    return today


def add_ohlc_from_close(df: pl.DataFrame) -> pl.DataFrame:
    """分时行补 OHLC 兼容字段 (open/high/low = close), 前端图表契约不变。

    分钟K的行本就有四价, 原样返回; 分时无 OHLC, 补齐后是「平盘蜡烛」——
    分时图的折线读 close, 均价线读 avg_price, 与分钟K渲染路径共用。
    """
    if df.is_empty() or "close" not in df.columns or "open" in df.columns:
        return df
    return df.with_columns(
        pl.col("close").alias("open"),
        pl.col("close").alias("high"),
        pl.col("close").alias("low"),
    )


def read_day(repo, day: date, symbols: list[str]) -> pl.DataFrame:
    """读本地某日分时 (无该日分区返回空帧)。"""
    if not symbols:
        return pl.DataFrame()
    return repo.get_timeshare_batch(day, symbols)


def _complete_symbols(df: pl.DataFrame, day: date) -> set[str]:
    """本地已走到收盘那根 (15:00) 且已定版的标的。

    15:00 根出现不等于定版: 盘后固定价交易到 15:30, 其间量/额仍会更新, 此时
    停拉会把半日量当成全天量。只有「当天 + 已过 15:30」才认收盘根; 历史日期
    (休市回退到的前一交易日) 早已定版, 不受钟点影响。
    """
    if df.is_empty() or "datetime" not in df.columns or "symbol" not in df.columns:
        return set()
    if day == cn_today() and cn_now().time() < _CLOSE_SETTLED:
        return set()
    last = df.group_by("symbol").agg(pl.col("datetime").max().alias("last"))
    return {
        symbol for symbol, stamp in zip(last["symbol"].to_list(), last["last"].to_list())
        if isinstance(stamp, datetime) and (stamp.hour, stamp.minute) >= _CLOSE_MINUTE
    }


def _fetch(symbols: list[str], asset_type: str) -> pl.DataFrame:
    """按当前分时源拉取最近交易日分时 (不做本地/缓存判断), 失败返回空。"""
    # 非交易日上游只回最近交易日、且早已定版, 重复拉取纯浪费 (周末 tlines 还常超时)
    if trading_day.is_trading_day() is False:
        return pl.DataFrame()
    provider, reason = resolve_provider()
    if provider is None:
        if reason:
            logger.warning("分时源不可用: %s", reason)
        return pl.DataFrame()
    codes = list(dict.fromkeys(s for s in symbols if s))
    if not codes:
        return pl.DataFrame()
    try:
        return provider.get_timeshare(codes, asset_type=asset_type)
    except Exception as e:  # noqa: BLE001
        logger.warning("分时拉取失败 (%d 只): %s", len(codes), e)
        return pl.DataFrame()


def is_core_index(symbol: str) -> bool:
    """是否东财分时可覆盖的核心指数 (只读本地映射, 不打接口)。"""
    return eastmoney.core_index_secid(symbol) is not None


def eastmoney_rows(
    symbol: str, day: date,
    points: dict[str, tuple[float, float, float | None, float | None]],
) -> pl.DataFrame:
    """东财分时点 → 分时分区行; 量额缺列的分钟跳过, 不写半截数据。"""
    rows = []
    for hhmm, (point, avg, volume, amount) in sorted(points.items()):
        if volume is None or amount is None:
            continue
        hour, minute = (int(part) for part in hhmm.split(":"))
        rows.append({
            "symbol": symbol,
            "datetime": datetime.combine(day, dt_time(hour, minute)),
            "close": point,
            "volume": volume,
            "amount": amount,
            "avg_price": avg,
        })
    if not rows:
        return pl.DataFrame()
    return pl.DataFrame(rows, schema={
        "symbol": pl.String, "datetime": pl.Datetime("us"), "close": pl.Float64,
        "volume": pl.Float64, "amount": pl.Float64, "avg_price": pl.Float64,
    })


def refresh_core_indices(data_dir: Path, day: date, symbols: list[str] | None = None) -> int:
    """从东财 trends2 取核心指数分时并落盘, 返回写入行数。

    只在东财轮询任务与盘后单次任务调用; 失败标的整只跳过, 不写 pylone 原始值。
    """
    total = 0
    for symbol in symbols if symbols is not None else CORE_INDEX_SYMBOLS:
        secid = eastmoney.core_index_secid(symbol)
        if not secid:
            continue
        points = eastmoney.fetch_index_trends(secid, day)
        if points:
            total += persist_to_dir(data_dir, eastmoney_rows(symbol, day, points))
    return total


def _last_minute(df: pl.DataFrame) -> pl.DataFrame:
    """分时源返回的是全天累计序列: 只取每只最后一根, 历史分钟不回写。"""
    if df.is_empty() or "datetime" not in df.columns or "symbol" not in df.columns:
        return df
    return df.sort("datetime").group_by("symbol", maintain_order=True).agg(pl.exclude("symbol").last())


def persist_to_dir(data_dir: Path, df: pl.DataFrame, *, missing_only: bool = False) -> int:
    """分时落盘 (按 symbol+datetime 原子合并, 复用分钟K的写入实现)。

    分区写入是「读→合并→原子写」: 该端点跑在请求热路径 (表格批量/个股详情/指数
    三处并发), 两个请求同时读写同一天分区会互相覆盖, 后写者用旧快照抹掉先写者的
    symbol。串行化 (数据量小, 写一次克制) 比给整个分钟写入路径加锁影响面小。
    """
    if df.is_empty():
        return 0
    # kline_sync 反向导入 TIMESHARE_DIR, 这里只能延迟导入
    from app.services.kline_sync import _write_minute_partition

    with _PERSIST_LOCK:
        return _write_minute_partition(df, Path(data_dir) / TIMESHARE_DIR, missing_only=missing_only)


def persist(repo, df: pl.DataFrame) -> int:
    return persist_to_dir(repo.store.data_dir, df)


def _mark_empty(day: date, symbols: list[str]) -> None:
    now = datetime.now(CN_TZ).timestamp()
    for symbol in symbols:
        _EMPTY_SEEN[(symbol, day.isoformat(), "")] = now
    while len(_EMPTY_SEEN) > 2000:
        _EMPTY_SEEN.pop(min(_EMPTY_SEEN, key=lambda k: _EMPTY_SEEN[k]))


def _recently_empty(day: date, symbol: str) -> bool:
    stamp = _EMPTY_SEEN.get((symbol, day.isoformat(), ""))
    return stamp is not None and (datetime.now(CN_TZ).timestamp() - stamp) < _EMPTY_TTL_S


def _clear_empty(day: date, symbols: list[str]) -> None:
    for symbol in symbols:
        _EMPTY_SEEN.pop((symbol, day.isoformat(), ""), None)


def ensure_day(repo, day: date, symbols: list[str], *, asset_type: str = "stock") -> pl.DataFrame:
    """取某日分时: 本地优先, 只有「最近交易日且当日还没走完」才向上游补拉并落盘。

    历史日期一律只读本地 —— 上游没有历史分时接口, 请求只会白跑。
    返回值恒为本地分区内容 (拉取失败时是已有部分/空帧)。
    """
    symbols = [s for s in dict.fromkeys(symbols) if s]
    if not symbols:
        return pl.DataFrame()

    local = read_day(repo, day, symbols)
    if day != latest_day(repo):
        return local  # 历史日期: 不拉

    # 收盘后已定版的标的不再重拉重写 —— 分时图在收盘后仍会被轮询, 上游不再变化,
    # 每轮重写分区是纯浪费且放大并发写风险。逐标的判定: 同一次请求里可能既有
    # 走完 15:00 的, 也有盘中看过但缺尾的 (后者才需要补)。
    done = _complete_symbols(local, day)
    pending = [s for s in symbols if s not in done and not _recently_empty(day, s)]
    if not pending:
        return local
    # 当日已有本地数据且未到收盘时, 逐轮覆盖式重拉(分时是累计序列, 拉全天后原子合并);
    # 盘中任意轮次都不跳过, 保证「正在看的分时图」始终贴近最新。
    fetched = _fetch(pending, asset_type)
    if fetched.is_empty():
        if in_continuous_session():
            _mark_empty(day, pending)
        return local
    _clear_empty(day, pending)
    core = [s for s in pending if is_core_index(s)]
    if core:
        # 核心指数历史分钟由东财负责: 分时源只补最新一根, 盘中可覆盖, 盘后只追加。
        tail = _last_minute(fetched.filter(
            pl.col("symbol").is_in(core) & (pl.col("datetime").dt.date() == day),
        ))
        persist_to_dir(
            repo.store.data_dir, tail,
            missing_only=cn_now().time() >= dt_time(*_CLOSE_MINUTE),
        )
        fetched = fetched.filter(~pl.col("symbol").is_in(core))
    if not fetched.is_empty():
        persist(repo, fetched)
    return read_day(repo, day, symbols)


def complete_day(repo, day: date, symbols: list[str], *, asset_type: str = "stock") -> int:
    """收盘后补完当日分时 (盘后管道用): 拉一次批量并落盘, 返回落盘行数。

    与 ensure_day 的区别: 不读本地、不看空缓存, 无条件拉一次 —— 收盘后上游
    已定版, 这是「盘中只拉到一部分」的收尾。失败返回 0, 不抛错。
    """
    symbols = [s for s in dict.fromkeys(symbols) if s]
    if not symbols:
        return 0
    # 盘后核心指数直接走东财; 失败整只跳过, 不回写 pylone 原始值。
    core = [s for s in symbols if is_core_index(s)]
    others = [s for s in symbols if s not in core]
    written = refresh_core_indices(repo.store.data_dir, day, core) if core else 0
    if not others:
        return written
    fetched = _fetch(others, asset_type)
    if fetched.is_empty():
        return written
    # 负缓存按数据实际日期清: 调用方的 day 可能是周末/非交易日, 与盘中标记的键不同
    stamp = fetched["datetime"].dt.date().max() if "datetime" in fetched.columns else None
    _clear_empty(stamp or day, others)
    return written + persist(repo, fetched)


def pending_symbols(repo, day: date) -> list[str]:
    """当日已落盘但不完整 (没走到 15:00) 的 symbol — 收盘后需要补完的分时。"""
    try:
        df = repo.get_timeshare_batch(day, [])
    except Exception as e:  # noqa: BLE001
        logger.debug("分时待补标的探测失败: %s", e)
        return []
    if df.is_empty() or "datetime" not in df.columns or "symbol" not in df.columns:
        return []
    last = df.group_by("symbol").agg(pl.col("datetime").max().alias("last"))
    cutoff = datetime(day.year, day.month, day.day, *_CLOSE_MINUTE)
    return sorted(last.filter(pl.col("last") < cutoff)["symbol"].to_list())
