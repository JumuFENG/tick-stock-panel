"""pylone 本地行情服务 HTTP 客户端。

pylone 是本地 FastAPI 服务(默认 http://localhost:5188, 可用 PYLONE_BASE_URL 覆盖),
本地数据端点无需认证。响应形状不同于常规 REST: 按标的聚合为
`{code: 数据}`, 数组列序由 provider 层解析。

klines/quotes 都接受逗号分隔的 code 列表, 服务端单请求最多处理 100 个 code
(实测请求 800 只也只返回 100 只), 由 provider 层分批。
"""

from __future__ import annotations

import os

import httpx

DEFAULT_BASE_URL = "http://localhost:5188"
BASE_URL_ENV = "PYLONE_BASE_URL"


class PyloneError(Exception):
    """pylone 接口错误(服务不可达 / HTTP 失败 / 响应无法解析)。"""


def base_url() -> str:
    return (os.environ.get(BASE_URL_ENV) or DEFAULT_BASE_URL).rstrip("/")


class PyloneClient:
    def __init__(self, url: str | None = None, timeout: float = 60.0) -> None:
        self._http = httpx.Client(base_url=url or base_url(), timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, params: dict | None = None):
        try:
            resp = self._http.get(path, params=params or {})
            resp.raise_for_status()
            return resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PyloneError(f"{path}: {e}") from e

    def trading_dates(self, length: int = 1) -> list[str]:
        data = self._get("/api/tradingdates", {"len": length})
        return [str(d) for d in data] if isinstance(data, list) else []

    def stock_info(self) -> list[dict]:
        data = self._get("/stock/allstockinfo")
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def klines(
        self,
        codes: list[str],
        kltype: int = 101,
        start: str | None = None,
        length: int | None = None,
    ) -> dict[str, list[list]]:
        """批量K线(原始价 fqt=0)。

        start 为 YYYY-MM-DD 起点(仅日K可靠, 分钟档上游按交易日推算根数);
        length 为尾部根数, 0 表示全部。终点恒为最新, 没有历史区间参数。
        """
        params: dict = {"code": ",".join(codes), "kltype": kltype, "fqt": 0}
        if start:
            params["start"] = start
        if length:
            params["length"] = length
        data = self._get("/stock/klines", params)
        if not isinstance(data, dict):
            return {}
        return {
            str(code): [r for r in rows if isinstance(r, list)]
            for code, rows in data.items()
            if isinstance(rows, list)
        }

    def tlines(self, codes: list[str]) -> dict[str, list[list]]:
        """批量最近交易日分时(无日期参数)。

        行是位置数组, 时间只有 HH:MM(无日期), 列数随上游源而变:
        3 列 [时间, 点位, 涨跌幅]、4 列 [时间, 点位, 成交量(股), 成交额(元)]、
        5 列 [时间, 点位, 成交量(股), 成交额(元), 均价]。无数据的 code 省略。
        """
        data = self._get("/stock/tlines", {"code": ",".join(codes)})
        if not isinstance(data, dict):
            return {}
        return {
            str(code): [r for r in rows if isinstance(r, list)]
            for code, rows in data.items()
            if isinstance(rows, list)
        }

    def quotes(self, codes: list[str]) -> dict[str, dict]:
        """批量快照(含买卖五档)。未知 code 服务端直接省略, 不报错。"""
        data = self._get("/stock/quotes", {"code": ",".join(codes)})
        if not isinstance(data, dict):
            return {}
        return {str(code): row for code, row in data.items() if isinstance(row, dict)}
