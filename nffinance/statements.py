"""平台账单 PDF（Lieferando / foodora / wolt）解析。用 pypdf 读文字，返回每张账单的：
期间、账单日期、账单销售额、抽成（含税 / 增值税 / 不含税）、实际到账金额。金额全部为整数分。

约定（已用 2026 年 10、11 月 25 份账单核对）：
- 抽成 = 平台开给你的费用（含 20% 增值税）；到账 = 账单上实际打款的金额（没有打款的周为 0，余额结转到下一周）。
- 收入（到账口径）= 到账 + 抽成，所以 收入 − 抽成 = 到账。
- Global Payments（刷卡）：'Gesamtbetrag aus TRX' = 终端刷卡总额，'Gutschrift auf Ihr Bankkonto' = 到账，
  抽成 = 总额 − 到账（= Disagio + 增值税 − DCC 返还）；平台代号 card。
- Lieferando：服务费、TopRank 推广费、管理费、TakeawayBox 等；账单页 'Auszahlung auf das Bankkonto' 才是打款。
- foodora：'Rechnungsbetrag' = 费用（含 Flash Deal 费），'Auszahlungsbetrag' = 打款。
- wolt：用 Auszahlungsbericht（对账单）；Wolt 代收的配送费 / 服务费又被开进发票里，两边相抵，所以抽成 = 发票总额 − 配送费与服务费。
  wolt 对账单里没有分开的增值税，按 20% 拆分（增值税估算）。
"""
import hashlib
import io
import re
import zipfile
from datetime import date
from decimal import Decimal


def _cents(s: str) -> int:
    s = s.replace("\u200e", "").replace(" ", "")
    neg = s.startswith("-")
    s = s.lstrip("-")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    v = int((Decimal(s) * 100).quantize(Decimal(1)))
    return -v if neg else v


def _text(data: bytes, max_pages=None) -> str:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(data))
    pages = r.pages if max_pages is None else r.pages[:max_pages]
    t = "\n".join((p.extract_text() or "") for p in pages)
    return re.sub(r"\s+", " ", t.replace("\u200e", ""))


def _d(dd, mm, yy):
    return date(int(yy), int(mm), int(dd)).isoformat()


def _key(platform, start, end, payout, fees):
    return hashlib.sha1(f"{platform}|{start}|{end}|{payout}|{fees}".encode()).hexdigest()[:16]


def parse_text(t: str):
    """解析已经抽出来的文字；不是支持的账单返回 None。"""
    if "Auszahlungsbericht" in t and "Wolt" in t:
        return _wolt(t)
    if "Lieferando.at (" in t and "Gesamtbetrag dieser Rechnung" in t:
        return _lieferando(t)
    if "foodora" in t.lower() or "Delivery Hero" in t:
        if "Auszahlungsbetrag" in t and "Rechnungsbetrag" in t:
            return _foodora(t)
    return None


def parse_pdf(data: bytes):
    head = _text(data, 2)       # Global Payments 对账单有几十页逐笔明细，汇总在前两页：只读前两页
    if "Global Payments" in head and "Abrechnungszeitraum" in head:
        return _globalpayments(head)
    return parse_text(_text(data))


def parse_zip(data: bytes, name: str = ""):
    """递归读 zip 里的所有 pdf（zip 里还有 zip 也行）。返回 [(文件名, 解析结果或 None)]。"""
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in sorted(z.namelist()):
            if n.endswith("/"):
                continue
            low = n.lower()
            if low.endswith(".pdf"):
                try:
                    out.append((n, parse_pdf(z.read(n))))
                except Exception:
                    out.append((n, None))
            elif low.endswith(".zip"):
                out += parse_zip(z.read(n), n)
    return out


def _lieferando(t):
    m = re.search(r"Lieferando\.at \((\d\d)-(\d\d)-(\d{4}) bis einschließlich (\d\d)-(\d\d)-(\d{4})\): (\d+) Bestellungen im Wert von € ([\d.,]+)", t)
    inv = re.search(r"Gesamtbetrag dieser Rechnung € ([\d.,]+)", t)
    if not (m and inv):
        return None
    vat = re.search(r"MwSt\. \(20% von € [\d.,]+\) € ([\d.,]+)", t)
    net = re.search(r"Zwischensumme € ([\d.,]+)", t)
    pay = re.search(r"Auszahlung auf das Bankkonto .*? € ([\d.,]+)", t)
    dt = re.search(r"Datum: (\d\d)-(\d\d)-(\d{4})", t)
    no = re.search(r"Rechnungsnummer: (\d+)", t)
    start, end = _d(m[1], m[2], m[3]), _d(m[4], m[5], m[6])
    fees = _cents(inv[1])
    payout = _cents(pay[1]) if pay else 0
    return {"platform": "lieferando", "start": start, "end": end, "inv_date": _d(dt[1], dt[2], dt[3]) if dt else end,
            "sales": _cents(m[8]), "fees": fees, "vat": _cents(vat[1]) if vat else fees - fees * 100 // 120,
            "net": _cents(net[1]) if net else None, "payout": payout, "orders": int(m[7]), "doc_no": no[1] if no else "",
            "key": _key("lieferando", start, end, payout, fees)}


def _foodora(t):
    z = re.search(r"Zeitraum (\d\d)\.(\d\d)\.(\d{4}) bis (\d\d)\.(\d\d)\.(\d{4})", t)
    fee = re.search(r"\(1\) Rechnungsbetrag ([\d.,]+) EUR", t)
    po = re.search(r"Auszahlungsbetrag = \(1\) \+ \(2\) (-?)([\d.,]+) EUR", t)
    if not (z and fee and po):
        return None
    on = re.search(r"vereinnahmte Online-Zahlungen -?([\d.,]+) EUR", t)
    net = re.search(r"Rechnungssumme netto ([\d.,]+) EUR", t)
    rg = re.search(r"Rechnungsdatum: (\d\d)\.(\d\d)\.(\d{4})", t)
    no = re.search(r"Rechnungsnummer:? ?(\S+)", t)
    start, end = _d(z[1], z[2], z[3]), _d(z[4], z[5], z[6])
    fees = _cents(fee[1])
    payout = _cents(po[2]) * (1 if po[1] == "-" else -1)   # 'Auszahlungsbetrag -382,00' = 打给你 382,00
    net_c = _cents(net[1]) if net else None
    return {"platform": "foodora", "start": start, "end": end, "inv_date": _d(rg[1], rg[2], rg[3]) if rg else end,
            "sales": _cents(on[1]) if on else 0, "fees": fees, "vat": (fees - net_c) if net_c is not None else fees - fees * 100 // 120,
            "net": net_c, "payout": payout, "orders": None, "doc_no": no[1] if no else "",
            "key": _key("foodora", start, end, payout, fees)}


def _wolt(t):
    z = re.search(r"Leistungszeitraum (\d\d)\.(\d\d)\.(\d{4}) - (\d\d)\.(\d\d)\.(\d{4})", t)
    inv = re.search(r"Rechnung von Wolt an Händler gesamt -?([\d.,]+)", t)
    pay = re.search(r"Zahlungsbetrag (-?[\d.,]+)", t)
    if not (z and inv and pay):
        return None
    goods = re.findall(r"Gesamt, verkaufte Waren (-?[\d.,]+)", t)
    svc = re.findall(r"Verkaufte Lieferungen und Dienstleistungen insgesamt (-?[\d.,]+)", t)
    cor = re.findall(r"Auszahlungskorrekturen (-?[\d.,]+)", t)
    rg = re.search(r"Rechnungsdatum (\d\d)\.(\d\d)\.(\d{4})", t)
    start, end = _d(z[1], z[2], z[3]), _d(z[4], z[5], z[6])
    passthrough = _cents(svc[-1]) if svc else 0
    fees = _cents(inv[1]) - passthrough           # 真正的抽成：发票总额 − 代收的配送费 / 服务费（两边相抵）
    payout = _cents(pay[1])
    sales = (_cents(goods[-1]) if goods else 0) + (_cents(cor[-1]) if cor else 0)
    vat = fees - fees * 100 // 120                # 估算：按 20% 拆分
    return {"platform": "wolt", "start": start, "end": end, "inv_date": _d(rg[1], rg[2], rg[3]) if rg else end,
            "sales": sales, "fees": fees, "vat": vat, "net": fees - vat, "payout": payout, "orders": None,
            "doc_no": f"{start}_{end}", "vat_estimated": True, "key": _key("wolt", start, end, payout, fees)}


def _globalpayments(t):
    """Global Payments 刷卡结算单（Rechnung / Abrechnung）。"""
    z = re.search(r"Abrechnungszeitraum: (\d\d)\.(\d\d)\.(\d{4}) - (\d\d)\.(\d\d)\.(\d{4})", t)
    pay = re.search(r"Gutschrift auf Ihr Bankkonto EUR (-?[\d.,]+)", t)
    gross = re.search(r"Gesamtbetrag aus TRX (-?[\d.,]+)", t)
    if not (z and pay and gross):
        return None
    vat = re.search(r"MwSt\./Steuer 20% ([\d.,]+)-?", t)
    dcc = re.search(r"DCC-Rabatt exkl\.Steuer ([\d.,]+)", t)
    dis = re.search(r"Disagio exkl\. Steuer ([\d.,]+)-?", t)
    rg = re.search(r"Rechnungsdatum: (\d\d)\.(\d\d)\.(\d{4})", t)
    ab = re.search(r"Abrechnung per: (\d\d)\.(\d\d)\.(\d{4})", t)
    no = re.search(r"Rechnungsnummer: (\d+)", t)
    start, end = _d(z[1], z[2], z[3]), _d(z[4], z[5], z[6])
    payout, sales = _cents(pay[1]), _cents(gross[1])
    fees = sales - payout                                  # = Disagio + 增值税 − DCC 返还
    if dis and vat:                                        # 交叉检查：与账单上的费用项相差超过 5 € 就不信，当作读不出来
        listed = _cents(dis[1]) + _cents(vat[1]) - (_cents(dcc[1]) if dcc else 0)
        if abs(listed - fees) > 500:
            return None
    inv = rg or ab
    return {"platform": "card", "start": start, "end": end, "inv_date": _d(inv[1], inv[2], inv[3]) if inv else end,
            "sales": sales, "fees": fees, "vat": _cents(vat[1]) if vat else fees - fees * 100 // 120,
            "net": None, "payout": payout, "orders": None, "doc_no": no[1] if no else "",
            "key": _key("card", start, end, payout, fees)}
