"""支出关键字搜索（纯函数，便于核对）。

多个关键字用空格分隔，必须全部命中（不区分大小写）。每个关键字可以命中：
日期（02.11.2026 或 2026-11-02）、类别、备注、金额（1.331,23 / 1331,23 / 1331.23）。
"""


def amount_forms(cents: int):
    euros, c = divmod(abs(int(cents)), 100)
    return [f"{euros:,}".replace(",", ".") + f",{c:02d}", f"{euros},{c:02d}", f"{euros}.{c:02d}"]


def haystack(date_iso: str, category: str, note: str, cents: int) -> str:
    y, m, d = date_iso[:4], date_iso[5:7], date_iso[8:10]
    parts = [f"{d}.{m}.{y}", date_iso, category or "", note or "", *amount_forms(cents)]
    return "\n".join(parts).casefold()


def matches(row, query: str) -> bool:
    words = query.casefold().split()
    if not words:
        return True
    hay = haystack(row["date"], row["category"], row["note"], row["amount"])
    return all(w in hay for w in words)
