"""搜索全部记录：营业额、支出、银行收入、现金存入银行、工资、工时、资金记录。
多个关键字用空格分隔，必须全部命中（不区分大小写）；可搜日期（02.11.2026 / 2026-11-02）、类别、备注、
类型、金额（1.331,23 / 1331,23 / 1331.23）、工人姓名。"""
from datetime import date as _date

from . import bankimport as B
from .db import CHANNELS
from .i18n import fmt_eur
from .search import amount_forms


def _hay(date_iso, text, cents_list, source):
    parts = [source, text, date_iso or ""]
    if date_iso and len(date_iso) >= 10:
        parts.append(f"{date_iso[8:10]}.{date_iso[5:7]}.{date_iso[:4]}")
    for c in cents_list:
        if c:
            parts += amount_forms(c)
    return "\n".join(parts).casefold()


def search_all(db, tr, query: str) -> list:
    """返回 [{source, label, date, text, cents}]，按日期排序。source 用来在主界面跳转。"""
    words = query.casefold().split()
    if not words:
        return []
    out = []

    def add(source, d, text, cents, amounts):
        label = tr("src_" + source)
        if all(w in _hay(d, text, amounts, label) for w in words):
            out.append({"source": source, "label": label, "date": d or "", "text": text, "cents": cents})

    for r in db.conn.execute("SELECT * FROM revenue ORDER BY date"):
        parts = [f"{tr(c)} {fmt_eur(r[c])}" for c in CHANNELS if r[c]]
        text = "; ".join(parts) + (f" | {r['note']}" if r["note"] else "")
        add("rev", r["date"], text, sum(r[c] for c in CHANNELS), [r[c] for c in CHANNELS] + [sum(r[c] for c in CHANNELS)])
    for r in db.conn.execute("SELECT * FROM expenses ORDER BY date, id"):
        pm = tr("pm_bank") if (r["method"] or "cash") == "bank" else tr("pm_cash")
        add("exp", r["date"], f"{r['category']} | {r['note']} | {pm}", r["amount"], [r["amount"]])
    for r in db.conn.execute("SELECT * FROM platform_payouts ORDER BY date, id"):
        kind = tr("inc_" + r["channel"]) if r["channel"] in B.INCOME_TYPES else r["channel"]
        add("inc", r["date"], f"{kind} | {r['note']}", r["amount"], [r["amount"]])
    for r in db.conn.execute("SELECT * FROM cash_moves ORDER BY date, id"):
        add("cash", r["date"], r["note"] or tr("fd_deposit"), r["amount"], [r["amount"]])
    for r in db.conn.execute(
            "SELECT p.*, w.name FROM payroll_months p JOIN workers w ON w.id=p.worker_id ORDER BY p.ym, w.name"):
        text = (f"{r['name']} {r['ym']}: {tr('pay_transfer')} {fmt_eur(r['transfer'])}; {tr('pay_cashamt')} {fmt_eur(r['cash'])}"
                f"; {tr('pay_mgmt')} {fmt_eur(r['mgmt_fee'])}")
        add("pay", r["ym"] + "-01", text, r["transfer"] + r["cash"], [r["transfer"], r["cash"], r["manual_amount"], r["mgmt_fee"]])
    for r in db.conn.execute(
            "SELECT e.*, w.name FROM work_entries e JOIN workers w ON w.id=e.worker_id ORDER BY e.date, w.name"):
        text = f"{r['name']} {r['start'] // 60:02d}:{r['start'] % 60:02d}–{r['end'] // 60:02d}:{r['end'] % 60:02d} ({r['minutes'] / 60:.2f} h)"
        add("work", r["date"], text, None, [])
    for r in db.conn.execute("SELECT * FROM month_funds ORDER BY month"):
        bits = []
        for k, lab in (("open_cash", "fu_open_cash"), ("open_bank", "fu_open_bank"), ("close_cash", "fu_real_cash"), ("close_bank", "fu_real_bank")):
            if r[k] is not None:
                bits.append(f"{tr(lab)} {fmt_eur(r[k])}")
        if r["adjust_note"]:
            bits.append(r["adjust_note"])
        if bits:
            add("funds", r["month"] + "-01", f"{r['month']}: " + "; ".join(bits), None,
                [r[k] for k in ("open_cash", "open_bank", "close_cash", "close_bank") if r[k] is not None])
    out.sort(key=lambda x: (x["date"], x["source"]))
    return out
