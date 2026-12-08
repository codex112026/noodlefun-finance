"""月度汇总 / 资金结余 / 成本利润（纯计算，界面和 PDF 共用，便于核对）。

约定：金额全部为整数分；全部按现金流（银行到账日），没到账的不算。
- 收入 = 现金（录入）+ GP / Wolt / Foodora / Lieferando 的银行到账（含按录入补回的手续费 / 抽成）+ 其他收入。
- 手续费 / 抽成 = 到账所对应销售期间的录入营业额 − 实际到账，作为支出。
- 资金口径的结果 = 现金 + 全部银行到账 + 其他收入 − 支出 − 工资「实付」。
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


def month_summary(db, y, m) -> dict:
    """本月现金流（只算已经到账的，没到账的都不算）：
    - 现金：录入的现金收入；
    - 平台（Lieferando / Foodora / Wolt）：以平台账单 PDF 为准，账单的到账日期落在本月的才算；收入 = 到账 + 抽成，抽成 = 账单上的费用（含增值税）。
      到账日期取匹配到的银行入账日（没有打款的账单按账单日）；还没到账的账单不算。
    - GP（刷卡）/ Wolt / Foodora / Lieferando 的银行收入（没有账单接管的）：本月银行实际到账的收入（「银行流水 → 收入」里勾选导入的）。
      每笔到账对应一个销售期间，该期间录入的营业额 − 到账 = 刷卡机手续费 / 平台抽成，作为支出；
      期间内没有录入营业额的（例如软件启用之前的），按到账金额计，不算手续费；
    - 其他收入：类型选「其他收入」的银行入账。"""
    rows, exps = db.revenues_in_month(y, m), db.expenses_in_month(y, m)
    gross = {c: sum(r[c] for r in rows) for c in CHANNELS}      # 录入的营业额（参考）
    detail, other, items, other_items = {}, 0, {}, []
    for st in db.statements_arriving_in_month(y, m):             # 平台账单 PDF：到账和抽成以账单为准（收入 = 到账 + 抽成）
        d = detail.setdefault(st["platform"], {"recorded": 0, "arrival": 0, "fee": 0, "unmatched": 0, "vat": 0})
        d["arrival"] += st["payout"]
        d["recorded"] += st["payout"] + st["fees"]
        d["fee"] += st["fees"]
        d["vat"] += st["vat"]
        items.setdefault(st["platform"], []).append({"src": "stmt", "date": st["arrival_date"], "p_start": st["p_start"], "p_end": st["p_end"],
                                                      "payout": st["payout"], "fee": st["fees"], "vat": st["vat"], "gross": st["payout"] + st["fees"],
                                                      "how": st["arrival_src"]})
    for a in db.bank_incomes_in_month(y, m):
        if a["matched_stmt"] is not None:                        # 已被账单接管，不重复计入
            continue
        c = a["channel"]
        if c not in CHANNELS or c == "cash":
            other += a["amount"]
            other_items.append({"date": a["date"], "amount": a["amount"], "note": a["note"]})
            continue
        d = detail.setdefault(c, {"recorded": 0, "arrival": 0, "fee": 0, "unmatched": 0, "vat": 0})
        rec = db.revenue_channel_between(c, a["period_start"], a["period_end"]) if a["period_start"] and a["period_end"] else 0
        d["arrival"] += a["amount"]
        if rec > a["amount"]:
            d["recorded"] += rec
            d["fee"] += rec - a["amount"]
        else:                                                    # 没有对应的录入：按到账金额计，不算手续费
            d["recorded"] += a["amount"]
            d["unmatched"] += 1
        items.setdefault(c, []).append({"src": "bank", "date": a["date"], "p_start": a["period_start"], "p_end": a["period_end"],
                                        "payout": a["amount"], "recorded": rec, "fee": max(0, rec - a["amount"]),
                                        "gross": max(rec, a["amount"]), "matched": rec > a["amount"]})
    ch = {"cash": gross["cash"]}
    for c in CHANNELS:
        if c != "cash":
            ch[c] = detail.get(c, {}).get("recorded", 0)
    if other:
        ch["other"] = other
    fees = {c: d["fee"] for c, d in detail.items() if d["fee"]}
    commission = sum(fees.values())                              # 刷卡机手续费 + 平台抽成
    income = sum(ch.values())
    missing = [c for c in CHANNELS if c != "cash" and gross[c] and c not in detail]   # 有录入但本月没到账记录（不计入）
    basis = db.get_setting("payroll_basis", "payable")
    prow = P.month_rows(db, y, m)
    pay_total = P.payroll_expense(prow, basis)
    pay_paid = P.payroll_expense(prow, "paid")
    regular = sum(e["amount"] for e in exps)
    cash_exp = sum(e["amount"] for e in exps if (e["method"] or "cash") == "cash")      # 现金支出
    bank_exp = regular - cash_exp                                                         # 银行支出
    total_exp = regular + pay_total + commission
    # 现金账 / 银行账分开的本月收支（工资按实付；不含期初）：现金 = 现金收支；银行 = 刷卡到账 + 转账收支；存入银行是两账之间的转移
    frec = db.get_funds(_ym_key(y, m))
    dep = db.cash_moves_total(y, m) + (frec["deposit_adj"] if frec else 0)
    pay_cash_amt = sum(r["cash"] for _w, r in prow)
    c_in, c_out = ch["cash"], cash_exp + pay_cash_amt
    b_in, b_out = income - commission - c_in, bank_exp + pay_paid - pay_cash_amt
    flows = {"cash": {"in": c_in, "out": c_out, "transfer": -dep, "net": c_in - c_out - dep},
             "bank": {"in": b_in, "out": b_out, "transfer": dep, "net": b_in - b_out + dep}}
    return {"items": items, "other_items": other_items, "cash_days": sum(1 for r in rows if r["cash"]), "flows": flows, "mode": "cash", "gross_channels": gross, "gross_income": sum(gross.values()), "missing": missing,
            "channels": ch, "income": income, "income_received": income - commission, "timing": 0,
            "exps": exps, "cats": cat_totals(exps), "regular": regular,
            "basis": basis, "prow": prow, "pay_total": pay_total, "pay_paid": pay_paid,
            "pay_cash": sum(r["cash"] for _w, r in prow), "cash_exp": cash_exp, "bank_exp": bank_exp,
            "gap": {c: {"gross": d["recorded"], "payout": d["arrival"], "gap": d["fee"], "vat": d["vat"]} for c, d in detail.items()},
            "stmt_pending": (len(db.statements_pending()), sum(r["payout"] for r in db.statements_pending())),
            "fees": fees, "commission": commission,
            "total_expenses": total_exp, "profit": income - total_exp}


# ------------------------------------------------------------------ 资金：现金 / 银行
def _ym_key(y, m):
    return f"{y}-{m:02d}"


def prev_ym(y, m):
    return (y - 1, 12) if m == 1 else (y, m - 1)


def funds(db, y, m, _depth=0) -> dict:
    """某月现金 / 银行两个账户的资金账。
    期初：mode=manual 用手动输入；mode=software 用上个月的期末采用值（上个月没有资金记录则缺失）。
    现金账：期初 + 现金营业额 − 现金支出 − 现金发放工资 − 存入银行；
    银行账：期初 + 本月银行到账 + 存入银行 − 银行支出 − 转账工资。
    软件计算 = 以上两个账户的期末；手动记录的真实余额（现金实有、银行账户余额）优先，两者之差 = 差额。"""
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
    deposits = db.cash_moves_total(y, m) + (rec["deposit_adj"] if rec else 0)
    # income_received 已是到账金额（扣过手续费 / 抽成），不能再扣一次
    result = s["income_received"] - s["regular"] - s["pay_paid"]
    out = {"mode": mode, "summary": s, "result_cash_basis": result, "deposits": deposits, "opening": opening,
           "ledger": None, "calc": None, "real": None, "used": None, "diff": None, "model_gap": None, "rec": rec}
    real_cash = rec["close_cash"] if rec else None
    real_bank = rec["close_bank"] if rec else None
    out["real"] = {"cash": real_cash, "bank": real_bank, "counted_at": rec["counted_at"] if rec else None}
    if opening is None:
        return out
    cash_in = s["channels"]["cash"]
    cash_out = s["cash_exp"] + s["pay_cash"]
    bank_in = s["income_received"] - cash_in
    bank_out = s["bank_exp"] + (s["pay_paid"] - s["pay_cash"])
    cash_close = opening["cash"] + cash_in - cash_out - deposits
    bank_close = opening["bank"] + bank_in + deposits - bank_out
    out["ledger"] = {"cash": {"open": opening["cash"], "in": cash_in, "out": cash_out, "transfer": -deposits, "close": cash_close},
                     "bank": {"open": opening["bank"], "in": bank_in, "out": bank_out, "transfer": deposits, "close": bank_close}}
    out["calc"] = {"cash": cash_close, "bank": bank_close, "total": cash_close + bank_close}
    cu = real_cash if real_cash is not None else cash_close
    bu = real_bank if real_bank is not None else bank_close
    out["used"] = {"cash": cu, "bank": bu, "total": cu + bu, "cash_manual": real_cash is not None, "bank_manual": real_bank is not None}
    out["diff"] = {"cash": (real_cash - cash_close) if real_cash is not None else None,
                   "bank": (real_bank - bank_close) if real_bank is not None else None,
                   "total": out["used"]["total"] - out["calc"]["total"]}
    out["model_gap"] = out["diff"]["total"]
    out["change"] = out["used"]["total"] - (opening["cash"] + opening["bank"])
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
