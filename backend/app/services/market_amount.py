"""全市场累计成交额的分时采样 — 供看板「较昨日同一时刻」对比。

数据来自总览里已经算好的 amount.total, 不额外拉行情; 只在连续竞价时段按分钟
采一条(同一分钟覆盖写), 收盘后不再采。按日落 JSON, 与 data/dragon_tiger 同款。

采到的只是一份旁路样本, 丢一天不影响任何正确性: 找不到昨日同一时刻的样本就
返回 None, 前端不显示对比行。
"""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

from app.market_time import cn_now

logger = logging.getLogger(__name__)

# 昨日样本与当前时刻相差超过 2 分钟就不比 — 昨天只开了一会儿看板时
# 拿 10:00 的累计值去比今天的 14:00 会把对比算成假的。
_TOLERANCE_MIN = 2


def _path(data_dir: Path, d: date) -> Path:
    return data_dir / "market_amount" / f"date={d.isoformat()}.json"


def _load(path: Path) -> dict[str, float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))}


def _store(path: Path, samples: dict[str, float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(samples, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _minutes(hhmm: str) -> int | None:
    try:
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)
    except (AttributeError, ValueError):
        return None


def _latest_day_before(data_dir: Path, day: date) -> date | None:
    """market_amount/ 里 day 之前最近的一个采样日 (跳过周末/节假日)。"""
    base = data_dir / "market_amount"
    days: list[date] = []
    for p in base.glob("date=*.json"):
        try:
            d = date.fromisoformat(p.stem.removeprefix("date="))
        except ValueError:
            continue
        if d < day:
            days.append(d)
    return max(days) if days else None


def prev_same_time(data_dir: Path, day: date, hhmm: str) -> float | None:
    """上一个采样日里与 hhmm 相差 ≤2 分钟的累计成交额, 没有则 None。"""
    prev_day = _latest_day_before(data_dir, day)
    if prev_day is None:
        return None
    samples = _load(_path(data_dir, prev_day))
    target = _minutes(hhmm)
    if target is None:
        return None
    best: tuple[int, float] | None = None
    for key, value in samples.items():
        mins = _minutes(key)
        if mins is None:
            continue
        gap = abs(mins - target)
        if gap <= _TOLERANCE_MIN and (best is None or gap < best[0]):
            best = (gap, value)
    return best[1] if best else None


def observe(data_dir: Path, total: float, live: bool) -> float | None:
    """实时总览顺手采一条, 返回昨日同一时刻的累计成交额(无则 None)。

    live=False(收盘后/非交易日)时不再采样, 改用当天最后一条样本的时刻做基准,
    这样收盘后看板拿到的是「今日全天 vs 昨日同一时刻」。
    """
    now = cn_now()
    today = now.date()
    samples = _load(_path(data_dir, today))
    if live:
        ref = now.strftime("%H:%M")
        samples[ref] = total
        try:
            _store(_path(data_dir, today), samples)
        except OSError as e:  # 采样写失败不影响总览
            logger.warning("成交额分时采样写入失败: %s", e)
            return None
    elif samples:
        ref = max(samples)
    else:
        return None
    return prev_same_time(data_dir, today, ref)
