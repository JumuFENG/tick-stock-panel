"""当日场内估算 — 二阶段实现, 一期只有占位。

口径见 docs/wide-base-flow-plan.md §6。这里刻意不写半成品公式:
`compute()` 固定返回 not_implemented, 页面据此渲染占位卡, 不显示任何数字。
"""

from __future__ import annotations


def compute(rows, snapshot) -> dict:
    return {"status": "not_implemented"}
