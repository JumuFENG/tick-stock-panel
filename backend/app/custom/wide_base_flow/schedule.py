"""盘后/盘前定时任务。

扩展启动早于核心 scheduler, 因此自带一个约 60s 的守护线程, 只在两个窗口动作:
  - 交易日 15:10 后尝试更新一次份额/净值;
  - 工作日 08:30–09:10 检查上一交易日是否齐了, 缺才补。
同一天是否跑过记在 meta.json.schedule, 重启不会重复。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from datetime import time as dt_time

from app.market_time import cn_now
from app.services.trading_day import is_trading_day

logger = logging.getLogger(__name__)

POST_CLOSE_START = dt_time(15, 10)
PRE_OPEN_START = dt_time(8, 30)
PRE_OPEN_END = dt_time(9, 10)
TICK_SECONDS = 60.0


class WideBaseScheduler:
    def __init__(self, service, *, tick_seconds: float = TICK_SECONDS) -> None:
        self.service = service
        self.tick_seconds = tick_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="wide-base-schedule", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.tick_seconds):
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — 定时任务失败不拖垮线程
                logger.warning("wide-base: 定时任务异常: %s", exc)

    def tick(self, now: datetime | None = None) -> str | None:
        now = now or cn_now()
        if now.weekday() >= 5:
            return None
        today = now.date().isoformat()
        meta = self.service.store.read_meta()
        schedule = dict(meta.get("schedule") or {})
        clock = now.time()

        if (
            clock >= POST_CLOSE_START
            and schedule.get("post_close_day") != today
        ):
            self._mark(post_close_day=today, last_trigger="post_close")
            if is_trading_day(now) is False:
                return "skip_holiday"
            self.service.refresh("post_close")
            return "post_close"

        if (
            PRE_OPEN_START <= clock <= PRE_OPEN_END
            and schedule.get("pre_open_day") != today
        ):
            self._mark(pre_open_day=today, last_trigger="pre_open")
            if is_trading_day(now) is False:
                return "skip_holiday"
            if not self.service.needs_pre_open_refresh(now):
                return "pre_open_complete"
            self.service.refresh("pre_open")
            return "pre_open"

        return None

    def _mark(self, **fields) -> None:
        meta = self.service.store.read_meta()
        schedule = dict(meta.get("schedule") or {})
        schedule.update(fields)
        self.service.store.update_meta(schedule=schedule)


_scheduler: WideBaseScheduler | None = None


def start_scheduler(service) -> WideBaseScheduler:
    global _scheduler
    if _scheduler is None or _scheduler.service is not service:
        _scheduler = WideBaseScheduler(service)
    _scheduler.start()
    return _scheduler
