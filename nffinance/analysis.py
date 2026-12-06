"""月度汇总 / 资金结余 / 成本利润（纯计算，界面和 PDF 共用，便于核对）。

约定：金额全部为整数分。
- 营业额 = 手工录入的每日营业额（外卖平台保留毛额）。
- 平台佣金及差额 = 平台毛额 − 银行流水里的实际到账（只统计本月有到账记录的平台）。
- 资金口径的结果 = 营业额 − 支出 − 平台佣金及差额 − 工资「实付」（工资不管显示口径，资金一律按实际付出算）。
"""
from . import payroll as P
from .db import CHANNELS

PLATFORMS = ("lieferando", "foodora", "wolt")
GROUPS = ("food", "labor", "fixed", "other")
# 类别名里含这些词时的默认分组（用户可在「成本利润」页改；未改过的类别才用默认）
_DEFAULT_KW = (
    ("food", ("采购", "面条", "食材", "进货", "einkauf", "ware")),
    ("labor", ("工资", "社保", "用人", "lohn", "ögk", "kommst", "sozial")),
    ("fixed", ("房租", "电费", "gas", "煤气", "网络", "保险", "会计", "许可", "手续费", "水费", "miete", "strom", "versicherung", "internet")),
)


def default_group(cat: str) -> str:
    c = cat.lower()
    for g, kws in _DEFAULT_KW:
        if any(k in c for k in kws):
            return g
    return "other"


def cat_totals(exps) -> dict:
    out = {}
    for e in exps:
        out[e["category"]] = out.get(e["category"], 0) + e["amount"]
    return dict(sorted(out.items()))


def platform_gap(db, y, m, ch_totals) -> dict:
    """{渠道: {gross, payout, gap}}，只含本月有银行到账记录的平台（没导入银行流水的平台不算，避免把全部毛额当佣金）。"""
    pay = db.platform_payout_totals(y, m)
    return {c: {"gross": ch_totals[c], "payout": pay[c], "gap": ch_totals[c] - pay[c]} for c in PLATFORMS if c in pay}


def month_summary(db, y, m) -> dict:
    """report_basis（设置）：'cash' = 现金流口径（默认）：收入 = 实际到手 —— 现金取录入，刷卡 / 外卖平台取银行实际到账，
    没有导入银行到账记录的渠道按 0 计并列入 missing；'gross' = 营业额口径：收入 = 录入的毛额，平台差额另计为支出。"""
    rows, exps = db.revenues_in_month(y, m), db.expenses_in_month(y, m)
    gross = {c: sum(r[c] for r in rows) for c in CHANNELS}
    mode = db.get_setting("report_basis", "cash")
    pay_in = db.platform_payout_totals(y, m)                 # 按销售归属月份：本月销售的真实到手
    pay_recv = db.platform_payout_totals(y, m, by="date")    # 按银行到账日期：本月银行里实际收到的钱
    missing = []
    if mode == "cash":
        ch = {}
        for c in CHANNELS:
            if c == "cash" or c in PLATFORMS:
                ch[c] = gross[c]                      # 现金、外卖平台：录入的营业额（平台抽成另列为支出）
            else:
                ch[c] = pay_in.get(c, 0)              # 刷卡：银行结算实际到账（已扣手续费）
                if c not in pay_in and gross[c]:
                    missing.append(c)
        missing += [c for c in PLATFORMS if gross[c] and c not in pay_in]
    else:
        ch = dict(gross)
    income = sum(ch.values())
    if mode == "cash":
        recv = {c: (gross[c] if c == "cash" else pay_recv.get(c, 0)) for c in CHANNELS}
    else:
        recv = dict(ch)
    income_received = sum(recv.values())
    basis = db.get_setting("payroll_basis", "payable")
    prow = P.month_rows(db, y, m)
    pay_total = P.payroll_expense(prow, basis)
    pay_paid = P.payroll_expense(prow, "paid")
    gap = platform_gap(db, y, m, gross)                      # 毛额 vs 到账（现金流口径下仅供参考）
    commission = sum(v["gap"] for v in gap.values())         # 平台抽成 = 平台营业额（录入）− 到账（按销售所属月份）
    regular = sum(e["amount"] for e in exps)
    total_exp = regular + pay_total + commission
    return {"mode": mode, "gross_channels": gross, "gross_income": sum(gross.values()), "missing": missing,
            "channels": ch, "income": income, "received_channels": recv, "income_received": income_received, "exps": exps, "cats": cat_totals(exps), "regular": regular,
            "basis": basis, "prow": prow, "pay_total": pay_total, "pay_paid": pay_paid,
            "pay_cash": sum(r["cash"] for _w, r in prow), "gap": gap, "commission": commission,
            "timing": (income_received - (income - commission)) if mode == "cash" else 0,
            "total_expenses": total_exp, "profit": income - total_exp}


# ------------------------------------------------------------------ 资金：现金 / 银行
def _ym_key(y, m):
    return f"{y}-{m:02d}"


def prev_ym(y, m):
    return (y - 1, 12) if m == 1 else (y, m - 1)


def funds(db, y, m, _depth=0) -> dict:
    """某月的资金情况。期初：mode=manual 用手动输入；mode=software 用上个月的期末（上个月没有资金记录则缺失）。
    期末：软件计算（期初 + 本月资金口径结果；现金 = 期初现金 + 现金营业额 − 现金工资 − 存入银行，银行 = 总额 − 现金）；
    手动填了现金盘点 / 银行实际余额时，以手动值为准（采用值），并给出与软件计算的差额。"""
    rec = db.get_funds(_ym_key(y, m))
    s = month_summary(db, y, m)
    mode = rec["mode"] if rec else "software"
    opening = None
    if mode == "manual":
        if rec["open_cash"] is not None or rec["open_bank"] is not None:
            opening = {"cash": rec["open_cash"] or 0, "bank": rec["open_bank"] or 0}
    elif _depth < 36:
        py, pm = prev_ym(y, m)
        if db.get_funds(_ym_key(py, pm)) is not None:
            pf = funds(db, py, pm, _depth + 1)
            if pf["used"] is not None:
                opening = {"cash": pf["used"]["cash"], "bank": pf["used"]["bank"]}
    # 资金口径：本月银行 / 现金里实际收到的钱（含上月销售本月才到账的）− 实际付出
    # （现金流口径下 income_received 已是到账金额，平台抽成不能再扣一次）
    result = s["income_received"] - s["regular"] - (s["commission"] if s["mode"] == "gross" else 0) - s["pay_paid"]
    deposits = db.cash_moves_total(y, m) + (rec["deposit_adj"] if rec else 0)
    out = {"mode": mode, "summary": s, "result_cash_basis": result, "deposits": deposits,
           "opening": opening, "calc": None, "used": None, "model_gap": None, "bank_gap": None,
           "rec": rec}
    if opening is None:
        return out
    open_total = opening["cash"] + opening["bank"]
    total_calc = open_total + result
    cash_calc = opening["cash"] + s["channels"]["cash"] - s["pay_cash"] - deposits
    out["calc"] = {"cash": cash_calc, "bank": total_calc - cash_calc, "total": total_calc}
    cash_used = rec["close_cash"] if rec and rec["close_cash"] is not None else cash_calc
    bank_used = rec["close_bank"] if rec and rec["close_bank"] is not None else total_calc - cash_used
    out["used"] = {"cash": cash_used, "bank": bank_used, "total": cash_used + bank_used,
                   "cash_manual": bool(rec and rec["close_cash"] is not None),
                   "bank_manual": bool(rec and rec["close_bank"] is not None)}
    out["model_gap"] = out["used"]["total"] - total_calc          # 采用值 − 软件计算：未记录的收支 / 在途款项
    out["change"] = out["used"]["total"] - open_total             # 本月资金实际变化
    return out


# ------------------------------------------------------------------ 成本与利润
def profit(db, y, m, target_margin: float = 0.0) -> dict:
    s = month_summary(db, y, m)
    mapping = db.category_groups()
    g = {k: 0 for k in GROUPS}
    by_cat = []
    for cat, v in s["cats"].items():
        grp = mapping.get(cat) or default_group(cat)
        g[grp] += v
        by_cat.append((cat, grp, v))
    rec = db.get_funds(_ym_key(y, m))
    adjust = rec["adjust"] if rec else 0
    R, C = s["income"], s["commission"]
    F, L, X, O = g["food"], g["labor"] + s["pay_total"], g["fixed"], g["other"]
    total = F + L + X + O + C - adjust
    prof = R - total
    out = {"revenue": R, "food": F, "labor": L, "fixed": X, "other": O, "commission": C, "adjust": adjust,
           "adjust_note": rec["adjust_note"] if rec else "", "total_cost": total, "profit": prof,
           "gross_profit": R - F - C, "prime": F + L, "by_cat": by_cat, "summary": s, "target": target_margin}
    if R > 0:
        out["ratio"] = {k: out[k] / R for k in ("food", "labor", "fixed", "other", "commission", "prime", "gross_profit", "profit")}
        var = (F + C) / R
        fixed_costs = L + X + O - adjust
        out["break_even"] = fixed_costs / (1 - var) if var < 1 else None
        out["price_up_break_even"] = max(0.0, -prof) / R          # 销量不变时，为扭亏需要平均涨价的比例
        out["price_up_target"] = max(0.0, total / (R * (1 - target_margin)) - 1) if target_margin < 1 else None
    return out
