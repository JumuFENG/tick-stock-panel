"""面板侧实盘配置：连接地址写 secrets_store，费率与信用开关写 user_data。"""

from __future__ import annotations

import json
import math

from app import secrets_store
from app.config import settings
from app.services.fs_utils import atomic_write_text

FEE_FIELDS = ("commission_rate", "min_commission", "stamp_tax_rate", "transfer_fee_rate")
ACCOUNTS = ("normal", "credit")


def _fees_path():
    path = settings.data_dir / "user_data" / "live_broker.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _empty_fees() -> dict:
    return {field: None for field in FEE_FIELDS}


def _configured(fees: dict) -> dict:
    return {**fees, "configured": all(fees[field] is not None for field in FEE_FIELDS)}


def _parse_fees(payload: dict | None, label: str) -> dict:
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError(f"{label}费率必须是对象")
    fees = _empty_fees()
    for field in FEE_FIELDS:
        value = payload.get(field)
        if value is None or value == "":
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{label} {field} 必须是数字")
        number = float(value)
        if not math.isfinite(number) or number < 0 or (field != "min_commission" and number > 1):
            limit = "大于等于 0" if field == "min_commission" else "在 0 到 1 之间"
            raise ValueError(f"{label} {field} 必须{limit}")
        fees[field] = number
    return fees


def _safe_fees(payload, label: str) -> dict:
    # 手工改坏的费率不应让状态/持仓接口整体失败。
    try:
        return _parse_fees(payload, label)
    except ValueError:
        return _empty_fees()


def load_fees() -> dict:
    try:
        saved = json.loads(_fees_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}

    if "normal" in saved or "credit" in saved:
        normal_src = saved.get("normal")
        credit_src = saved.get("credit")
    else:
        # 旧版单账户费率：视为两个账户相同，避免升级后配置丢失。
        normal_src = credit_src = saved
    normal = _safe_fees(normal_src, "普通账户")
    credit = _safe_fees(credit_src, "信用账户")
    enabled = saved.get("credit_enabled")
    return {
        "credit_enabled": enabled if isinstance(enabled, bool) else True,
        "normal": _configured(normal),
        "credit": _configured(credit),
    }


def save_fees(payload: dict) -> dict:
    enabled = payload.get("credit_enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("credit_enabled 必须是布尔值")
    normal = _parse_fees(payload.get("normal"), "普通账户")
    credit = _parse_fees(payload.get("credit"), "信用账户")
    atomic_write_text(
        _fees_path(),
        json.dumps(
            {"credit_enabled": enabled, "normal": normal, "credit": credit},
            ensure_ascii=False,
            indent=2,
        ),
    )
    return {
        "credit_enabled": enabled,
        "normal": _configured(normal),
        "credit": _configured(credit),
    }


def save_url(url: str) -> None:
    data = secrets_store.load()
    data["live_broker_url"] = url
    secrets_store.save(data)
