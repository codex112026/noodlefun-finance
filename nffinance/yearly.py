"""全年收支与结余（纯计算，界面和 PDF 共用）。"""
from . import payroll as P


def year_overview(db, y: int, basis: str) -> dict:
    """返回每月收入 / 支出（含工资）/ 其中工资 / 节余 / 累计节余，以及全年按渠道、按类别的合计。
    工资按 basis 计入：'payable' 应付，'paid' 实付。"""
    inc, exp = db.revenue_by_month(y), db.expense_by_month(y)
    months, cum = [], 0
    for m in range(1, 13):
        pay = P.payroll_expense(P.month_rows(db, y, m), basis)
        income = inc.get(m, 0)
        expense = exp.get(m, 0) + pay
        bal = income - expense
        cum += bal
        months.append({"m": m, "income": income, "expense": expense, "payroll": pay, "balance": bal, "cum": cum})
    tot = {k: sum(x[k] for x in months) for k in ("income", "expense", "payroll", "balance")}
    return {"months": months, "total": tot, "channels": db.revenue_channel_totals(y),
            "categories": db.expense_category_totals(y), "payroll_total": tot["payroll"]}
