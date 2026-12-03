"""外部数据源: 一次性份额导入 + 东财 f84 份额 + 东财 lsjz 净值。

份额只有当前快照 (f84), 没有日期, 所以这里只负责取数; 日期归属由 service
按「最近一个已收盘交易日」判定。净值自带 FSRQ 日期, 直接采用。
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import ssl
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlencode, urlsplit

logger = logging.getLogger(__name__)

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_PUSH2 = "https://push2.eastmoney.com/api/qt/stock/get"
_LSJZ = "https://api.fund.eastmoney.com/f10/lsjz"
BOOTSTRAP_NAME = "_etf_shares_cache.json"
_F84_HEADERS = {"User-Agent": _UA, "Referer": "https://quote.eastmoney.com/"}
_NAV_HEADERS = {"User-Agent": _UA, "Referer": "https://fundf10.eastmoney.com/"}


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


def secid(symbol: str) -> str:
    return f"1.{symbol.split('.')[0]}" if symbol.endswith(".SH") else f"0.{symbol.split('.')[0]}"


def fetch_f84(
    symbols: dict[str, str],
    *,
    timeout: float = 8.0,
    interval: float = 0.25,
) -> tuple[dict[str, float], list[str]]:
    """取池内代码的当前份额 (份)。返回 (值, 失败代码)。"""
    values: dict[str, float] = {}
    failed: list[str] = []
    for index, (code, symbol) in enumerate(symbols.items()):
        if index and interval:
            time.sleep(interval)
        try:
            payload = _get_json(
                _PUSH2,
                params={"secid": secid(symbol), "fields": "f57,f58,f84"},
                headers=_F84_HEADERS,
                timeout=timeout,
            )
            data = (payload or {}).get("data") or {}
            value = data.get("f84")
            if isinstance(value, (int, float)) and value > 0:
                values[code] = float(value)
            else:
                failed.append(code)
        except Exception as exc:  # noqa: BLE001 — 单只失败不影响其余
            logger.warning("wide-base: f84 获取失败 %s: %s", code, exc)
            failed.append(code)
    return values, failed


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
