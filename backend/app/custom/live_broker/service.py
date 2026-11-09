"""实盘只读快照与自选同步。请求到达时才访问 pyphon，不缓存、不轮询。

持仓/成本/可卖以券商为准，现价取面板 enriched 的 raw_close。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import date
from typing import Any

from app.market_time import cn_now
from app.services import watchlist

from .client import BrokerClient, BrokerError
from .settings import load_fees

logger = logging.getLogger(__name__)

_ASSET_LABELS = {"normal": "普通账户", "collat": "信用账户"}
_WATCHLIST_GROUPS = {"normal": "实盘·普通", "collat": "实盘·信用"}
_FUND_TOKENS = ("ETF", "LOF", "基金")


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _asset_account(account: str, assets: dict, as_of: str) -> dict:
    if account == "normal":
        return {
            "account": "normal",
            "type": "normal",
            "label": _ASSET_LABELS["normal"],
            "total_assets": _number(assets.get("Zzc")),
            "available_cash": _number(assets.get("Kyzj")),
            "financing_available": None,
            "total_liabilities": None,
            "currency": "CNY",
            "as_of": as_of,
        }
    total = _number(assets.get("Zzc"))
    liabilities = _number(assets.get("Zfz"))
    return {
        "account": "collat",
        "type": "credit_group",
        "label": _ASSET_LABELS["collat"],
        "total_assets": total - liabilities if total is not None and liabilities is not None else total,
        "available_cash": _number(assets.get("Zjkys")),
        "financing_available": _number(assets.get("Bzjkys")),
        "total_liabilities": liabilities,
        "currency": "CNY",
        "as_of": as_of,
    }


def _split_datetime(value: Any) -> tuple[str | None, str | None]:
    text = str(value or "").strip()
    if not text:
        return None, None
    if " " in text:
        day, clock = text.split(" ", 1)
    else:
        day, clock = text, ""
    digits = day.replace("-", "")
    if len(digits) == 8 and digits.isdigit():
        day = f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    if len(clock) == 6 and clock.isdigit():
        clock = f"{clock[:2]}:{clock[2:4]}:{clock[4:]}"
    return day or None, clock or None


def _side(trade_type: Any) -> str:
    if trade_type == "B":
        return "buy"
    if trade_type == "S":
        return "sell"
    return "other"


class LiveBrokerService:
    def __init__(
        self,
        repo: Any,
        client: BrokerClient,
        *,
        now: Callable[[], Any] | None = None,
    ) -> None:
        self.repo = repo
        self.client = client
        self._now = now or cn_now

    def status(self) -> dict:
        as_of = self._now().isoformat(timespec="seconds")
        result: dict = {
            "configured": True,
            "url": self.client.base_url,
            "reachable": False,
            "running": False,
            "status": "stopped",
            "accounts": [],
            "logged_in": False,
            "credit_enabled": False,
            "as_of": as_of,
            "code": None,
            "error": None,
        }
        try:
            payload = self.client.get("/status")
        except BrokerError as exc:
            result.update(code=exc.code, error=exc.message)
            return result

        accounts = [str(item) for item in payload.get("accounts") or [] if item]
        running = bool(payload.get("running"))
        broker_credit = "collat" in accounts or "credit" in accounts
        result.update(
            reachable=True,
            running=running,
            status=str(payload.get("status") or ("running" if running else "stopped")),
            accounts=accounts,
            # running 只是 pyphon 的盘中调度状态：收盘后仍能凭会话查券商；
            # 账户在登录成功后才装载，所以用 normal 是否存在判断登录态。
            logged_in="normal" in accounts,
            # 面板开关与券商账户同时具备才读写信用账户。
            credit_enabled=broker_credit and load_fees()["credit_enabled"],
        )
        return result

    def _require_assets(self, account: str, payload: dict) -> None:
        """券商查询失败（会话过期等）时 pyphon 返回 assets=None，不能当成空仓。"""
        if not payload.get("assets"):
            raise BrokerError(
                "broker_not_logged_in",
                f"{_ASSET_LABELS.get(account, account)}查询失败，券商登录可能已过期，请在 pyphon 重新登录",
            )

    def _code_map(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        getters = (
            getattr(self.repo, "get_instruments", None),
            getattr(self.repo, "get_etf_instruments", None),
        )
        for getter in getters:
            if not callable(getter):
                continue
            try:
                frame = getter()
            except Exception:  # noqa: BLE001 — 主数据不可用不该让持仓快照整体失败
                logger.warning("live broker: instruments unavailable", exc_info=True)
                continue
            if frame is None or getattr(frame, "is_empty", lambda: True)():
                continue
            columns = set(frame.columns)
            if "symbol" not in columns:
                continue
            if "code" in columns:
                pairs = frame.select(["code", "symbol"]).iter_rows()
                for code, symbol in pairs:
                    mapping.setdefault(str(code).strip().zfill(6), str(symbol))
            else:
                for symbol in frame["symbol"].to_list():
                    mapping.setdefault(str(symbol).split(".", 1)[0], str(symbol))
        return mapping

    def _prices(self, symbols: set[str]) -> dict[str, dict]:
        prices: dict[str, dict] = {}
        if not symbols:
            return prices
        today = self._now().date()
        getter = getattr(self.repo, "get_enriched_latest_asset", None)
        fallback = not callable(getter)
        for asset in ("stock", "etf"):
            if fallback and asset != "stock":
                break
            try:
                if callable(getter):
                    frame, frame_date = getter(asset, refresh=False)
                elif callable(getattr(self.repo, "get_enriched_latest", None)):
                    frame, frame_date = self.repo.get_enriched_latest()
                else:
                    break
            except Exception:  # noqa: BLE001 — 行情不可用只降级为无现价
                logger.warning("live broker: enriched %s unavailable", asset, exc_info=True)
                continue
            if frame is None or getattr(frame, "is_empty", lambda: True)():
                continue
            columns = [name for name in ("symbol", "date", "raw_close", "close", "prev_close") if name in frame.columns]
            if "symbol" not in columns:
                continue
            for row in frame.select(columns).iter_rows():
                item = dict(zip(columns, row, strict=True))
                symbol = item.get("symbol")
                if symbol not in symbols:
                    continue
                last = _number(item.get("raw_close"))
                if last is None:
                    last = _number(item.get("close"))
                price_date = item.get("date") if isinstance(item.get("date"), date) else frame_date
                prices[symbol] = {
                    "last_price": last,
                    "prev_close": _number(item.get("prev_close")),
                    "price_date": price_date.isoformat() if price_date else None,
                    "price_source": "realtime" if price_date == today else "daily",
                }
        return prices

    def _positions(
        self,
        account: str,
        payload: dict,
        code_map: dict[str, str],
        prices: dict[str, dict],
        as_of: str,
        warnings: list[dict],
    ) -> tuple[list[dict], set[str]]:
        rows: list[dict] = []
        symbols: set[str] = set()
        for raw in payload.get("positions") or []:
            code = str(raw.get("code") or "").strip()
            name = str(raw.get("name") or "")
            symbol = code_map.get(code)
            qty = int(_number(raw.get("holdCount")) or 0)
            if qty <= 0:
                continue
            cost = _number(raw.get("holdCost"))
            if not symbol:
                warnings.append({"account": account, "code": code, "name": name, "reason": "面板未收录该代码，无法加入自选"})
                # 未收录也要留在持仓表里，warning 才能挂到具体个股。
                rows.append({
                    "account": account,
                    "symbol": None,
                    "broker_code": code,
                    "name": name,
                    "qty": qty,
                    "available_qty": int(_number(raw.get("availableCount")) or 0),
                    "cost_price": cost,
                    "last_price": None,
                    "prev_close": None,
                    "market_value": None,
                    "pnl": None,
                    "pnl_pct": None,
                    "day_pnl": None,
                    "day_pnl_pct": None,
                    "price_source": None,
                    "price_date": None,
                    "as_of": as_of,
                })
                continue
            symbols.add(symbol)
            price = prices.get(symbol, {})
            last = price.get("last_price")
            prev = price.get("prev_close")
            market_value = qty * last if last is not None else None
            pnl = qty * (last - cost) if last is not None and cost is not None else None
            pnl_pct = (last / cost - 1) if last is not None and cost not in (None, 0) else None
            day_pnl = qty * (last - prev) if last is not None and prev is not None else None
            day_pnl_pct = (last / prev - 1) if last is not None and prev not in (None, 0) else None
            if last is None:
                warnings.append({"account": account, "code": code, "name": name, "reason": "暂无面板最新价，盈亏不可用"})
            if not name:
                name_map = getattr(self.repo, "get_name_map", None)
                name = (name_map([symbol]) if callable(name_map) else {}).get(symbol) or ""
            rows.append({
                "account": account,
                "symbol": symbol,
                "broker_code": code,
                "name": name,
                "qty": qty,
                "available_qty": int(_number(raw.get("availableCount")) or 0),
                "cost_price": cost,
                "last_price": last,
                "prev_close": prev,
                "market_value": market_value,
                "pnl": pnl,
                "pnl_pct": pnl_pct,
                "day_pnl": day_pnl,
                "day_pnl_pct": day_pnl_pct,
                "price_source": price.get("price_source"),
                "price_date": price.get("price_date"),
                "as_of": as_of,
            })
        return rows, symbols

    def _deals(self, account: str, payload: dict, code_map: dict[str, str]) -> list[dict]:
        raw = payload.get("deals")
        items: list[tuple[str, dict]] = []
        if isinstance(raw, dict):
            for code, values in raw.items():
                for value in values or []:
                    if isinstance(value, dict):
                        items.append((str(code or value.get("code") or ""), value))
        elif isinstance(raw, list):
            for value in raw:
                if isinstance(value, dict):
                    items.append((str(value.get("code") or ""), value))
        rows: list[dict] = []
        for code, value in items:
            symbol = code_map.get(code) if code else None
            day, clock = _split_datetime(value.get("time"))
            price = _number(value.get("price"))
            qty = int(_number(value.get("count")) or 0)
            rows.append({
                "account": account,
                "date": day,
                "time": clock,
                "symbol": symbol,
                "broker_code": code or None,
                "side": _side(value.get("tradeType")),
                "qty": qty,
                "price": price,
                "amount": price * qty if price is not None else None,
                "broker_sid": value.get("sid"),
                "source": "broker",
            })
        return rows

    def _orders(self, account: str, payload: dict, code_map: dict[str, str]) -> list[dict]:
        rows: list[dict] = []
        for value in payload.get("orders") or []:
            code = str(value.get("code") or "").strip()
            day, clock = _split_datetime(value.get("time"))
            rows.append({
                "account": account,
                "broker_sid": value.get("sid"),
                "symbol": code_map.get(code),
                "broker_code": code or None,
                "name": value.get("name"),
                "side": _side(value.get("tradeType")),
                "qty": int(_number(value.get("count")) or 0),
                "filled_qty": int(_number(value.get("dealCount")) or 0),
                "price": _number(value.get("price")),
                "status": value.get("status"),
                "created_at": " ".join(part for part in (day, clock) if part) or None,
                "source": "broker",
            })
        return rows

    def snapshot(self, *, include_deals: bool = True, include_orders: bool = True) -> dict:
        status = self.status()
        if not status["reachable"]:
            raise BrokerError(status["code"] or "broker_unreachable", status["error"] or "pyphon 不可达")
        if "normal" not in status["accounts"]:
            raise BrokerError("broker_not_logged_in", "pyphon 交易系统未登录，请先登录券商")

        accounts = ["normal"] + (["collat"] if status["credit_enabled"] else [])
        code_map = self._code_map()
        warnings: list[dict] = []
        positions_raw: dict[str, dict] = {}
        for account in accounts:
            payload = self.client.get("/positions", account=account)
            self._require_assets(account, payload)
            positions_raw[account] = payload

        all_symbols = {
            code_map[str(raw.get("code") or "").strip()]
            for payload in positions_raw.values()
            for raw in payload.get("positions") or []
            if str(raw.get("code") or "").strip() in code_map
        }
        prices = self._prices(all_symbols)

        as_of = self._now().isoformat(timespec="seconds")
        cards: list[dict] = []
        positions: list[dict] = []
        for account, payload in positions_raw.items():
            cards.append(_asset_account(account, payload.get("assets") or {}, as_of))
            rows, _ = self._positions(account, payload, code_map, prices, as_of, warnings)
            positions.extend(rows)

        deals: list[dict] = []
        orders: list[dict] = []
        if include_deals:
            for account in accounts:
                deals.extend(self._deals(account, self.client.get("/deals", account=account), code_map))
        if include_orders:
            for account in accounts:
                orders.extend(self._orders(account, self.client.get("/orders", account=account), code_map))

        return {
            "status": status,
            "accounts": cards,
            "positions": positions,
            "deals": deals,
            "orders": orders,
            "warnings": warnings,
            "fees": load_fees(),
            "estimated": True,
            "as_of": as_of,
        }

    def sync_watchlist(self, accounts: list[str], *, exclude_funds: bool, dry_run: bool) -> dict:
        status = self.status()
        if not status["reachable"]:
            raise BrokerError(status["code"] or "broker_unreachable", status["error"] or "pyphon 不可达")
        if "normal" not in status["accounts"]:
            raise BrokerError("broker_not_logged_in", "pyphon 交易系统未登录，请先登录券商")

        code_map = self._code_map()
        existing_symbols = {str(row["symbol"]) for row in watchlist.list_symbols()}
        groups = {str(group["name"]): group for group in watchlist.list_groups()}
        plans: list[dict] = []
        skipped: list[dict] = []
        new_groups: dict[str, set[str]] = {}

        enabled = {"normal"} | ({"collat"} if status["credit_enabled"] else set())
        for account in accounts:
            if account not in enabled:
                skipped.append({
                    "account": account,
                    "code": None,
                    "symbol": None,
                    "name": None,
                    "reason": "未启用信用账户（面板设置或券商账户）",
                })
                continue
            group_name = _WATCHLIST_GROUPS[account]
            group = groups.get(group_name)
            if group is None and not dry_run:
                try:
                    _, created = watchlist.create_group(group_name)
                    group = created
                    groups[group_name] = created
                except ValueError:
                    # 并发或历史数据导致名称已存在时复用现有分组。
                    group = next((g for g in watchlist.list_groups() if g["name"] == group_name), None)
            plan = {
                "account": account,
                "group_id": group["id"] if group else None,
                "group_name": group_name,
                "added": [],
                "existing": [],
                "candidates": [],
            }

            payload = self.client.get("/positions", account=account)
            self._require_assets(account, payload)
            for raw in payload.get("positions") or []:
                code = str(raw.get("code") or "").strip()
                name = str(raw.get("name") or "")
                symbol = code_map.get(code)
                if not symbol:
                    reason = "面板未收录该代码，无法加入自选"
                    skipped.append({"account": account, "code": code, "symbol": None, "name": name, "reason": reason})
                    plan["candidates"].append({
                        "code": code, "symbol": None, "name": name,
                        "matched": False, "already_in_watchlist": False, "is_fund": False, "reason": reason,
                    })
                    continue
                if int(_number(raw.get("holdCount")) or 0) <= 0:
                    continue
                is_fund = self._is_fund(symbol, name)
                if exclude_funds and is_fund:
                    reason = "基金/ETF 已排除"
                    skipped.append({"account": account, "code": code, "symbol": symbol, "name": name, "reason": reason})
                    plan["candidates"].append({
                        "code": code, "symbol": symbol, "name": name,
                        "matched": False, "already_in_watchlist": symbol in existing_symbols,
                        "is_fund": True, "reason": reason,
                    })
                    continue
                if symbol in existing_symbols:
                    plan["existing"].append(symbol)
                    if not dry_run and group:
                        watchlist.add_to_group(symbol, group["id"])
                else:
                    plan["added"].append(symbol)
                    if group:
                        new_groups.setdefault(symbol, set()).add(group["id"])
                plan["candidates"].append({
                    "code": code, "symbol": symbol, "name": name,
                    "matched": True, "already_in_watchlist": symbol in existing_symbols,
                    "is_fund": is_fund,
                })
            plans.append(plan)

        if not dry_run:
            for symbol, group_ids in new_groups.items():
                watchlist.add_batch([symbol], group_ids=sorted(group_ids))

        return {"dry_run": dry_run, "groups": plans, "skipped": skipped}

    def _is_fund(self, symbol: str, name: str) -> bool:
        try:
            asset_type = self.repo.resolve_asset_type(symbol)
        except Exception:  # noqa: BLE001 — 解析失败按股票处理
            asset_type = "stock"
        if asset_type in ("etf", "index"):
            return True
        upper = name.upper()
        return any(token in upper for token in _FUND_TOKENS)
