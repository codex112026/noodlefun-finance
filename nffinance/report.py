import os
from datetime import datetime, date as _date
from xml.sax.saxutils import escape as _esc

from . import analysis as A

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import payroll as P
from . import yearly
from .db import CHANNELS
from .i18n import fmt_eur
from .paths import resource_path

RED = colors.HexColor("#AB0D0C")
LIGHT = colors.HexColor("#F6E9E9")

_FONT = None


def _font() -> str:
    """优先使用 Windows 自带微软雅黑（含中文与德语变音符号），失败则退回内置 CID 字体。"""
    global _FONT
    if _FONT:
        return _FONT
    candidates = [
        (r"C:\Windows\Fonts\msyh.ttc", 0),
        (r"C:\Windows\Fonts\simsun.ttc", 0),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", None),
    ]
    for path, idx in candidates:
        if os.path.exists(path):
            try:
                f = TTFont("NFBody", path, subfontIndex=idx) if idx is not None else TTFont("NFBody", path)
                pdfmetrics.registerFont(f)
                _FONT = "NFBody"
                return _FONT
            except Exception:
                continue
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    _FONT = "STSong-Light"
    return _FONT


def _styles():
    f = _font()
    return {
        "title": ParagraphStyle("t", fontName=f, fontSize=18, leading=22, textColor=colors.white),
        "sub": ParagraphStyle("s", fontName=f, fontSize=10, leading=13, textColor=colors.white),
        "h": ParagraphStyle("h", fontName=f, fontSize=12, leading=16, textColor=RED, spaceBefore=10, spaceAfter=4),
        "cell": ParagraphStyle("c", fontName=f, fontSize=8.5, leading=11),
    }


def _header(title, subtitle, width, st):
    logo = Image(str(resource_path("assets/logo_banner.png")), width=5.2 * cm, height=5.2 * cm * 445 / 905)
    right = [Paragraph(title, st["title"]), Paragraph(subtitle, st["sub"])]
    t = Table([[logo, right]], colWidths=[5.6 * cm, width - 5.6 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), RED),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def _table(data, col_widths, num_cols=(), total_row=True, font=None):
    f = font or _font()
    t = Table(data, colWidths=col_widths, repeatRows=1)
    style = [
        ("FONTNAME", (0, 0), (-1, -1), f),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("BACKGROUND", (0, 0), (-1, 0), RED),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#CCCCCC")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAF5F5")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    for c in num_cols:
        style.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
    if total_row and len(data) > 2:
        style += [("BACKGROUND", (0, -1), (-1, -1), LIGHT), ("LINEABOVE", (0, -1), (-1, -1), 0.8, RED)]
    t.setStyle(TableStyle(style))
    return t


def _footer(tr):
    f = _font()

    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont(f, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawString(1.5 * cm, 1 * cm, f"Noodle Fun · {tr('generated')}: {datetime.now():%d.%m.%Y %H:%M}")
        canvas.drawRightString(A4[0] - 1.5 * cm, 1 * cm, tr("page", n=doc.page))
        canvas.restoreState()

    return draw


def payroll_label(tr, basis):
    return f"{tr('payroll_expense')} ({tr('basis_payable') if basis == 'payable' else tr('basis_paid')})"


def _payroll_table(prow, tr, st, width):
    data = [[tr("worker"), tr("sum_payable"), tr("transfer"), tr("cash_paid"), tr("sum_paid"), tr("sum_cum")]]
    for w, r in prow:
        name = w["name"] + ("" if w["active"] else f" ({tr('status_left')})")
        data.append([Paragraph(_esc(name), st["cell"]), fmt_eur(r["total"]), fmt_eur(r["transfer"]), fmt_eur(r["cash"]),
                     fmt_eur(r["paid"]), fmt_eur(r["cum"])])
    data.append([tr("total"), fmt_eur(sum(r["total"] for _w, r in prow)), fmt_eur(sum(r["transfer"] for _w, r in prow)),
                 fmt_eur(sum(r["cash"] for _w, r in prow)), fmt_eur(sum(r["paid"] for _w, r in prow)),
                 fmt_eur(sum(r["cum"] for _w, r in prow))])
    cw = [width * 0.22] + [width * 0.156] * 5
    return _table(data, cw, num_cols=(1, 2, 3, 4, 5))


def _sum_channels(rows):
    return {c: sum(r[c] for r in rows) for c in CHANNELS}


def _cat_totals(exps):
    out = {}
    for e in exps:
        out[e["category"]] = out.get(e["category"], 0) + e["amount"]
    return dict(sorted(out.items()))


def _summary_blocks(story, st, tr, ch_totals, cat_totals, width, overview=None):
    income = sum(ch_totals.values())
    spent = sum(cat_totals.values())
    story.append(Paragraph(tr("by_channel"), st["h"]))
    data = [[tr("channel"), tr("amount")]] + [[tr(c), fmt_eur(ch_totals[c])] for c in CHANNELS]
    data.append([tr("total_income"), fmt_eur(income)])
    story.append(_table(data, [width * 0.6, width * 0.4], num_cols=(1,)))
    story.append(Paragraph(tr("by_category"), st["h"]))
    data = [[tr("category"), tr("amount")]] + [[k, fmt_eur(v)] for k, v in cat_totals.items()]
    if not cat_totals:
        data.append([tr("no_data"), ""])
    data.append([tr("total_expenses"), fmt_eur(spent)])
    story.append(_table(data, [width * 0.6, width * 0.4], num_cols=(1,)))
    story.append(Spacer(1, 8))
    bal = Table([[tr("balance"), fmt_eur(income - spent)]], colWidths=[width * 0.6, width * 0.4])
    bal.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), _font()), ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("BACKGROUND", (0, 0), (-1, -1), LIGHT), ("BOX", (0, 0), (-1, -1), 0.8, RED),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    if overview:  # 总数一览：紧贴结余上方，并与结余保持在同一页
        t = _table([[tr("overview"), tr("amount")]] + [[k, fmt_eur(v)] for k, v in overview],
                   [width * 0.6, width * 0.4], num_cols=(1,), total_row=False)
        story.append(KeepTogether([t, Spacer(1, 8), bal]))
        return
    story.append(bal)


def _exp_table(exps, st, tr, width):
    cell = st["cell"]
    data = [[tr("date"), tr("category"), tr("note"), tr("amount")]]
    for e in exps:
        d = _date.fromisoformat(e["date"]).strftime("%d.%m.%Y")
        data.append([d, Paragraph(_esc(e["category"]), cell), Paragraph(_esc(e["note"] or ""), cell), fmt_eur(e["amount"])])
    if not exps:
        return Paragraph(tr("no_data"), cell)
    data.append(["", "", tr("total"), fmt_eur(sum(e["amount"] for e in exps))])
    return _table(data, [2.2 * cm, 4 * cm, width - 2.2 * cm - 4 * cm - 3 * cm, 3 * cm], num_cols=(3,))


def build_daily(path, db, iso_date, tr):
    st = _styles()
    width = A4[0] - 3 * cm
    d = _date.fromisoformat(iso_date)
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=1.5 * cm, rightMargin=1.5 * cm,
                            topMargin=1.5 * cm, bottomMargin=1.8 * cm, title=f"{tr('report_daily')} {d:%d.%m.%Y}")
    story = [_header(tr("report_daily"), f"{d:%d.%m.%Y}", width, st), Spacer(1, 8)]
    rev = db.get_revenue(iso_date)
    ch = {c: (rev[c] if rev else 0) for c in CHANNELS}
    story.append(Paragraph(tr("tab_revenue"), st["h"]))
    data = [[tr("channel"), tr("amount")]] + [[tr(c), fmt_eur(ch[c])] for c in CHANNELS]
    data.append([tr("total_income"), fmt_eur(sum(ch.values()))])
    story.append(_table(data, [width * 0.6, width * 0.4], num_cols=(1,)))
    if rev and rev["note"]:
        story.append(Spacer(1, 4))
        story.append(Paragraph(f"{tr('note')}: {_esc(rev['note'])}", st["cell"]))
    exps = db.expenses_on(iso_date)
    story.append(Paragraph(tr("expense_list"), st["h"]))
    story.append(_exp_table(exps, st, tr, width))
    story.append(Spacer(1, 10))
    bal = sum(ch.values()) - sum(e["amount"] for e in exps)
    t = Table([[tr("balance"), fmt_eur(bal)]], colWidths=[width * 0.6, width * 0.4])
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), _font()), ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("BACKGROUND", (0, 0), (-1, -1), LIGHT), ("BOX", (0, 0), (-1, -1), 0.8, RED),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(t)
    foot = _footer(tr)
    doc.build(story, onFirstPage=foot, onLaterPages=foot)


def build_monthly(path, db, year, month, tr, include_expense_detail=True):
    st = _styles()
    width = A4[0] - 3 * cm
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=1.5 * cm, rightMargin=1.5 * cm,
                            topMargin=1.5 * cm, bottomMargin=1.8 * cm, title=f"{tr('report_monthly')} {month:02d}/{year}")
    story = [_header(tr("report_monthly"), f"{month:02d} / {year}", width, st), Spacer(1, 8)]
    rows = db.revenues_in_month(year, month)
    exps = db.expenses_in_month(year, month)

    story.append(Paragraph(tr("daily_revenue_table"), st["h"]))
    if rows:
        head = [tr("date")] + [tr(c) for c in CHANNELS] + [tr("total")]
        data = [head]
        for r in rows:
            d = _date.fromisoformat(r["date"]).strftime("%d.%m.")
            data.append([d] + [fmt_eur(r[c]) for c in CHANNELS] + [fmt_eur(sum(r[c] for c in CHANNELS))])
        tot = _sum_channels(rows)
        data.append([tr("total")] + [fmt_eur(tot[c]) for c in CHANNELS] + [fmt_eur(sum(tot.values()))])
        cw = [1.5 * cm] + [(width - 1.5 * cm - 2.6 * cm) / 5] * 5 + [2.6 * cm]
        t = _table(data, cw, num_cols=range(1, 7))
        t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 7.5)]))
        story.append(t)
    else:
        story.append(Paragraph(tr("no_data"), st["cell"]))
    if db.get_setting("report_basis", "cash") == "cash":
        story.append(Paragraph(tr("daily_ref_note"), st["cell"]))

    if include_expense_detail:  # 不含明细时，只在汇总里显示「按类别的支出」
        story.append(Paragraph(tr("expense_list"), st["h"]))
        story.append(_exp_table(exps, st, tr, width))
    ms = A.month_summary(db, year, month)
    prow, basis, pay_total = ms["prow"], ms["basis"], ms["pay_total"]
    cats = _cat_totals(exps)
    if prow:
        story.append(Paragraph(tr("payroll_expense"), st["h"]))
        story.append(_payroll_table(prow, tr, st, width))
    if ms["gap"]:
        _platform_table(story, st, tr, ms["gap"], width)
    if pay_total:
        cats[payroll_label(tr, basis)] = pay_total
    if ms["commission"]:
        cats[tr("platform_gap")] = ms["commission"]
    story.append(Paragraph(tr("summary"), st["h"]))
    if ms["mode"] == "cash":
        story.append(Paragraph(tr("cash_note"), st["cell"]))
        if ms["missing"]:
            story.append(Paragraph(tr("missing_note", c=", ".join(tr(c) for c in ms["missing"])), st["cell"]))
    regular = sum(e["amount"] for e in exps)
    overview = [(tr("total_income"), ms["income"]),
                (tr("total_expenses"), regular + pay_total + ms["commission"]),
                ("   " + tr("ov_regular"), regular),
                ("   " + tr("ov_payroll") + f" ({tr('basis_payable') if basis == 'payable' else tr('basis_paid')})", pay_total)]
    if ms["commission"]:
        overview.append(("   " + tr("platform_gap"), ms["commission"]))
    if prow:
        overview += [(tr("payroll_expense") + " · " + tr("sum_payable"), sum(r["total"] for _w, r in prow)),
                     (tr("payroll_expense") + " · " + tr("sum_paid"), sum(r["paid"] for _w, r in prow)),
                     (tr("payroll_expense") + " · " + tr("sum_cum"), sum(r["cum"] for _w, r in prow))]
    _summary_blocks(story, st, tr, ms["channels"], cats, width, overview)
    _profit_blocks(story, st, tr, db, year, month, width)
    _funds_blocks(story, st, tr, db, year, month, width)   # 最后：店内盈亏与资金结余
    foot = _footer(tr)
    doc.build(story, onFirstPage=foot, onLaterPages=foot)


def _pct(x):
    return f"{x * 100:.1f} %".replace(".", ",")


def _platform_table(story, st, tr, gap, width, ref=False):
    items = [Paragraph(tr("gap_ref") if ref else tr("platform_gap"), st["h"])]
    data = [[tr("channel"), tr("gap_gross"), tr("gap_payout"), tr("gap_diff")]]
    for c, v in gap.items():
        data.append([tr(c), fmt_eur(v["gross"]), fmt_eur(v["payout"]), fmt_eur(v["gap"])])
    data.append([tr("total"), fmt_eur(sum(v["gross"] for v in gap.values())), fmt_eur(sum(v["payout"] for v in gap.values())),
                 fmt_eur(sum(v["gap"] for v in gap.values()))])
    items.append(_table(data, [width * 0.25] + [width * 0.25] * 3, num_cols=(1, 2, 3)))
    items.append(Paragraph(tr("gap_note_cash") if ref else tr("gap_note"), st["cell"]))
    story.append(KeepTogether(items))


def _profit_blocks(story, st, tr, db, y, m, width):
    try:
        target = float(db.get_setting("target_margin", "10")) / 100
    except ValueError:
        target = 0.10
    p = A.profit(db, y, m, target)
    story.append(Paragraph(tr("profit_title"), st["h"]))
    R = p["revenue"]
    rows = [("pr_revenue_cash" if p["summary"]["mode"] == "cash" else "pr_revenue", R), ("pr_food", p["food"]), ("platform_gap", p["commission"]), ("pr_gross", p["gross_profit"]),
            ("pr_labor", p["labor"]), ("pr_fixed", p["fixed"]), ("pr_other", p["other"])]
    if p["adjust"]:
        rows.append(("pr_adjust", -p["adjust"]))
    rows += [("pr_total_cost", p["total_cost"]), ("pr_profit", p["profit"])]
    data = [[tr("pr_item"), tr("amount"), tr("pr_pct"), tr("pr_per100")]]
    for key, v in rows:
        pct = _pct(v / R) if R > 0 else ""
        per = fmt_eur(int(round(v * 10000 / R))) if R > 0 else ""
        data.append([tr(key), fmt_eur(v), pct, per])
    t = _table(data, [width * 0.46, width * 0.18, width * 0.16, width * 0.2], num_cols=(1, 2, 3), total_row=False)
    story.append(t)
    note = tr("pr_basis_note", b=tr("basis_payable") if p["summary"]["basis"] == "payable" else tr("basis_paid"))
    if p["adjust"]:
        note += "  " + tr("pr_adjust_note", a=fmt_eur(p["adjust"]), n=_esc(p["adjust_note"] or "-"))
    story.append(Paragraph(note, st["cell"]))
    if R <= 0:
        story.append(Paragraph(tr("pr_no_revenue"), st["cell"]))
        return
    lines = [f"{tr('pr_prime')}: {fmt_eur(p['prime'])} ({_pct(p['ratio']['prime'])})"]
    if p.get("break_even"):
        lines.append(f"{tr('pr_be')}: {fmt_eur(int(p['break_even']))}")
    if p["profit"] < 0:
        lines.append(f"{tr('pr_up_be')}: {_pct(p['price_up_break_even'])}")
    if p.get("price_up_target") is not None and p["profit"] < R * target:
        lines.append(f"{tr('pr_up_target', t=_pct(target))}: {_pct(p['price_up_target'])}")
    for ln in lines:
        story.append(Paragraph(ln, st["cell"]))


def _funds_blocks(story, st, tr, db, y, m, width):
    f = A.funds(db, y, m)
    s = f["summary"]
    items = [Paragraph(tr("fd_title"), st["h"])]
    basis_txt = tr("basis_payable") if s["basis"] == "payable" else tr("basis_paid")
    head = [[tr("fd_pnl") + f" ({basis_txt})", fmt_eur(s["profit"])]]
    timing = s["timing"]
    if timing:
        head.append([tr("fd_timing"), fmt_eur(timing)])
    if s["basis"] != "paid" or timing:
        head.append([tr("fd_result_cb"), fmt_eur(f["result_cash_basis"])])
    items.append(_table([[tr("fd_pnl_h"), tr("amount")]] + head, [width * 0.7, width * 0.3], num_cols=(1,), total_row=False))
    if f["opening"] is None:
        items.append(Paragraph(tr("fd_no_open"), st["cell"]))
        story.append(KeepTogether(items))
        return
    o, c, u = f["opening"], f["calc"], f["used"]
    ot = o["cash"] + o["bank"]
    dep = f["deposits"]
    src = tr("fd_mode_manual") if f["mode"] == "manual" else tr("fd_mode_software")
    mark = lambda flag: " *" if flag else ""  # noqa: E731
    data = [[tr("pr_item"), tr("cash"), tr("fd_bank"), tr("total")],
            [tr("fd_open") + f" ({src})", fmt_eur(o["cash"]), fmt_eur(o["bank"]), fmt_eur(ot)],
            [tr("fd_result_cb"), "", "", fmt_eur(f["result_cash_basis"])],
            [tr("fd_deposit"), fmt_eur(-dep), fmt_eur(dep), fmt_eur(0)],
            [tr("fd_close_calc"), fmt_eur(c["cash"]), fmt_eur(c["bank"]), fmt_eur(c["total"])],
            [tr("fd_close_used"), fmt_eur(u["cash"]) + mark(u["cash_manual"]), fmt_eur(u["bank"]) + mark(u["bank_manual"]), fmt_eur(u["total"])],
            [tr("fd_gap"), "", "", fmt_eur(f["model_gap"])],
            [tr("fd_change"), "", "", fmt_eur(f["change"])]]
    items.append(Spacer(1, 6))
    items.append(_table(data, [width * 0.43, width * 0.19, width * 0.19, width * 0.19], num_cols=(1, 2, 3), total_row=False))
    items.append(Paragraph(tr("fd_note"), st["cell"]))
    story.append(KeepTogether(items))


def build_yearly(path, db, year, tr):
    """年报：每月收入 / 支出 / 节余 / 累计节余，全年按渠道、按类别合计，以及全年结余。"""
    st = _styles()
    width = A4[0] - 3 * cm
    basis = db.get_setting("payroll_basis", "payable")
    ov = yearly.year_overview(db, year, basis)
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=1.5 * cm, rightMargin=1.5 * cm, topMargin=1.5 * cm,
                            bottomMargin=1.8 * cm, title=f"{tr('report_yearly')} {year}")
    story = [_header(tr("report_yearly"), str(year), width, st), Spacer(1, 8)]
    data = [[tr("month"), tr("income"), tr("year_expense_all"), tr("year_of_which_pay"), tr("month_balance_col"),
             tr("cum_balance")]]
    for x in ov["months"]:
        data.append([f"{x['m']:02d} / {year}", fmt_eur(x["income"]), fmt_eur(x["expense"]), fmt_eur(x["payroll"]),
                     fmt_eur(x["balance"]), fmt_eur(x["cum"])])
    t = ov["total"]
    data.append([tr("year_total"), fmt_eur(t["income"]), fmt_eur(t["expense"]), fmt_eur(t["payroll"]),
                 fmt_eur(t["balance"]), fmt_eur(t["balance"])])
    story.append(_table(data, [width * 0.14] + [width * 0.172] * 5, num_cols=(1, 2, 3, 4, 5)))
    cats = dict(ov["categories"])
    if ov["payroll_total"]:
        cats[payroll_label(tr, basis)] = ov["payroll_total"]
    story.append(Paragraph(tr("by_channel"), st["h"]))
    ch = [[tr("channel"), tr("amount")]] + [[tr(c), fmt_eur(ov["channels"][c])] for c in CHANNELS]
    ch.append([tr("total_income"), fmt_eur(t["income"])])
    story.append(_table(ch, [width * 0.6, width * 0.4], num_cols=(1,)))
    story.append(Paragraph(tr("by_category"), st["h"]))
    cat = [[tr("category"), tr("amount")]] + [[k, fmt_eur(v)] for k, v in cats.items()]
    if not cats:
        cat.append([tr("no_data"), ""])
    cat.append([tr("total_expenses"), fmt_eur(t["expense"])])
    story.append(_table(cat, [width * 0.6, width * 0.4], num_cols=(1,)))
    story.append(Spacer(1, 10))
    bal = Table([[f"{tr('year_balance')} {year}", fmt_eur(t["balance"])]], colWidths=[width * 0.6, width * 0.4])
    bal.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), _font()), ("FONTSIZE", (0, 0), (-1, -1), 12),
        ("BACKGROUND", (0, 0), (-1, -1), LIGHT), ("BOX", (0, 0), (-1, -1), 0.8, RED),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"), ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(bal)
    foot = _footer(tr)
    doc.build(story, onFirstPage=foot, onLaterPages=foot)
