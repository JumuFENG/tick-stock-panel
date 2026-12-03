"""宽基 ETF 标的池与分类。

上游 national-team-etf-flow 的 CAT_MAP 是唯一参照, 但上游只在首次导入份额时
被读一次; 之后分类随本扩展维护。新增标的时必须同步这里, 否则页面归入「未分类」。
"""

from __future__ import annotations

CATEGORIES: dict[str, tuple[str, ...]] = {
    "沪深300": ("159919", "510300", "510310", "510330", "515330"),
    "中证A500": ("159338", "159351", "159352", "159361", "512050", "563220", "563360", "563800"),
    "中证1000": ("159629", "159633", "159845", "512100", "560010"),
    "中证500": ("159922", "510500", "512500"),
    "创业板": ("159915", "159952", "159977", "159949"),
    "科创板50": ("588000", "588050", "588080"),
    "上证50": ("510050", "510100"),
    "上证180": ("510180",),
    "上证180金融": ("510230",),
    "深证100": ("159901",),
    "中证800": ("515800",),
    "MSCI中国A50": ("560050",),
}

CODE_CATEGORY: dict[str, str] = {
    code: category for category, codes in CATEGORIES.items() for code in codes
}
ALL_CODES: tuple[str, ...] = tuple(CODE_CATEGORY)
UNKNOWN_CATEGORY = "未分类"


def category_of(code: str) -> str:
    return CODE_CATEGORY.get(code, UNKNOWN_CATEGORY)
