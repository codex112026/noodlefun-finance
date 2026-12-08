"""「鼠标停在数字上」显示的运算过程和用到的数据（纯文字生成，和界面分开，便于核对）。
每个函数返回多行文字：先写公式和代入数字，再列出用到的记录。"""
from datetime import date as _date

from . import analysis as A
from .i18n import fmt_eur as fe

MAXROWS = 10


def _lang(tr):
    return getattr(tr, "lang", "zh")


def _fd(iso):
    return _date.fromisoformat(iso).strftime("%d.%m.%Y") if iso else "—"


def _per(a, b):
    if not (a and b):
        return "—"
    return f"{_date.fromisoformat(a):%d.%m.}–{_date.fromisoformat(b):%d.%m.}"


def _more(n, shown, lang):
    return (f"… 另有 {n - shown} 条" if lang == "zh" else f"… weitere {n - shown}") if n > shown else ""


def _chain(vals):
    """a + b − c …（负数用减号 ; 0 省略 ; 全是 0 就写 0,00 €）"""
    parts = [v for v in vals if v]
    if not parts:
        return fe(0)
    out = fe(parts[0])
    for v in parts[1:]:
        out += f" {'+' if v >= 0 else '−'} {fe(abs(v))}"
    return out


def _tx(lang):
    return lambda zh, de: zh if lang == "zh" else de


def _basis_txt(tr, basis):
    return tr("basis_payable") if basis == "payable" else tr("basis_paid")


# ------------------------------------------------------------------ 汇总与报表
def income_channel(ms, tr, ch, y, m):
    L = _lang(tr)
    T = _tx(L)
    name = tr(ch)
    if ch == "cash":
        return "\n".join([
            T("现金收入 = 本月「每日营业额」里录入的现金合计", "Bareinnahmen = Summe Bargeld aus „Tagesumsatz“ des Monats"),
            f"= {fe(ms['channels']['cash'])}  " + T(f"（{ms['cash_days']} 天有录入）", f"({ms['cash_days']} Tage erfasst)"),
            T(f"数据：每日营业额页 {m:02d}/{y} 的「现金」列", f"Daten: Tagesumsatz {m:02d}/{y}, Spalte Bargeld")])
    if ch == "other":
        rows = ms["other_items"]
        out = [T("其他收入 = 本月勾选为「其他收入」的银行入账之和", "Sonstige Einnahmen = Summe der als „Sonstige“ markierten Bankgutschriften")]
        out += [f"• {_fd(r['date'])}  {fe(r['amount'])}  {r['note'][:50]}" for r in rows[:MAXROWS]]
        out.append(f"= {fe(ms['channels'].get('other', 0))}")
        return "\n".join(out)
    its = ms["items"].get(ch, [])
    if not its:
        return "\n".join([T(f"{name}：本月没有到账记录，收入为 0（没到账的不算）。", f"{name}: keine Gutschrift im Monat, Einnahmen 0 (nicht Eingegangenes zählt nicht)."),
                          T("到账要先在「银行流水 → 收入」导入并勾选，或导入平台账单 / 刷卡结算单并匹配到银行入账。",
                            "Gutschrift zuerst unter „Bankumsätze → Einnahmen“ importieren/ankreuzen oder Abrechnung importieren und mit der Bankbuchung abgleichen.")])
    out = [T(f"{name} 收入 = 本月到账的每一笔（到账 + 抽成）之和", f"{name} Einnahmen = Summe der Gutschriften des Monats (Auszahlung + Abzüge)")]
    for r in its[:MAXROWS]:
        if r["src"] == "stmt":
            how = {"bank": T("匹配银行入账", "mit Bank abgeglichen"), "auto": T("无打款，按账单日", "keine Auszahlung, Rechnungsdatum"),
                   "manual": T("手动日期", "manuell")}.get(r["how"], "")
            out.append(f"• {_fd(r['date'])}  " + T("账单", "Abrechnung") + f" {_per(r['p_start'], r['p_end'])}: "
                       + T("到账", "Auszahlung") + f" {fe(r['payout'])} + " + T("抽成", "Abzüge") + f" {fe(r['fee'])} = {fe(r['gross'])}  [{how}]")
        else:
            if r["matched"]:
                out.append(f"• {_fd(r['date'])}  " + T("银行到账", "Bankgutschrift") + f" {fe(r['payout'])} ; " + T("对应期间", "Zeitraum")
                           + f" {_per(r['p_start'], r['p_end'])} " + T("录入营业额", "erfasster Umsatz") + f" {fe(r['recorded'])} → "
                           + T("手续费/抽成", "Gebühr") + f" {fe(r['fee'])} ; " + T("收入 = 录入", "Einnahmen = erfasst") + f" {fe(r['gross'])}")
            else:
                out.append(f"• {_fd(r['date'])}  " + T("银行到账", "Bankgutschrift") + f" {fe(r['payout'])} ; "
                           + T("对应期间没有录入营业额 → 按到账金额计，不算手续费", "kein erfasster Umsatz im Zeitraum → Betrag der Gutschrift, keine Gebühr"))
    out.append(_more(len(its), MAXROWS, L))
    tot_pay, tot_fee = sum(r["payout"] for r in its), sum(r["fee"] for r in its)
    out.append(f"= {fe(ms['channels'][ch])}  (" + T("到账", "Auszahlung") + f" {fe(tot_pay)}, " + T("抽成", "Abzüge") + f" {fe(tot_fee)})")
    return "\n".join(x for x in out if x)


def income_total(ms, tr):
    T = _tx(_lang(tr))
    parts = [f"{tr(c)} {fe(v)}" for c, v in ms["channels"].items() if v or c != "other"]
    return "\n".join([T("总收入 = 各渠道收入之和", "Gesamteinnahmen = Summe der Kanäle"), " + ".join(parts), f"= {fe(ms['income'])}",
                      T("（现金按录入 ; 刷卡、外卖平台按本月银行到账，抽成另列为支出 ; 没到账的不算）",
                        "(Bargeld erfasst; Karte/Plattformen nach Bankgutschrift, Abzüge separat als Ausgabe; Nicht Eingegangenes zählt nicht)")])


def expense_category(ms, tr, name):
    L = _lang(tr)
    T = _tx(L)
    rows = sorted([e for e in ms["exps"] if e["category"] == name], key=lambda e: -e["amount"])
    out = [T(f"「{name}」本月支出 = 该类别每条支出之和（{len(rows)} 条）", f"„{name}“ Ausgaben = Summe der Einträge ({len(rows)})")]
    for e in rows[:MAXROWS]:
        pm = tr("pm_bank") if (e["method"] or "cash") == "bank" else tr("pm_cash")
        out.append(f"• {_fd(e['date'])}  {fe(e['amount'])}  [{pm}]  {(e['note'] or '')[:46]}")
    out += [_more(len(rows), MAXROWS, L), f"= {fe(sum(e['amount'] for e in rows))}"]
    return "\n".join(x for x in out if x)


def fee_line(ms, tr, ch):
    T = _tx(_lang(tr))
    its = [r for r in ms["items"].get(ch, []) if r["fee"]]
    out = [T(f"{tr(ch)} 手续费/抽成 = 本月到账对应的（收入 − 到账）之和", f"{tr(ch)} Gebühren/Provision = Summe (Einnahmen − Auszahlung)")]
    for r in its[:MAXROWS]:
        if r["src"] == "stmt":
            out.append(f"• {_fd(r['date'])} " + T("账单", "Abrechnung") + f" {_per(r['p_start'], r['p_end'])}: " + T("抽成（含税）", "Abzüge (brutto)")
                       + f" {fe(r['fee'])} (" + T("其中增值税", "USt") + f" {fe(r['vat'])})")
        else:
            out.append(f"• {_fd(r['date'])} " + T("录入", "erfasst") + f" {fe(r['recorded'])} − " + T("到账", "Gutschrift") + f" {fe(r['payout'])} = {fe(r['fee'])}")
    out.append(f"= {fe(ms['fees'].get(ch, 0))}")
    return "\n".join(out)


def payroll_total_line(ms, tr, basis):
    T = _tx(_lang(tr))
    out = [T(f"工资支出（{_basis_txt(tr, basis)}）= 各人{'应付' if basis == 'payable' else '实付'}之和", f"Lohnausgaben ({_basis_txt(tr, basis)}) = Summe je Mitarbeiter")]
    for w, r in ms["prow"]:
        out.append(f"• {w['name']}: " + T("应付", "fällig") + f" {fe(r['total'])}, " + T("实付", "gezahlt") + f" {fe(r['paid'])}")
    out.append(f"= {fe(ms['pay_total'])}")
    return "\n".join(out)


def expense_total(ms, tr):
    T = _tx(_lang(tr))
    return "\n".join([T("总支出 = 日常支出 + 工资 + 手续费/抽成", "Gesamtausgaben = laufende Ausgaben + Löhne + Gebühren/Provisionen"),
                      f"{fe(ms['regular'])} + {fe(ms['pay_total'])} ({_basis_txt(tr, ms['basis'])}) + {fe(ms['commission'])}", f"= {fe(ms['total_expenses'])}"])


def balance(ms, tr):
    T = _tx(_lang(tr))
    return "\n".join([T("结余 = 总收入 − 总支出", "Ergebnis = Gesamteinnahmen − Gesamtausgaben"),
                      f"{fe(ms['income'])} − {fe(ms['total_expenses'])} = {fe(ms['income'] - ms['total_expenses'])}",
                      T("（总收入、总支出的明细：把鼠标停在对应的数字上）", "(Details: Maus auf die jeweilige Zahl)")])


def payroll_cell(ms, tr, row, col):
    T = _tx(_lang(tr))
    if row >= len(ms["prow"]):
        return None
    w, r = ms["prow"][row]
    if col == 1:
        return "\n".join([T(f"{w['name']} 本月应付（来自「工资结算」页）", f"{w['name']}: fällig im Monat (Tab „Lohn“)"), f"= {fe(r['total'])}"])
    if col == 2:
        return "\n".join([T("实付 = 转账金额 + 现金金额", "Gezahlt = Überweisung + bar"), f"{fe(r['paid'] - r['cash'])} + {fe(r['cash'])} = {fe(r['paid'])}"])
    if col == 3:
        return "\n".join([T("累计应付 = 以前月份结转的未付 + 本月应付 − 本月实付（结转到下月）", "Offen kumuliert = Übertrag + fällig − gezahlt"),
                          f"= {fe(r['cum'])}"])
    return None


def split_cell(ms, tr, key, col):
    """现金 / 银行结余表：key in in/out/transfer/net ; col 1 现金 2 银行 3 合计。"""
    T = _tx(_lang(tr))
    fl = ms["flows"]
    n_cash = sum(1 for e in ms["exps"] if (e["method"] or "cash") == "cash")
    n_bank = len(ms["exps"]) - n_cash
    pay_cash = ms["pay_cash"]
    pay_bank = ms["pay_paid"] - pay_cash
    if key == "in":
        if col == 1:
            return T(f"现金收入 = 录入的现金营业额 = {fe(fl['cash']['in'])}", f"Bareinnahmen = erfasster Barumsatz = {fe(fl['cash']['in'])}")
        if col == 2:
            return "\n".join([T("银行收入 = 本月银行到账（刷卡 + 平台 + 其他收入）", "Bankeinnahmen = Gutschriften des Monats (Karte + Plattformen + Sonstige)"),
                              f"= {fe(ms['income'])} − " + T("手续费/抽成", "Gebühren") + f" {fe(ms['commission'])} − " + T("现金", "bar") + f" {fe(ms['channels']['cash'])}",
                              f"= {fe(fl['bank']['in'])}", T("（到账已经是扣掉手续费/抽成之后的金额）", "(Gutschrift ist bereits nach Abzug der Gebühren)")])
    if key == "out":
        if col == 1:
            return "\n".join([T("现金支出 = 付款方式为「现金」的支出 + 现金发放的工资", "Barausgaben = Ausgaben mit Zahlungsart „Bar“ + bar gezahlte Löhne"),
                              f"{fe(ms['cash_exp'])} ({n_cash} " + T("条", "Einträge") + f") + {fe(pay_cash)} = {fe(fl['cash']['out'])}"])
        if col == 2:
            return "\n".join([T("银行支出 = 付款方式为「银行」的支出 + 转账发放的工资", "Bankausgaben = Ausgaben mit Zahlungsart „Bank“ + überwiesene Löhne"),
                              f"{fe(ms['bank_exp'])} ({n_bank} " + T("条", "Einträge") + f") + {fe(pay_bank)} = {fe(fl['bank']['out'])}",
                              T("（工资按实付 ; 手续费/抽成已经扣在到账里，这里不再重复）", "(Löhne nach Zahlung; Gebühren schon in der Gutschrift)")])
    if key == "transfer":
        return "\n".join([T("现金存入银行：现金账减少，银行账增加，两边相等（不是收入也不是支出）", "Bareinzahlung: Bargeld −, Bank +, gleich hoch (weder Einnahme noch Ausgabe)"),
                          T("数据：银行流水里勾选为「现金存入银行」的入账 + 资金结余页的「其他现金↔银行调整」", "Daten: als Bareinzahlung markierte Gutschriften + manuelle Anpassung (Kasse/Bank)"),
                          f"= {fe(-fl['cash']['transfer'])}"])
    if key == "net":
        if col in (1, 2):
            a = "cash" if col == 1 else "bank"
            f = fl[a]
            return "\n".join([T("结余 = 收入 − 支出 ± 存入银行（不含期初）", "Ergebnis = Einnahmen − Ausgaben ± Einzahlung (ohne Anfangsbestand)"),
                              f"{fe(f['in'])} − {fe(f['out'])} {'−' if a == 'cash' else '+'} {fe(abs(f['transfer']))} = {fe(f['net'])}"])
        return T(f"合计 = 现金结余 + 银行结余 = {_chain([fl['cash']['net'], fl['bank']['net']])} = {fe(fl['cash']['net'] + fl['bank']['net'])}",
                 f"Summe = Bargeld + Bank = {_chain([fl['cash']['net'], fl['bank']['net']])} = {fe(fl['cash']['net'] + fl['bank']['net'])}")
    if col == 3:
        a, b = fl["cash"][key], fl["bank"][key]
        return T(f"合计 = 现金 + 银行 = {_chain([a, b])} = {fe(a + b)}", f"Summe = Bar + Bank = {_chain([a, b])} = {fe(a + b)}")
    return None


# ------------------------------------------------------------------ 资金结余
def funds_cell(f, tr, key, col, db=None, y=None, m=None):
    T = _tx(_lang(tr))
    s = f["summary"]
    if key == "pnl":
        return balance(s, tr)
    if f["ledger"] is None:
        return T("还没有期初数据：先在上面选择「手动输入」并填写上月底的现金和银行余额。", "Kein Anfangsbestand: oben „Manuell“ wählen und Bestände vom Vormonatsende eintragen.")
    L, c, d, r = f["ledger"], f["calc"], f["diff"], f["real"]
    acc = {1: "cash", 2: "bank"}.get(col)
    if key == "open":
        src = T("手动输入的期初", "manuell eingetragener Anfangsbestand") if f["mode"] == "manual" else T(
            "上个月的期末采用值（手动记录的真实余额优先，没有就用软件计算值）", "Endbestand Vormonat (tatsächlicher Bestand, sonst berechnet)")
        return "\n".join([T("期初 = ", "Anfang = ") + src, (f"= {fe(L[acc]['open'])}" if acc else f"= {fe(L['cash']['open'])} + {fe(L['bank']['open'])} = {fe(L['cash']['open'] + L['bank']['open'])}")])
    if key in ("income", "expense"):
        k = "in" if key == "income" else "out"
        if acc:
            return split_cell(s, tr, k, col)
        a, b = L["cash"][k], L["bank"][k]
        return T(f"合计 = 现金 + 银行 = {_chain([a, b])} = {fe(a + b)}", f"Summe = {_chain([a, b])} = {fe(a + b)}")
    if key == "deposit":
        moves = db.cash_moves_in_month(y, m) if db is not None else []
        out = [T("现金存入银行：现金 − 、银行 + （转移，不是收入也不是支出）", "Bareinzahlung: Bar −, Bank + (Umbuchung)")]
        out += [f"• {_fd(x['date'])}  {fe(x['amount'])}  {x['note'][:40]}" for x in moves[:MAXROWS]]
        if f["rec"] and f["rec"]["deposit_adj"]:
            out.append(T("• 手动调整 ", "• manuelle Anpassung ") + fe(f["rec"]["deposit_adj"]))
        out.append(f"= {fe(f['deposits'])}")
        return "\n".join(out)
    if key == "calc":
        if acc:
            x = L[acc]
            sign = "−" if acc == "cash" else "+"
            return "\n".join([T("期末（软件计算）= 期初 + 收入 − 支出 " + sign + " 存入银行", "Ende (berechnet) = Anfang + Einnahmen − Ausgaben " + sign + " Einzahlung"),
                              f"{fe(x['open'])} + {fe(x['in'])} − {fe(x['out'])} {sign} {fe(abs(x['transfer']))} = {fe(x['close'])}"])
        return T(f"合计 = {_chain([c['cash'], c['bank']])} = {fe(c['total'])}", f"Summe = {_chain([c['cash'], c['bank']])} = {fe(c['total'])}")
    if key == "real":
        when = _fd(r["counted_at"]) if r.get("counted_at") else "—"
        val = r["cash"] if col == 1 else r["bank"] if col == 2 else None
        if val is None and acc:
            return T("还没有记录真实余额：在下面输入并保存。", "Noch kein tatsächlicher Bestand: unten eintragen und speichern.")
        return T(f"你手动记录的真实余额（记录于 {when}）= {fe(val)}" if acc else "合计 = 现金 + 银行（没填的那个用软件计算值）",
                 f"Von Ihnen eingetragener Bestand (am {when}) = {fe(val)}" if acc else "Summe = Bar + Bank (fehlender Wert: berechnet)")
    if key == "diff":
        if acc:
            real = r["cash"] if acc == "cash" else r["bank"]
            if real is None:
                return T("还没有记录真实余额，无法计算差额。", "Kein tatsächlicher Bestand eingetragen.")
            return "\n".join([T("差额 = 真实余额 − 软件计算", "Differenz = tatsächlich − berechnet"), f"{fe(real)} − {fe(c[acc])} = {fe(d[acc])}",
                              T("为正 = 真实比计算多 ; 可能原因：漏记收入、重复记支出、在途款项、现金盘点误差", "Positiv = mehr als berechnet; Ursachen: fehlende Einnahmen, doppelte Ausgaben, Zahlungen unterwegs, Zählfehler")])
        return T(f"合计差额 = 采用值合计 − 软件计算合计 = {fe(f['used']['total'])} − {fe(c['total'])} = {fe(d['total'])}",
                 f"Gesamtdifferenz = verwendet − berechnet = {fe(f['used']['total'])} − {fe(c['total'])} = {fe(d['total'])}")
    return None


# ------------------------------------------------------------------ 成本利润
def profit_cell(p, tr, key, col):
    T = _tx(_lang(tr))
    R = p["revenue"]
    s = p["summary"]
    groups = {"pr_food": "food", "pr_labor": "labor", "pr_fixed": "fixed", "pr_other": "other"}
    val = {"pr_revenue_cash": R, "pr_food": p["food"], "platform_gap": p["commission"], "pr_gross": p["gross_profit"], "pr_labor": p["labor"],
           "pr_fixed": p["fixed"], "pr_other": p["other"], "pr_adjust": -p["adjust"], "pr_total_cost": p["total_cost"], "pr_profit": p["profit"]}.get(key)
    if col == 2:
        return "\n".join([T("占营业额 = 金额 ÷ 收入", "Anteil = Betrag ÷ Einnahmen"), f"{fe(val)} ÷ {fe(R)} = " + (f"{val / R * 100:.1f} %" if R else "—")])
    if col == 3:
        return "\n".join([T("每 100 € 收入 = 金额 ÷ 收入 × 100", "je 100 € = Betrag ÷ Einnahmen × 100"), f"{fe(val)} ÷ {fe(R)} × 100 = " + (fe(int(round(val * 10000 / R))) if R else "—")])
    if key == "pr_revenue_cash":
        return income_total(s, tr)
    if key in groups:
        g = groups[key]
        rows = sorted([(c, v) for c, grp, v in p["by_cat"] if grp == g], key=lambda x: -x[1])
        out = [T(f"{tr('grp_' + g)} = 归入该组的支出类别之和" + ("，再加工资" if g == "labor" else ""), f"{tr('grp_' + g)} = Summe der zugeordneten Kategorien" + (" + Löhne" if g == "labor" else ""))]
        out += [f"• {c}: {fe(v)}" for c, v in rows[:MAXROWS]]
        out.append(_more(len(rows), MAXROWS, _lang(tr)))
        if g == "labor":
            out.append(f"• " + T(f"工资（{_basis_txt(tr, s['basis'])}）", f"Löhne ({_basis_txt(tr, s['basis'])})") + f": {fe(s['pay_total'])}")
        out.append(f"= {fe(val)}")
        out.append(T("分组可在本页「类别分组设置」里修改。", "Gruppen unter „Kategorie-Gruppen“ änderbar."))
        return "\n".join(x for x in out if x)
    if key == "platform_gap":
        return "\n".join([T("手续费与平台抽成 = 各渠道（收入 − 到账）之和", "Gebühren & Provisionen = Summe je Kanal (Einnahmen − Gutschrift)")]
                         + [f"• {tr('fee_' + c)}: {fe(v)}" for c, v in s["fees"].items()] + [f"= {fe(p['commission'])}"])
    if key == "pr_gross":
        return T(f"毛利 = 收入 − 采购 − 手续费/抽成 = {fe(R)} − {fe(p['food'])} − {fe(p['commission'])} = {fe(p['gross_profit'])}",
                 f"Rohertrag = Einnahmen − Ware − Gebühren = {fe(R)} − {fe(p['food'])} − {fe(p['commission'])} = {fe(p['gross_profit'])}")
    if key == "pr_adjust":
        return T(f"扣除：补缴/一次性费用（你在本页手动输入）= {fe(p['adjust'])}  说明：{p['adjust_note'] or '—'}\n只影响利润分析，不影响现金流和资金结余。",
                 f"Abzug (manuell) = {fe(p['adjust'])}  Notiz: {p['adjust_note'] or '—'}\nNur Gewinnanalyse, nicht Geldfluss.")
    if key == "pr_total_cost":
        return T(f"总成本 = 采购 + 人工 + 固定 + 其他 + 手续费/抽成 − 扣除\n= {fe(p['food'])} + {fe(p['labor'])} + {fe(p['fixed'])} + {fe(p['other'])} + {fe(p['commission'])} − {fe(p['adjust'])} = {fe(p['total_cost'])}",
                 f"Gesamtkosten = Ware + Personal + Fix + Sonstige + Gebühren − Abzug\n= {fe(p['food'])} + {fe(p['labor'])} + {fe(p['fixed'])} + {fe(p['other'])} + {fe(p['commission'])} − {fe(p['adjust'])} = {fe(p['total_cost'])}")
    if key == "pr_profit":
        return T(f"利润 = 收入 − 总成本 = {fe(R)} − {fe(p['total_cost'])} = {fe(p['profit'])}", f"Gewinn = Einnahmen − Gesamtkosten = {fe(R)} − {fe(p['total_cost'])} = {fe(p['profit'])}")
    return None


def profit_info(p, tr):
    T = _tx(_lang(tr))
    R = p["revenue"]
    if R <= 0:
        return None
    out = [T(f"Prime Cost = 采购 + 人工 = {fe(p['food'])} + {fe(p['labor'])} = {fe(p['prime'])}（占收入 {p['prime'] / R * 100:.1f} %）",
             f"Prime Cost = Ware + Personal = {fe(p['food'])} + {fe(p['labor'])} = {fe(p['prime'])} ({p['prime'] / R * 100:.1f} %)")]
    if p.get("break_even"):
        var = (p["food"] + p["commission"]) / R
        fixed = p["labor"] + p["fixed"] + p["other"] - p["adjust"]
        out.append(T(f"盈亏平衡营业额 = 固定部分 ÷ (1 − 变动成本率)\n= (人工 + 固定 + 其他 − 扣除) ÷ (1 − (采购 + 抽成) ÷ 收入)\n= {fe(fixed)} ÷ (1 − {var * 100:.1f} %) = {fe(int(p['break_even']))}",
                     f"Break-even = Fixanteil ÷ (1 − variable Quote)\n= {fe(fixed)} ÷ (1 − {var * 100:.1f} %) = {fe(int(p['break_even']))}"))
    if p["profit"] < 0:
        out.append(T(f"销量不变时扭亏需涨价 = 亏损 ÷ 收入 = {fe(-p['profit'])} ÷ {fe(R)} = {p['price_up_break_even'] * 100:.1f} %",
                     f"Preiserhöhung bis Break-even = Verlust ÷ Einnahmen = {fe(-p['profit'])} ÷ {fe(R)} = {p['price_up_break_even'] * 100:.1f} %"))
    if p.get("price_up_target") is not None:
        t = p["target"]
        out.append(T(f"达到目标利润率 {t * 100:.0f} % 需涨价 = 总成本 ÷ (收入 × (1 − 目标)) − 1 = {fe(p['total_cost'])} ÷ ({fe(R)} × {1 - t:.2f}) − 1 = {p['price_up_target'] * 100:.1f} %",
                     f"Für Zielmarge {t * 100:.0f} % = Gesamtkosten ÷ (Einnahmen × (1 − Ziel)) − 1 = {p['price_up_target'] * 100:.1f} %"))
    return "\n\n".join(out)


# ------------------------------------------------------------------ 全年
def year_cell(db, tr, y, basis, key, col, ov):
    T = _tx(_lang(tr))
    names = {1: "income", 2: "expense", 3: "payroll", 4: "balance", 5: "cum"}
    if key[0] == "total":
        t = ov["total"]
        what = names.get(col)
        if what in ("income", "expense", "payroll", "balance"):
            vals = [x[what] for x in ov["months"]]
            return "\n".join([T("全年 = 12 个月之和（没写的月份为 0）", "Jahr = Summe der 12 Monate (nicht genannte = 0)"), _chain(vals), f"= {fe(t[what])}"])
        return T("累计 = 全年结余", "kumuliert = Jahresergebnis")
    mth = key[1]
    ms = A.month_summary(db, y, mth)
    what = names.get(col)
    if what == "income":
        return f"{mth:02d}/{y}\n" + income_total(ms, tr)
    if what == "expense":
        return f"{mth:02d}/{y}\n" + T(f"支出 = 日常支出 + 工资（{_basis_txt(tr, basis)}）+ 手续费/抽成\n", f"Ausgaben = laufend + Löhne ({_basis_txt(tr, basis)}) + Gebühren\n") + \
            f"{fe(ms['regular'])} + {fe(ov['months'][mth - 1]['payroll'])} + {fe(ms['commission'])} = {fe(ov['months'][mth - 1]['expense'])}"
    if what == "payroll":
        out = [f"{mth:02d}/{y}  " + T(f"工资（{_basis_txt(tr, basis)}）", f"Löhne ({_basis_txt(tr, basis)})")]
        out += [f"• {w['name']}: " + (fe(r['total']) if basis == "payable" else fe(r['paid'])) for w, r in ms["prow"]]
        out.append(f"= {fe(ov['months'][mth - 1]['payroll'])}")
        return "\n".join(out)
    if what == "balance":
        x = ov["months"][mth - 1]
        return f"{mth:02d}/{y}\n" + T(f"月节余 = 收入 − 支出 = {fe(x['income'])} − {fe(x['expense'])} = {fe(x['balance'])}", f"Monatsergebnis = {fe(x['income'])} − {fe(x['expense'])} = {fe(x['balance'])}")
    if what == "cum":
        x = ov["months"][mth - 1]
        return "\n".join([T(f"累计节余 = 1 月到 {mth} 月每月节余之和", f"kumuliert = Summe Jan–{mth}")] + [_chain([v["balance"] for v in ov["months"][:mth]]), f"= {fe(x['cum'])}"])
    return None


def year_channel(ov, tr, ch, db, y):
    T = _tx(_lang(tr))
    rows = []
    for m in range(1, 13):
        v = A.month_summary(db, y, m)["channels"].get(ch, 0)
        if v:
            rows.append(f"• {m:02d}/{y}: {fe(v)}")
    return "\n".join([T(f"全年 {tr(ch)} = 各月（本月到账口径）之和", f"Jahr {tr(ch)} = Summe der Monate")] + rows + [f"= {fe(ov['channels'].get(ch, 0))}"])


def year_category(ov, tr, name, db, y, basis):
    from .report import payroll_label
    T = _tx(_lang(tr))
    rows = []
    for m in range(1, 13):
        ms = A.month_summary(db, y, m)
        v = ms["cats"].get(name, 0)
        if name == payroll_label(tr, basis):
            v = ov["months"][m - 1]["payroll"]
        if v:
            rows.append(f"• {m:02d}/{y}: {fe(v)}")
    total = dict(ov["categories"]).get(name)
    return "\n".join([T(f"全年「{name}」= 各月之和", f"Jahr „{name}“ = Summe der Monate")] + rows + ([f"= {fe(total)}"] if total is not None else []))


def year_balance(ov, tr, y):
    t = ov["total"]
    T = _tx(_lang(tr))
    return "\n".join([T("全年结余 = 全年收入 − 全年支出", "Jahresergebnis = Einnahmen − Ausgaben"), f"{fe(t['income'])} − {fe(t['expense'])} = {fe(t['balance'])}",
                      T("（每个月的明细：把鼠标停在表格里对应的数字上）", "(Monatsdetails: Maus auf die Zahl in der Tabelle)")])
