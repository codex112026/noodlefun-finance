"""全年收支与结余（纯计算，界面和 PDF 共用）。按每月的口径（现金流 / 毛额）汇总，和月报一致。"""
from . import analysis as A
from . import payroll as P
from .db import CHANNELS


def year_overview(db, y: int, basis: str) -> dict:
    """返回每月收入 / 支出（含工资）/ 其中工资 / 节余 / 累计节余，以及全年按渠道、按类别的合计。
    工资按 basis 计入：'payable' 应付，'paid' 实付。"""
    months, cum = [], 0
    channels = {c: 0 for c in CHANNELS}
    cats = {}
    for m in range(1, 13):
        s = A.month_summary(db, y, m)
        pay = P.payroll_expense(s["prow"], basis)
        income = s["income"]
        expense = s["regular"] + pay + s["commission"]
        bal = income - expense
        cum += bal
        months.append({"m": m, "income": income, "expense": expense, "payroll": pay, "balance": bal, "cum": cum})
        for c, v in s["channels"].items():
            channels[c] = channels.get(c, 0) + v
        for k, v in s["cats"].items():
            cats[k] = cats.get(k, 0) + v
    tot = {k: sum(x[k] for x in months) for k in ("income", "expense", "payroll", "balance")}
    return {"months": months, "total": tot, "channels": channels, "categories": dict(sorted(cats.items())),
            "payroll_total": tot["payroll"], "mode": db.get_setting("report_basis", "cash")}
