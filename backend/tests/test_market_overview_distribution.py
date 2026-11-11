"""涨跌分布分桶: 2% 一档 + 平盘 + 涨停/跌停, 互斥且标签为边界值。"""
from app.services.market_overview_builder import _pct_band_rows


def test_distribution_buckets_mutually_exclusive():
    rows = [
        {"change_pct": 0.09},
        {"change_pct": 0.08},   # 8% 归入「8%」档 (含上限)
        {"change_pct": 0.05},
        {"change_pct": 0.03},
        {"change_pct": 0.01},
        {"change_pct": 0.0},
        {"change_pct": -0.01},
        {"change_pct": -0.03},
        {"change_pct": -0.05},
        {"change_pct": -0.09},
        {"change_pct": -0.08},  # -8% 归入「-8%」档 (含下限)
        {"change_pct": 0.10, "signal_limit_up": True},          # 涨停不进 >8%
        {"change_pct": 0.10, "consecutive_limit_ups": 2},       # 连板同样算涨停
        {"change_pct": -0.10, "signal_limit_down": True},       # 跌停不进 <-8%
    ]
    dist = _pct_band_rows(rows)

    assert [d["label"] for d in dist] == [
        "跌停", "<-8%", "-8%", "-6%", "-4%", "-2%", "0%",
        "2%", "4%", "6%", "8%", ">8%", "涨停",
    ]
    assert [d["range"] for d in dist] == [
        "跌停", "<-8%", "-8~-6%", "-6~-4%", "-4~-2%", "-2~0%", "0%",
        "0~2%", "2~4%", "4~6%", "6~8%", ">8%", "涨停",
    ]
    assert [d["count"] for d in dist] == [1] * 12 + [2]
    assert sum(d["count"] for d in dist) == len(rows)


def test_distribution_fake_limit_up_falls_back_to_pct_band():
    dist = _pct_band_rows(
        [{"symbol": "X", "change_pct": 0.09, "signal_limit_up": True}],
        fake_up={"X"},
    )
    counts = {d["label"]: d["count"] for d in dist}
    assert counts["涨停"] == 0
    assert counts[">8%"] == 1
