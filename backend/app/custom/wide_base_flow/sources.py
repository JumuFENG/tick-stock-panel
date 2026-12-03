"""外部数据源: 一次性份额导入 + 交易所官方份额 + 东财 lsjz 净值。

份额取沪市 SSE / 深市 SZSE 的官方日频数据, 每行自带交易日; 不用东财 f84
快照 — 它没有份额日期, 且披露时间不固定 (17 点到 22 点都可能), 按抓取
时刻猜日期会把 T-1 份额贴到 T。净值自带 FSRQ 日期, 直接采用。
"""

from __future__ import annotations

import http.client
import io
import json
import logging
import os
import socket
import ssl
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx
import polars as pl

logger = logging.getLogger(__name__)

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_LSJZ = "https://api.fund.eastmoney.com/f10/lsjz"
BOOTSTRAP_NAME = "_etf_shares_cache.json"
_NAV_HEADERS = {"User-Agent": _UA, "Referer": "https://fundf10.eastmoney.com/"}

# 交易所官方份额: 行自带交易日, 不靠抓取时刻猜日期。
_SSE_QUERY = "https://query.sse.com.cn/commonQuery.do"
_SZSE_REPORT = "https://www.szse.cn/api/report/ShowReport"
_WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """连到指定地址, 且每次新建 SSLContext。

    东财 VIP 会轮换出不通的节点 (浏览器/curl 会自动换下一个, http.client 只试第一个);
    另外进程级 SSLContext 会复用 TLS 会话, 而它的 ticket 对端并不认, 实测只有 1/4 请求能成功,
    所以地址和 TLS 上下文都必须按次新建。
    """

    def __init__(self, host, sockaddr, family, socktype, proto, *, timeout: float):
        super().__init__(host, 443, timeout=timeout)
        self._pin = (sockaddr, family, socktype, proto)

    def connect(self) -> None:
        sockaddr, family, socktype, proto = self._pin
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(self.timeout)
            sock.connect(sockaddr)
            self.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _request_json(host, target, headers, addrinfo, *, timeout: float):
    family, socktype, proto, _, sockaddr = addrinfo
    conn = _PinnedHTTPSConnection(
        host, sockaddr, family, socktype, proto, timeout=timeout
    )
    try:
        conn.request("GET", target, headers=headers)
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        return json.loads(resp.read().decode("utf-8"))
    finally:
        conn.close()


def _get_json(url, *, params, headers, timeout: float = 8.0, tries: int = 3, gap: float = 1.5):
    """单请求 + 逐地址回落 + 重试; 连续失败时交由调用方按单只降级。"""
    split = urlsplit(url)
    target = f"{split.path}?{urlencode(params)}"
    addresses = socket.getaddrinfo(
        split.hostname, split.port or 443, type=socket.SOCK_STREAM
    )
    last: Exception | None = None
    for attempt in range(tries):
        for addrinfo in addresses:
            try:
                return _request_json(
                    split.hostname, target, headers, addrinfo, timeout=timeout
                )
            except Exception as exc:  # noqa: BLE001 — 换下一个地址 / 下一轮
                last = exc
        if attempt + 1 < tries:
            time.sleep(gap)
    assert last is not None
    raise last


def bootstrap_path(data_dir: Path) -> Path:
    """上游目录优先 (WIDE_BASE_UPSTREAM_DIR), 否则读扩展自己的 import/ 目录。"""
    upstream = os.environ.get("WIDE_BASE_UPSTREAM_DIR")
    if upstream:
        return Path(upstream) / BOOTSTRAP_NAME
    return Path(data_dir) / "user_data" / "extensions" / "wide_base_flow" / "import" / BOOTSTRAP_NAME


def load_bootstrap(path: Path) -> dict[str, dict[str, float]]:
    """读一次 _etf_shares_cache.json 的 shares 段: {YYYYMMDD: {code: 份额}}。"""
    payload = json.loads(path.read_text(encoding="utf-8"))
    shares = payload.get("shares")
    if not isinstance(shares, dict):
        raise ValueError("_etf_shares_cache.json 缺少 shares")
    out: dict[str, dict[str, float]] = {}
    for day, values in shares.items():
        if not isinstance(values, dict):
            continue
        row: dict[str, float] = {}
        for code, value in values.items():
            if not isinstance(code, str) or not isinstance(value, (int, float)):
                continue
            if value > 0:
                row[code] = float(value)
        if row:
            out[str(day)] = row
    return out


def _js_array(text: str, name: str) -> list:
    """按括号配对取 index.html 内嵌的 JS 数组 (字符串内括号不计)。"""
    marker = f"{name}="
    pos = text.find(marker)
    if pos < 0:
        raise ValueError(f"index.html 缺少 {name}")
    start = text.find("[", pos)
    if start < 0:
        raise ValueError(f"index.html 的 {name} 不是数组")
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise ValueError(f"index.html 的 {name} 数组未闭合")


def load_upstream_history(path: Path) -> dict:
    """从上游 index.html 内嵌数组读全历史净买卖/持仓, 单位亿元 → 元。

    IDX_Q[0] 是中证全指, 即全市场每日净买卖合计; IDX_Q[1:] 对应 IDX_NAMES[1:]
    的各分类每日净买入; YPT 是全市场累计持仓金额。上游已验证与本地口径一致。
    """
    text = path.read_text(encoding="utf-8")
    dates = _js_array(text, "DATA_D")
    names = _js_array(text, "IDX_NAMES")
    flows = _js_array(text, "IDX_Q")
    holds = _js_array(text, "YPT")
    if not (dates and flows and holds and len(flows) == len(names)):
        raise ValueError("index.html 内嵌序列不完整")
    if any(len(row) != len(dates) for row in flows) or len(holds) != len(dates):
        raise ValueError("index.html 内嵌序列长度不一致")
    yi = 100_000_000
    return {
        "dates": [str(d) for d in dates],
        "total": [float(v) * yi for v in flows[0]],
        "holdings": [float(row["v"]) * yi for row in holds],
        "categories": {
            str(names[i]): [float(v) * yi for v in flows[i]]
            for i in range(1, len(names))
        },
    }


def fetch_official_shares(
    days: list[date], symbols: dict[str, str]
) -> dict[date, dict[str, float]]:
    """带交易日的官方份额: 沪市 SSE / 深市 SZSE。返回 {交易日: {代码: 份额(份)}}。

    官方接口每行自带交易日, 不需要按抓取时刻猜日期 —— 份额/净值披露时间
    不固定 (17 点到 22 点都可能), 猜日期会把 T-1 份额贴到 T, 导致净买卖错位。
    单个市场某日失败只影响该市场该日, 缺失留给 _recompute 标 pending。
    """
    out: dict[date, dict[str, float]] = {d: {} for d in days}
    sh = {c for c, s in symbols.items() if s.endswith(".SH")}
    sz = {c for c, s in symbols.items() if s.endswith(".SZ")}
    for day in days:
        dash = day.isoformat()
        if sh:
            try:
                r = httpx.get(
                    _SSE_QUERY,
                    params={
                        "isPagination": "true",
                        "pageHelp.pageSize": "10000",
                        "pageHelp.pageNo": "1",
                        "pageHelp.beginPage": "1",
                        "pageHelp.cacheSize": "1",
                        "pageHelp.endPage": "1",
                        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
                        "STAT_DATE": dash,
                    },
                    headers={"Referer": "https://www.sse.com.cn/", "User-Agent": _WEB_UA},
                    timeout=12.0,
                )
                r.raise_for_status()
                for item in (r.json().get("result") or []):
                    code = str(item.get("SEC_CODE") or "").zfill(6)
                    vol = item.get("TOT_VOL")
                    # 行内日期必须与请求日一致, 否则可能是接口兜底的上一交易日
                    if str(item.get("STAT_DATE") or "")[:10] != dash:
                        continue
                    if code in sh and vol not in (None, ""):
                        out[day][code] = float(vol) * 10000  # 万份 → 份
            except Exception as exc:  # noqa: BLE001 — 单市场失败不影响其余
                logger.warning("wide-base: SSE 份额 %s 失败: %s", dash, exc)
        if sz:
            try:
                r = httpx.get(
                    _SZSE_REPORT,
                    params={
                        "SHOWTYPE": "xlsx",
                        "CATALOGID": "scsj_fund_jjgm",
                        "TABKEY": "tab1",
                        "txtStart": dash,
                        "txtEnd": dash,
                        "jjlb": "ETF",
                        "random": str(time.time()),
                    },
                    headers={
                        "Host": "www.szse.cn",
                        "Referer": "https://www.szse.cn/market/fund/volume/etf/index.html",
                        "User-Agent": _WEB_UA,
                    },
                    timeout=12.0,
                )
                r.raise_for_status()
                df = pl.read_excel(io.BytesIO(r.content))
                for row in df.iter_rows(named=True):
                    # SZSE xlsx 有时会给基金代码补尾部空格 (实测 2026-11-20),
                    # 不 strip 会全部匹配不上, 该市场当天份额整批缺失。
                    code = str(row.get("基金代码") or "").strip().zfill(6)
                    raw = row.get("基金规模(份)")
                    if str(row.get("日期") or "")[:10] != dash:
                        continue
                    if code in sz and raw not in (None, ""):
                        out[day][code] = float(str(raw).replace(",", ""))
            except Exception as exc:  # noqa: BLE001 — 单市场失败不影响其余
                logger.warning("wide-base: SZSE 份额 %s 失败: %s", dash, exc)
    return out


def parse_nav_payload(payload: dict) -> list[tuple[date, float]]:
    rows = ((payload or {}).get("Data") or {}).get("LSJZList") or []
    out: list[tuple[date, float]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        try:
            day = date.fromisoformat(str(item["FSRQ"]))
            value = float(item["DWJZ"])
        except (KeyError, TypeError, ValueError):
            continue
        if value > 0:
            out.append((day, value))
    out.sort()
    return out


def fetch_nav(
    code: str,
    *,
    max_rows: int = 80,
    timeout: float = 10.0,
) -> list[tuple[date, float]]:
    """最近 max_rows 条单位净值, 升序。

    东财 lsjz 单页硬上限 20 条 (pageSize 参数不生效), 60 日窗口必须翻页。
    """
    rows_by_day: dict[date, float] = {}
    page = 1
    while len(rows_by_day) < max_rows and page <= 10:
        payload = _get_json(
            _LSJZ,
            params={
                "fundCode": code,
                "pageIndex": page,
                "pageSize": 20,
                "startDate": "",
                "endDate": "",
            },
            headers=_NAV_HEADERS,
            timeout=timeout,
        )
        fetched = parse_nav_payload(payload)
        if not fetched:
            break
        rows_by_day.update(dict(fetched))
        if len(fetched) < 20:
            break
        page += 1
    return sorted(rows_by_day.items())[-max_rows:]
