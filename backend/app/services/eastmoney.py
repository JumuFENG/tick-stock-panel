"""东财资金流统一轮询入口 — 成交额修正 + 主力净流入 + 分时任务队列。

单一后台线程按偏好间隔拉取东财公开接口 (无鉴权、限流严格, 全局只此一处请求):
- 成交额分时: push2his trends2 上证(1.000001)+深证(0.399001), ndays=2 同取当日与上一交易日逐分钟额;
- 主力净流入: push2 fflow/kline 沪深合并, 逐分钟主力净额求和为当日累计。

盘中把最新快照放进程内存, market_overview_builder 读它修正 amount (成交额与昨同刻
同用东财源, 避免与本地口径混算); 收盘 (末分钟 15:00) 把当日分时曲线落独立 parquet:
data/eastmoney/date=YYYY-MM-DD/part.parquet, 不动 kline_timeshare 列契约。

失败语义: 任一接口异常只告警, 沿用上一份快照/本地计算, 不抛错打断看板。
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from datetime import time as dt_time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import polars as pl

from app.market_time import cn_now, cn_today
from app.services import preferences, timeshare, trading_day

logger = logging.getLogger(__name__)

_UA = "Mozilla/5.0"
_REFERER = "https://emrnweb.eastmoney.com/"
_UT = "fa5fd1943c7b386f172d6893dbfba10b"
_TRENDS_URL = "https://push2his.eastmoney.com/api/qt/stock/trends2/get"
_FFLOW_URL = "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get"
# 东财页面默认「沪深京」= 上证+深证+北证50 (三者逐分钟额相加), 与预测值同口径;
# fflow 只取沪深两市 (secid + secid2), 北交所无合并净流入接口。
_INDEX_SECIDS = ("1.000001", "0.399001", "0.899050")
# 核心指数分时修正: symbol -> 东财 trends2 secid (点位 f53 / 均价 f58), 对齐 index_const
_CORE_INDEX_SECIDS: dict[str, str] = {
    "000001.SH": "1.000001",
    "399001.SZ": "0.399001",
    "399006.SZ": "0.399006",
    "000680.SH": "1.000680",
    "899050.BJ": "0.899050",
}
_FFLOW_PARAMS = {
    "secid": "1.000001", "secid2": "0.399001",
    "fields1": "f1,f2,f3,f7", "fields2": "f51,f52,f53,f54,f55,f56",
    "lmt": 0, "klt": 1, "ut": "f057cbcbce2a86e2866ab8877db1d059",
}
# 预测全天成交额: 东财 APP /api/global/get?Fl=0,1,3,4 (stockRequest 头), data[0][4]=沪深京预测。
# 该接口需登录态 ut, 未登录返回 data:null → 字段为 None, 不写入 parquet。
_PREDICTION_URL = "https://stockextenddata.eastmoney.com/api/global/get"
_PREDICTION_PARAMS = {"Fl": "0,1,3,4"}
_PREDICTION_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded;chartset=UTF-8",
    "Ver": "10.25.0", "Cver": "com.android.eastmoney.berlin", "Cid": "andriod",
    "Ut": "", "St": "", "Uid": "", "Dn": "",
}
# 轮询窗口 (北京时间): 开盘前 5 分钟进入, 收盘定版(15:30)后一点退出, 保证 15:00 快照能落盘
_POLL_OPEN = dt_time(9, 25)
_POLL_CLOSE = dt_time(15, 35)
# 午休 (11:30-13:00): A 股休市, 成交额/净流入是当日累计值, 数据冻结。
# 之前每 3 分钟空拉一轮 (实测午休 ~30 轮), 这里整段跳过 — 11:30 前的最后一轮已覆盖。
_LUNCH_START = dt_time(11, 30)
_LUNCH_END = dt_time(13, 0)
_LOOP_STEP_S = 5.0
_MAX_REQUESTS_PER_ROUND = 100
_INDEX_TIMESHARE_PREFIX = "index_timeshare:"

# 进程内最新快照 (单一轮询线程写, FastAPI 线程池读) — 整个 dict 一次性替换, 读侧无撕裂。
_snapshot: dict[str, Any] | None = None
_snapshot_lock = threading.Lock()


# 东财 DNS 同时返回 IPv6/IPv4, 但 IPv6 节点会握手后断开且客户端不自动回退 IPv4
# (浏览器有 Happy Eyeballs 才表现正常)。锁定 IPv4 直连 + SNI/Host 保留原域名证书校验。
def _ipv4_target(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url)
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 443, socket.AF_INET, socket.SOCK_STREAM)
    except (OSError, TypeError):
        return None
    if not infos:
        return None
    host = parts.hostname or ""
    direct = urlunsplit((parts.scheme, f"{infos[0][4][0]}:{parts.port}" if parts.port else infos[0][4][0], parts.path, parts.query, parts.fragment))
    return direct, host


def fetch_json(
    url: str,
    params: dict[str, Any],
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """带 UA/Referer 的轻量 GET, 强制 IPv4; 失败返回 None, 不抛出。"""
    headers = {"User-Agent": _UA, "Referer": _REFERER}
    if extra_headers:
        headers.update(extra_headers)
    try:
        target = _ipv4_target(url)
        if target is None:
            resp = httpx.get(url, params=params, headers=headers, timeout=10.0)
        else:
            direct, host = target
            headers["Host"] = host
            with httpx.Client(timeout=10.0) as client:
                req = client.build_request("GET", direct, params=params, headers=headers,
                                           extensions={"sni_hostname": host})
                resp = client.send(req)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:  # noqa: BLE001 — 外部接口任何异常都按不可用降级
        logger.warning("eastmoney fetch %s failed: %s", url, e)
        return None
    return data if isinstance(data, dict) else None


def _cumulative(minutes: dict[str, float]) -> list[tuple[str, float]]:
    """逐分钟额 → 累计曲线 [(HH:MM, 累计额)], 按时间升序。"""
    total = 0.0
    out: list[tuple[str, float]] = []
    for hhmm in sorted(minutes):
        total += minutes[hhmm]
        out.append((hhmm, total))
    return out


def _cum_at(curve: list[tuple[str, float]], hhmm: str | None) -> float | None:
    """累计曲线在 hhmm (含) 之前最近一点的值; 无则 None。"""
    if not hhmm:
        return None
    value: float | None = None
    for t, v in curve:
        if t <= hhmm:
            value = v
        else:
            break
    return value


def _index_amounts(secid: str) -> dict[str, dict[str, float]] | None:
    """单个指数的逐分钟额: {日期: {HH:MM: 当分钟成交额(元)}}; 失败 None。"""
    data = fetch_json(_TRENDS_URL, {
        "fields1": "f1,f2", "fields2": "f51,f57", "ut": _UT,
        "iscr": 0, "iscca": 0, "secid": secid, "time": 0, "ndays": 2,
    })
    if not data:
        return None
    rows = ((data.get("data") or {}).get("trends")) or []
    out: dict[str, dict[str, float]] = {}
    for row in rows:
        try:
            stamp, value = row.split(",", 1)
            day, hhmm = stamp.split(" ", 1)
            amount = float(value)
        except (ValueError, AttributeError):
            continue
        out.setdefault(day, {})[hhmm] = out.setdefault(day, {}).get(hhmm, 0.0) + amount
    return out or None


def core_index_secid(symbol: str) -> str | None:
    """核心指数符号 -> 东财 secid; 非核心指数返回 None (不打东财)。"""
    return _CORE_INDEX_SECIDS.get(symbol)


def fetch_index_trends(secid: str, day: date) -> dict[str, tuple[float, float, float | None, float | None]] | None:
    """单个核心指数 trends2 当日分时点: {HH:MM: (点位 f53, 均价 f58, 量 f56, 额 f57)}; 失败 None。

    trends2 八列顺序 = 时间 f51 / 开盘 f52 / 现价 f53 / 高 f54 / 低 f55 / 量 f56 /
    额 f57 / 均价 f58。点位取现价 f53 (与实时行情 f43 同口径), 不是开盘 f52;
    量 f56 是手、额 f57 是元, 与分时落盘契约同口径, 直接覆盖。
    只在东财轮询任务与盘后单次任务里调用; 只保留 day 当日行,
    避免 ndays=2 把上一交易日的均价带进来。
    """
    data = fetch_json(_TRENDS_URL, {
        "fields1": "f1,f2", "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "ut": _UT, "iscr": 0, "iscca": 0, "secid": secid, "time": 0, "ndays": 2,
    })
    if not data:
        return None
    rows = ((data.get("data") or {}).get("trends")) or []
    target = day.isoformat()
    out: dict[str, tuple[float, float, float | None, float | None]] = {}
    for row in rows:
        try:
            parts = row.split(",")
            stamp_day, hhmm = parts[0].split(" ", 1)
            point = float(parts[2])  # f53: 现价/点位 (f52 是开盘, 别混)
            avg = float(parts[7])    # f58: 均价线
        except (ValueError, AttributeError, IndexError):
            continue
        try:
            volume = float(parts[5])  # f56: 成交量(手)
            amount = float(parts[6])  # f57: 成交额(元)
        except (ValueError, IndexError):
            volume = amount = None   # 量额缺列/脏值不影响点位与均价修正
        if stamp_day == target:
            out[hhmm] = (point, avg, volume, amount)
    return out or None


def fetch_amount_curve() -> dict[str, Any] | None:
    """沪深京成交额快照: 当日累计曲线 + 昨同刻额 + 末分钟。

    三个指数同 minute 相加为全市场额; 只用当日+上一交易日 (ndays=2)。
    """
    sources = [_index_amounts(secid) for secid in _INDEX_SECIDS]
    if any(src is None for src in sources):
        return None
    by_date: dict[str, dict[str, float]] = {}
    for src in sources:
        for day, minutes in (src or {}).items():
            dst = by_date.setdefault(day, {})
            for hhmm, v in minutes.items():
                dst[hhmm] = dst.get(hhmm, 0.0) + v
    today = cn_today().isoformat()
    today_minutes = by_date.get(today)
    if not today_minutes:
        return None
    today_curve = _cumulative(today_minutes)
    # 上一交易日: 取日期 < today 的最近一日
    prev_days = sorted(d for d in by_date if d < today)
    prev_curve = _cumulative(by_date[prev_days[-1]]) if prev_days else []
    last_hhmm = today_curve[-1][0]
    return {
        "date": today,
        "last_hhmm": last_hhmm,
        "total": today_curve[-1][1],
        "prev_same_time": _cum_at(prev_curve, last_hhmm),
        "today_curve": today_curve,
    }


def fetch_net_inflow_curve() -> dict[str, Any] | None:
    """沪深主力净流入快照: 当日累计曲线 [(HH:MM, 累计净额)] + 当日合计。"""
    data = fetch_json(_FFLOW_URL, _FFLOW_PARAMS)
    if not data:
        return None
    rows = ((data.get("data") or {}).get("klines")) or []
    minutes: dict[str, float] = {}
    for row in rows:
        try:
            parts = row.split(",")
            stamp = parts[0]
            day, hhmm = stamp.split(" ", 1)
            # f52 = 截至该分钟的当日累计主力净流入(元), 不是每分钟增量
            main = float(parts[1])
        except (ValueError, AttributeError, IndexError):
            continue
        if day != cn_today().isoformat():
            continue
        minutes[hhmm] = main
    if not minutes:
        return None
    curve = sorted(minutes.items())  # 已是累计值, 不再逐分钟相加
    return {"last_hhmm": curve[-1][0], "total": curve[-1][1], "curve": curve}


def _parse_prediction(data: dict[str, Any] | None) -> float | None:
    """从 /api/global/get 响应取沪深京预测成交额 (元); 未登录/格式异常返回 None。

    响应 data[0] 实测为 dict {"0":..,"1":..,"3":..,"4":预测}, 也兼容早期数组形态。
    """
    rows = (data or {}).get("data")
    if not isinstance(rows, list) or not rows:
        return None
    row = rows[0]
    if isinstance(row, dict):
        raw = row.get("4")
    elif isinstance(row, (list, tuple)) and len(row) >= 5:
        raw = row[4]
    else:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def fetch_prediction() -> float | None:
    """东财预测全天成交额快照 (不落盘); 需登录态, 拿不到返回 None。"""
    return _parse_prediction(fetch_json(_PREDICTION_URL, _PREDICTION_PARAMS, _PREDICTION_HEADERS))


def set_snapshot(snapshot: dict[str, Any]) -> None:
    global _snapshot
    with _snapshot_lock:
        _snapshot = snapshot


def get_snapshot() -> dict[str, Any] | None:
    with _snapshot_lock:
        return _snapshot


def correction_for(day: date) -> dict[str, Any] | None:
    """给 builder 用的修正视图: 仅当快照日期匹配请求日才生效。

    历史复盘(as_of 指定旧日)不取实时快照; 返回 None 时 builder 沿用本地计算。
    """
    snap = get_snapshot()
    if not snap or snap.get("date") != day.isoformat():
        return None
    return snap


# ---- 收盘分时落盘 (独立 parquet, 不动 kline_timeshare) ----

def _day_path(data_dir: Path, day: date) -> Path:
    return data_dir / "eastmoney" / f"date={day.isoformat()}" / "part.parquet"


def save_day(data_dir: Path, snapshot: dict[str, Any]) -> bool:
    """把当日成交额/主力净流入分时曲线落 parquet (原子替换, 可重复写)。"""
    amount_curve = {t: v for t, v in snapshot.get("today_curve", [])}
    flow_curve = dict(snapshot.get("flow", {}).get("curve", []))
    times = sorted(set(amount_curve) | set(flow_curve))
    if not times:
        return False
    rows: list[dict[str, Any]] = []
    for t in times:
        # 缺测分钟留 null (各源首分钟不同, 不前向填充伪造观测值)
        rows.append({
            "time": t,
            "amount": amount_curve.get(t),
            "main_net_inflow": flow_curve.get(t),
        })
    df = pl.DataFrame(rows, schema={
        "time": pl.Utf8, "amount": pl.Float64, "main_net_inflow": pl.Float64,
    })
    path = _day_path(data_dir, date.fromisoformat(snapshot["date"]))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        df.write_parquet(tmp)
        tmp.replace(path)
    except OSError as e:
        logger.warning("eastmoney 分时落盘失败: %s", e)
        return False
    return True


def load_day(data_dir: Path, day: date) -> dict[str, Any] | None:
    """读回某日落盘的分时曲线 (供重启后无快照时重建只读视图)。"""
    path = _day_path(data_dir, day)
    if not path.exists():
        return None
    try:
        df = pl.read_parquet(path)
    except Exception as e:  # noqa: BLE001 — 坏文件按无数据处理
        logger.warning("eastmoney 分时读取失败: %s", e)
        return None
    if df.is_empty() or "time" not in df.columns:
        return None
    amount_curve = [(r["time"], r["amount"]) for r in df.iter_rows(named=True) if r.get("amount") is not None]
    flow_curve = [(r["time"], r["main_net_inflow"]) for r in df.iter_rows(named=True) if r.get("main_net_inflow") is not None]
    if not amount_curve:
        return None
    return {
        "date": day.isoformat(),
        "last_hhmm": amount_curve[-1][0],
        "total": amount_curve[-1][1],
        "prev_same_time": None,
        "today_curve": amount_curve,
        "flow": {"curve": flow_curve, "total": flow_curve[-1][1] if flow_curve else None},
    }


@dataclass
class _Task:
    id: str
    requests: int
    run: Callable[[], Any]
    once: bool = False


@dataclass
class _State:
    rounds: int = 0
    last_round_at: float | None = None
    last_error: str | None = None
    persisted_day: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


class EastMoneyService:
    """东财统一轮询: 单实例挂 app.state.eastmoney, 后台守护线程。"""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._state = _State()
        self._tasks: list[_Task] = []
        # requests 是单轮请求预算: 成交额取沪深京三次
        self.add_task("amount", lambda: fetch_amount_curve(), requests=3)
        self.add_task("flow", lambda: fetch_net_inflow_curve())
        self.add_task("prediction", lambda: fetch_prediction())

    def add_task(
        self,
        task_id: str,
        run: Callable[[], Any],
        *,
        requests: int = 1,
        once: bool = False,
    ) -> None:
        """添加或替换任务; requests 是本任务每轮消耗的东财请求数。"""
        with self._lock:
            self._tasks = [t for t in self._tasks if t.id != task_id]
            self._tasks.append(_Task(task_id, max(1, requests), run, once))

    def remove_task(self, task_id: str) -> bool:
        """移出任务; 返回是否真的移除了一个。"""
        with self._lock:
            before = len(self._tasks)
            self._tasks = [t for t in self._tasks if t.id != task_id]
            return len(self._tasks) != before

    def set_index_timeshare(self, symbol: str) -> bool:
        """看板切换到该指数: 先移走其它指数的分时任务, 再添加当前这一只。"""
        if not timeshare.is_core_index(symbol):
            return False
        task_id = f"{_INDEX_TIMESHARE_PREFIX}{symbol}"
        with self._lock:
            current = [t.id for t in self._tasks if t.id.startswith(_INDEX_TIMESHARE_PREFIX)]
            if current == [task_id]:
                return True  # 同一只重复轮询: 不重建任务, 避免丢掉顺延对象
            self._tasks = [t for t in self._tasks if not t.id.startswith(_INDEX_TIMESHARE_PREFIX)]
            self._tasks.append(_Task(
                task_id, 1,
                lambda: timeshare.refresh_core_indices(self._data_dir, cn_today(), [symbol]),
            ))
        return True

    def task_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {"id": t.id, "requests": t.requests, "once": t.once}
                for t in self._tasks
            ]

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        # 重启后当日已收盘落盘 → 先从 parquet 重建只读快照, 看板仍显示当日东财值
        snap = get_snapshot()
        if not snap or snap.get("date") != cn_today().isoformat():
            restored = load_day(self._data_dir, cn_today())
            if restored:
                set_snapshot(restored)
                # 收盘已落盘: 标为当日完成, 重启后不再白跑一轮重复请求
                self._state.persisted_day = cn_today().isoformat()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="eastmoney-poll", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, Any]:
        return {
            "running": self._thread is not None and self._thread.is_alive(),
            "interval_seconds": preferences.get_eastmoney_poll_interval(),
            "in_poll_window": self._in_window(),
            "rounds": self._state.rounds,
            "last_round_at": self._state.last_round_at,
            "last_error": self._state.last_error,
            "persisted_day": self._state.persisted_day,
            "has_snapshot": get_snapshot() is not None,
            "tasks": self.task_list(),
            **self._state.detail,
        }

    @staticmethod
    def _in_window() -> bool:
        now = cn_now()
        if trading_day.is_trading_day() is False:
            return False
        return _POLL_OPEN <= now.time() <= _POLL_CLOSE

    def _should_run_round(self) -> bool:
        """本轮是否值得请求: 交易窗口内 + 非午休 + 当日尚未收盘落盘。

        午休数据冻结、收盘落盘后再拉只会重复同一份终值 (实测每天 ~41 轮冗余
        请求), 这两段直接跳过; 交易时段节奏仍由偏好间隔控制。
        """
        if not self._in_window():
            return False
        now = cn_now().time()
        if _LUNCH_START <= now < _LUNCH_END:
            return False
        return self._state.persisted_day != cn_today().isoformat()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self._should_run_round():
                try:
                    self._run_round()
                except Exception as e:  # noqa: BLE001 — 单轮失败不杀死线程
                    self._state.last_error = f"round failed: {e}"
                    logger.warning("东财轮询轮次异常: %s", e)
                deadline = time.monotonic() + preferences.get_eastmoney_poll_interval()
                while not self._stop.is_set() and time.monotonic() < deadline:
                    self._stop.wait(min(_LOOP_STEP_S, max(0.0, deadline - time.monotonic())))
            else:
                self._stop.wait(_LOOP_STEP_S)

    def _run_round(self) -> None:
        with self._lock:
            tasks = list(self._tasks)
        results: dict[str, Any] = {}
        used = 0
        deferred: list[_Task] = []
        executed: list[_Task] = []
        for task in tasks:
            if used + task.requests > _MAX_REQUESTS_PER_ROUND:
                deferred.append(task)
                continue
            used += task.requests
            executed.append(task)
            try:
                out = task.run()
            except Exception as e:  # noqa: BLE001 — 单个任务失败不影响其余任务
                logger.warning("东财任务 %s 执行失败: %s", task.id, e)
                out = None
            if out is not None:
                results[task.id] = out
        # 按对象身份收尾: 执行期间任务可能已被替换; 顺延任务插队首
        with self._lock:
            current = list(self._tasks)
            deferred_ids = {id(t) for t in deferred if any(t is c for c in current)}
            done_ids = {id(t) for t in executed if t.once}
            kept = [t for t in current if id(t) not in deferred_ids and id(t) not in done_ids]
            self._tasks = [t for t in deferred if id(t) in deferred_ids] + kept

        amount = results.get("amount")
        flow = results.get("flow")
        prediction = results.get("prediction")
        if amount is None and flow is None and prediction is None:
            self._state.last_error = "eastmoney fetch unavailable"
            return
        # 各接口可各自成功/失败: 以成功的字段更新快照, 失败字段沿用当日旧值
        old = get_snapshot() or {}
        day = (amount or old).get("date", cn_today().isoformat())
        snap: dict[str, Any] = {
            "date": day,
            "last_hhmm": (amount or flow or old).get("last_hhmm"),
            "total": amount["total"] if amount else old.get("total"),
            "prev_same_time": amount["prev_same_time"] if amount else old.get("prev_same_time"),
            "today_curve": amount["today_curve"] if amount else old.get("today_curve", []),
            "flow": flow or old.get("flow", {}),
            # 预测值不落盘; 本轮拿不到就沿用当日旧值, 跨日则清空
            "amount_prediction": (
                prediction if prediction is not None
                else old.get("amount_prediction") if old.get("date") == day else None
            ),
        }
        set_snapshot(snap)
        with self._lock:
            self._state.rounds += 1
            self._state.last_round_at = time.time()
            self._state.last_error = None if (amount and flow and prediction is not None) else "partial data"
            self._state.detail = {
                "amount_total": snap["total"],
                "main_net_inflow": snap["flow"].get("total"),
                "amount_prediction": snap["amount_prediction"],
                "last_hhmm": snap["last_hhmm"],
            }
            # 收盘定版 (末分钟 15:00): 当日分时落盘一次
            last = snap.get("last_hhmm") or ""
            if last >= "15:00" and self._state.persisted_day != snap["date"] and save_day(self._data_dir, snap):
                self._state.persisted_day = snap["date"]

    def trigger_manual_round(self) -> dict[str, Any]:
        """手动拉一轮 (供状态页/调试, 无视窗口门控)。"""
        threading.Thread(target=self._run_round, daemon=True, name="eastmoney-manual").start()
        return {"ok": True}
