"""实盘只读镜像与自选同步测试（不访问真实网络）。"""

from __future__ import annotations

from datetime import date

import polars as pl
import pytest

from app.config import settings
from app.custom.live_broker.client import BrokerError
from app.custom.live_broker.service import LiveBrokerService
from app.custom.live_broker.settings import load_fees, save_fees
from app.services import watchlist


@pytest.fixture(autouse=True)
def _isolate_data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    return tmp_path


class FakeClient:
    base_url = "http://127.0.0.1:5888"

    def __init__(self, payloads: dict):
        self.payloads = payloads
        self.calls: list[tuple[str, dict]] = []

    def get(self, path: str, **params):
        self.calls.append((path, params))
        value = self.payloads.get((path, params.get("account"))) or self.payloads.get(path)
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise AssertionError(f"unexpected broker call: {path} {params}")
        return value


class FakeRepo:
    def __init__(self):
        self.instruments = pl.DataFrame({
            "code": ["600000", "000001", "510300"],
            "symbol": ["600000.SH", "000001.SZ", "510300.SH"],
        })
        self.etf = pl.DataFrame({
            "code": ["510300"],
            "symbol": ["510300.SH"],
        })
        self.enriched = pl.DataFrame({
            "symbol": ["600000.SH", "000001.SZ", "510300.SH"],
            "date": [date(2026, 11, 5)] * 3,
            "raw_close": [10.0, 5.0, 4.0],
            "prev_close": [9.5, 5.2, 4.1],
        })

    def get_instruments(self):
        return self.instruments

    def get_etf_instruments(self):
        return self.etf

    def get_enriched_latest_asset(self, asset_type, refresh=True):
        return (self.enriched, date(2026, 11, 5)) if asset_type == "stock" else (pl.DataFrame(), None)

    def resolve_asset_type(self, symbol):
        return "etf" if symbol == "510300.SH" else "stock"

    def get_name_map(self, symbols=None):
        return {"600000.SH": "浦发银行", "000001.SZ": "平安银行", "510300.SH": "沪深300ETF"}


def _status(credit: bool = False):
    accounts = ["normal", "track"] + (["collat", "credit"] if credit else [])
    return {"running": True, "status": "success", "accounts": accounts}


def _payloads(*, credit: bool = False):
    payload = {
        "/status": _status(credit),
        ("/positions", "normal"): {
            "assets": {"Zzc": "100000", "Kyzj": "5000"},
            "positions": [
                {"code": "600000", "name": "浦发银行", "holdCount": 1000, "holdCost": 8.0, "availableCount": 800},
                {"code": "510300", "name": "沪深300ETF", "holdCount": 100, "holdCost": 4.5, "availableCount": 100},
            ],
        },
        ("/deals", "normal"): {
            "deals": {"600000": [{"code": "600000", "price": 9.8, "count": 100, "sid": "D1", "tradeType": "B", "time": "2026-11-05"}]}
        },
        ("/orders", "normal"): {
            "orders": [{"code": "600000", "name": "浦发银行", "status": "已报", "tradeType": "B", "price": 9.9, "count": 100, "dealCount": 0, "sid": "O1", "time": "20261105 100000"}]
        },
    }
    if credit:
        payload[("/positions", "collat")] = {
            "assets": {"Zzc": "200000", "Zfz": "50000", "Zjkys": "1200", "Bzjkys": "3000"},
            "positions": [
                {"code": "600000", "name": "浦发银行", "holdCount": 200, "holdCost": 8.0, "availableCount": 200},
                {"code": "000001", "name": "平安银行", "holdCount": 500, "holdCost": 4.0, "availableCount": 500},
            ],
        }
        payload[("/deals", "collat")] = {"deals": {}}
        payload[("/orders", "collat")] = {"orders": []}
    return payload


def _service(payloads, credit: bool = False, now=None):
    return LiveBrokerService(
        FakeRepo(),
        FakeClient(payloads),
        now=now or (lambda: __import__("datetime").datetime(2026, 11, 5, 10, 0)),
    )


def test_overview_maps_positions_deals_orders_and_status():
    service = _service(_payloads())
    result = service.snapshot()

    assert result["status"]["logged_in"] is True
    assert result["status"]["credit_enabled"] is False
    assert [a["account"] for a in result["accounts"]] == ["normal"]
    normal = result["accounts"][0]
    assert normal["total_assets"] == 100000
    assert normal["available_cash"] == 5000

    position = next(p for p in result["positions"] if p["symbol"] == "600000.SH")
    assert position["last_price"] == 10.0
    assert position["market_value"] == 10000
    assert position["pnl"] == 2000
    assert position["day_pnl"] == 500
    assert position["day_pnl_pct"] == pytest.approx(10.0 / 9.5 - 1)
    assert position["price_source"] == "realtime"

    deal = result["deals"][0]
    assert deal["symbol"] == "600000.SH"
    assert deal["side"] == "buy"
    assert deal["amount"] == pytest.approx(980)
    assert deal["date"] == "2026-11-05"

    order = result["orders"][0]
    assert order["symbol"] == "600000.SH"
    assert order["created_at"] == "2026-11-05 10:00:00"
    assert order["filled_qty"] == 0


def test_unresolved_position_stays_visible_with_warning():
    payload = _payloads()
    payload[("/positions", "normal")]["positions"].append({
        "code": "999999", "name": "未知股", "holdCount": 100,
        "holdCost": 1.0, "availableCount": 100,
    })

    result = _service(payload).snapshot()

    row = next(p for p in result["positions"] if p["broker_code"] == "999999")
    assert row["symbol"] is None
    assert row["market_value"] is None
    assert row["pnl"] is None
    assert any(w["code"] == "999999" for w in result["warnings"])


def test_credit_account_merges_collateral_and_financing():
    result = _service(_payloads(credit=True), credit=True).snapshot()

    assert [a["account"] for a in result["accounts"]] == ["normal", "collat"]
    credit = result["accounts"][1]
    assert credit["type"] == "credit_group"
    assert credit["total_assets"] == 150000
    assert credit["available_cash"] == 1200
    assert credit["financing_available"] == 3000
    assert any(p["account"] == "collat" for p in result["positions"])


def test_status_unreachable_is_a_state_not_an_exception():
    service = _service({"/status": BrokerError("broker_not_running", "无法连接 pyphon")})

    status = service.status()
    assert status["reachable"] is False
    assert status["code"] == "broker_not_running"
    assert status["error"] == "无法连接 pyphon"

    with pytest.raises(BrokerError) as exc:
        service.snapshot()
    assert exc.value.code == "broker_not_running"


def test_reads_positions_when_pyphon_reports_closed():
    payloads = _payloads()
    payloads["/status"] = {**_status(), "running": False, "status": "closed"}
    service = _service(payloads)

    status = service.status()
    assert status["running"] is False
    assert status["logged_in"] is True

    result = service.snapshot()

    assert [p["symbol"] for p in result["positions"]] == ["600000.SH", "510300.SH"]


def test_expired_broker_session_is_reported_as_not_logged_in():
    payloads = _payloads()
    payloads[("/positions", "normal")] = {"assets": None, "positions": [], "error": "query failed"}
    service = _service(payloads)

    with pytest.raises(BrokerError) as exc:
        service.snapshot()

    assert exc.value.code == "broker_not_logged_in"


def test_empty_accounts_means_not_logged_in_without_querying_positions():
    service = _service({"/status": {"running": False, "status": "stopped", "accounts": []}})

    with pytest.raises(BrokerError) as exc:
        service.snapshot()

    assert exc.value.code == "broker_not_logged_in"
    assert service.client.calls == [("/status", {})]


def test_fees_default_to_unconfigured_and_validate(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    initial = load_fees()
    assert initial["credit_enabled"] is True
    assert initial["normal"]["configured"] is False
    assert initial["credit"]["configured"] is False

    saved = save_fees({
        "credit_enabled": False,
        "normal": {
            "commission_rate": 0.00025,
            "min_commission": 5,
            "stamp_tax_rate": 0.0005,
            "transfer_fee_rate": 0.00001,
        },
        "credit": {
            "commission_rate": 0.0005,
            "min_commission": 5,
            "stamp_tax_rate": 0.0005,
            "transfer_fee_rate": 0.00001,
        },
    })
    assert saved["credit_enabled"] is False
    assert saved["normal"]["configured"] is True
    assert saved["credit"]["configured"] is True

    loaded = load_fees()
    assert loaded["normal"]["commission_rate"] == 0.00025
    assert loaded["credit"]["commission_rate"] == 0.0005
    assert loaded["normal"]["min_commission"] == 5

    with pytest.raises(ValueError):
        save_fees({"normal": {"commission_rate": -1}})
    with pytest.raises(ValueError):
        save_fees({"normal": {"commission_rate": "0.1"}})


def test_legacy_flat_fees_apply_to_both_accounts(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    path = tmp_path / "user_data" / "live_broker.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        '{"commission_rate": 0.0003, "min_commission": 5, '
        '"stamp_tax_rate": 0.0005, "transfer_fee_rate": 0.00001}',
        encoding="utf-8",
    )

    fees = load_fees()

    assert fees["normal"]["commission_rate"] == 0.0003
    assert fees["credit"]["commission_rate"] == 0.0003
    assert fees["normal"]["configured"] is True


def test_panel_credit_toggle_hides_credit_account(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    save_fees({"credit_enabled": False})

    result = _service(_payloads(credit=True)).snapshot()

    assert result["status"]["credit_enabled"] is False
    assert [account["account"] for account in result["accounts"]] == ["normal"]
    assert all(position["account"] == "normal" for position in result["positions"])


def test_watchlist_sync_dry_run_and_apply(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    watchlist.add("600000.SH", note="keep me")
    service = _service(_payloads(credit=True), credit=True)

    preview = service.sync_watchlist(["normal", "collat"], exclude_funds=True, dry_run=True)
    assert watchlist.list_groups() == []
    normal = next(g for g in preview["groups"] if g["account"] == "normal")
    credit = next(g for g in preview["groups"] if g["account"] == "collat")
    assert normal["group_id"] is None and normal["group_name"] == "实盘·普通"
    assert normal["existing"] == ["600000.SH"] and normal["added"] == []
    assert [c for c in normal["candidates"] if c["matched"]] == [{
        "code": "600000", "symbol": "600000.SH", "name": "浦发银行",
        "matched": True, "already_in_watchlist": True, "is_fund": False,
    }]
    fund = next(c for c in normal["candidates"] if c["symbol"] == "510300.SH")
    assert fund["matched"] is False and fund["reason"] == "基金/ETF 已排除"
    assert credit["added"] == ["000001.SZ"]
    credit_candidates = {row["symbol"]: row for row in credit["candidates"]}
    assert credit_candidates["000001.SZ"]["matched"] is True
    assert credit_candidates["000001.SZ"]["already_in_watchlist"] is False
    assert credit_candidates["600000.SH"]["already_in_watchlist"] is True
    assert {item["symbol"] for item in preview["skipped"]} == {"510300.SH"}
    assert {row["symbol"] for row in watchlist.list_symbols()} == {"600000.SH"}

    applied = service.sync_watchlist(["normal", "collat"], exclude_funds=True, dry_run=False)
    groups = {group["name"]: group["id"] for group in watchlist.list_groups()}
    assert set(groups) == {"实盘·普通", "实盘·信用"}

    rows = {row["symbol"]: row for row in watchlist.list_symbols()}
    assert set(rows) == {"600000.SH", "000001.SZ"}
    assert rows["600000.SH"]["note"] == "keep me"
    assert set(rows["600000.SH"]["group_ids"]) == {groups["实盘·普通"], groups["实盘·信用"]}
    assert rows["000001.SZ"]["group_ids"] == [groups["实盘·信用"]]
    assert all(group["group_id"] for group in applied["groups"])


def test_watchlist_sync_can_include_funds(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    service = _service(_payloads())

    result = service.sync_watchlist(["normal"], exclude_funds=False, dry_run=True)

    normal = result["groups"][0]
    assert set(normal["added"]) == {"600000.SH", "510300.SH"}
    assert result["skipped"] == []


def test_watchlist_sync_skips_credit_when_not_enabled(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    service = _service(_payloads(credit=False))

    result = service.sync_watchlist(["normal", "collat"], exclude_funds=True, dry_run=True)

    assert [g["account"] for g in result["groups"]] == ["normal"]
    assert any(item["account"] == "collat" and "信用" in item["reason"] for item in result["skipped"])
