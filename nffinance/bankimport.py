"""银行流水导入（无界面部分）：读取 CSV / XLSX / XLS，识别列，解析出每笔交易。"""
import csv
import hashlib
import io
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .i18n import fmt_eur

DATE_KEYS = ["buchungsdatum", "buchungstag", "buchungsdat", "booking date", "bookingdate", "datum", "date",
             "valuta", "value date", "日期", "buchung"]
AMOUNT_KEYS = ["betrag", "umsatz", "amount", "summe", "金额"]
CREDIT_KEYS = ["haben", "gutschrift", "credit", "einnahmen", "收入"]
DEBIT_KEYS = ["soll", "lastschrift", "debit", "ausgaben", "支出"]
DESC_KEYS = ["buchungstext", "verwendungszweck", "zahlungsreferenz", "partnername", "partner", "empf", "auftraggeber",
             "beschreibung", "description", "reference", "details", "mitteilung", "text", "name", "info", "摘要", "说明"]
DESC_EXCLUDE = ["iban", "bic", "swift", "kontonummer", "bankleitzahl", "blz", "währung", "waehrung", "currency",
                "eigen", "überprüfung", "ueberpruefung", "registriert", "valuta"]
INTERNAL_HINTS = ["barauszahlung", "sb-auszahlung", "bareinzahlung", "geldautomat", "bankomat-abhebung", "取现", "存现"]
INCOME_HINTS = {  # 收入说明里的关键词 → 营业额渠道
    "lieferando": "lieferando", "takeaway": "lieferando", "foodora": "foodora", "delivery hero": "foodora",
    "wolt": "wolt", "karte": "card", "visa": "card", "mastercard": "card", "payone": "card", "worldline": "card",
    "nexi": "card", "six payment": "card", "first data": "card", "terminal": "card", "bankomat": "card",
    "global payments": "card", "takeawaycom": "lieferando", "takeaway.com": "lieferando",
}


@dataclass
class Txn:
    date: date
    cents: int          # 正=收入，负=支出
    desc: str
    key: str = ""       # 去重用的指纹
    done: bool = False  # 之前已导入过
    auto: bool = False  # 软件自动计算出来的行（不在银行文件里），如刷卡手续费差额
    off: bool = False   # 自动行默认不勾选（需要用户先核对）


# ------------------------------------------------------------------ 读文件
def _decode(data: bytes) -> str:
    """按 BOM / 空字节判断 UTF-16（Erste George 导出的 CSV 就是 UTF-16 LE），再依次尝试 UTF-8、cp1252。"""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    if data[:3] == b"\xef\xbb\xbf":
        return data[3:].decode("utf-8")
    head = data[:400]
    if head and head.count(b"\x00") > len(head) // 4:  # 没有 BOM 的 UTF-16
        enc = "utf-16-le" if head[1:2] == b"\x00" else "utf-16-be"
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _sniff(text: str) -> str:
    """分别用 ; , Tab | 解析前 30 行，选「字段数最多且各行一致」的分隔符（引号里的逗号不会误判）。"""
    lines = [l for l in text.splitlines()[:30] if l.strip()]
    best, best_score = ";", 0.0
    for d in (";", ",", "\t", "|"):
        try:
            counts = [len(r) for r in csv.reader(lines, delimiter=d)]
        except csv.Error:
            continue
        if not counts:
            continue
        mode = max(set(counts), key=counts.count)
        score = (mode - 1) * counts.count(mode) / len(counts)
        if score > best_score:
            best, best_score = d, score
    return best


def read_table(path: str):
    """返回 (行列表, 来源说明)。单元格保留原始类型（字符串 / 数字 / 日期）。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        for ws in wb.worksheets:
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            if any(any(c not in (None, "") for c in r) for r in rows):
                return rows, ws.title
        return [], ""
    if ext == ".xls":
        import xlrd
        book = xlrd.open_workbook(path)
        sh = book.sheet_by_index(0)
        rows = []
        for r in range(sh.nrows):
            row = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    row.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                else:
                    row.append(cell.value if cell.value != "" else None)
            rows.append(row)
        return rows, sh.name
    with open(path, "rb") as f:
        text = _decode(f.read())
    delim = _sniff(text)
    return [row for row in csv.reader(io.StringIO(text), delimiter=delim)], "CSV"


# ------------------------------------------------------------------ 列识别
def _s(v) -> str:
    return "" if v is None else str(v).strip()


def _match(header: str, keys) -> int:
    h = header.lower()
    for i, k in enumerate(keys):
        if k in h:
            return i
    return 99


def guess_header_row(rows) -> int:
    best, best_score = 0, 0
    for i, row in enumerate(rows[:40]):
        cells = [_s(c).lower() for c in row]
        score = sum(1 for c in cells if c and any(k in c for k in
                    DATE_KEYS + AMOUNT_KEYS + CREDIT_KEYS + DEBIT_KEYS + DESC_KEYS))
        if score > best_score:
            best, best_score = i, score
    if best_score >= 2:
        return best
    for i, row in enumerate(rows[:40]):
        if sum(1 for c in row if _s(c)) >= 3:
            return i
    return 0


def headers_of(rows, header_idx):
    row = rows[header_idx] if 0 <= header_idx < len(rows) else []
    return [(_s(c) or f"#{i + 1}") for i, c in enumerate(row)]


def detect_columns(headers):
    """返回 {'date','amount','credit','desc':[...]}（列下标；找不到为 -1 / 空列表）。"""
    def best(keys, exclude=()):
        cand = [(_match(h, keys), i) for i, h in enumerate(headers) if i not in exclude and _match(h, keys) < 99]
        return min(cand)[1] if cand else -1

    date_c = best(DATE_KEYS)
    amount_c = best(AMOUNT_KEYS)
    credit_c = -1
    if amount_c < 0:  # 收入/支出分两列
        debit, credit = best(DEBIT_KEYS), best(CREDIT_KEYS)
        if debit >= 0 and credit >= 0:
            amount_c, credit_c = debit, credit
    cand = [(_match(h, DESC_KEYS), i) for i, h in enumerate(headers)
            if _match(h, DESC_KEYS) < 99 and i not in (date_c, amount_c, credit_c)
            and not any(x in h.lower() for x in DESC_EXCLUDE)]
    desc = sorted(i for _m, i in sorted(cand)[:3])  # 取最相关的 3 列，按原列顺序排列
    return {"date": date_c, "amount": amount_c, "credit": credit_c, "desc": desc}


# ------------------------------------------------------------------ 解析
def parse_amount(v):
    """'-1.234,56' / '1234.56' / '€ 12,50' / '(12.50)' / 数字 → Decimal；无法解析返回 None。"""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = str(v).strip()
    neg = s.startswith("(") and s.endswith(")") or s.endswith("-") or s.startswith("-") or s.startswith("−")
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:
        s = s.replace(",", ".") if (s.count(",") == 1 and len(s.split(",")[1]) <= 2) else s.replace(",", "")
    elif "." in s:
        if not (s.count(".") == 1 and len(s.split(".")[1]) <= 2):
            s = s.replace(".", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -d if neg else d


_DATE_FORMATS = ["%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y %H:%M:%S",
                 "%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y%m%d"]


def parse_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)) and 20000 < v < 80000:  # Excel 序列号
        return (datetime(1899, 12, 30) + timedelta(days=int(v))).date()
    s = _s(v)
    if not s:
        return None
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    m = re.match(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    return date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None


def norm_desc(desc: str) -> str:
    return re.sub(r"\s+", " ", desc.lower()).strip()


def rule_key(desc: str) -> str:
    """说明里前 3 个字母词，用来记住「这类说明 → 哪个类别」。"""
    return " ".join(re.findall(r"[a-zäöüß\u4e00-\u9fff]{3,}", desc.lower())[:3])


def guess_channel(desc: str) -> str:
    d = desc.lower()
    for kw, ch in INCOME_HINTS.items():
        if kw in d:
            return ch
    return "card"


def build_txns(rows, header_idx, date_c, amount_c, credit_c=-1, desc_cols=(), reverse=False):
    """返回 (交易列表, 跳过的行数)。key 带出现序号，所以同一天同金额同说明的多笔不会被误当成重复。"""
    txns, skipped, seen = [], 0, {}
    for row in rows[header_idx + 1:]:
        if not any(_s(c) for c in row):
            continue
        get = lambda i: row[i] if 0 <= i < len(row) else None  # noqa: E731
        d = parse_date(get(date_c))
        a = parse_amount(get(amount_c))
        if credit_c >= 0:
            cr = parse_amount(get(credit_c))
            a = (abs(cr) if cr else Decimal(0)) - (abs(a) if a else Decimal(0)) if (cr or a) else None
        if d is None or a is None:
            skipped += 1
            continue
        cents = int((a * 100).quantize(Decimal(1), ROUND_HALF_UP))
        if reverse:
            cents = -cents
        desc = " | ".join(x for x in (_s(get(i)) for i in desc_cols) if x)
        base = f"{d.isoformat()}|{cents}|{norm_desc(desc)}"
        n = seen[base] = seen.get(base, 0) + 1
        txns.append(Txn(d, cents, desc, hashlib.sha1(f"{base}|{n}".encode("utf-8")).hexdigest()))
    return txns, skipped


def is_internal(desc: str) -> bool:
    """取现 / 存现等资金转移：通常不是支出或营业额，默认不勾选。"""
    d = desc.lower()
    return any(k in d for k in INTERNAL_HINTS)


# ------------------------------------------------------------------ 刷卡结算 → 自动生成手续费支出
CARD_FEE_CATEGORY = "刷卡机手续费"
_SETTLE_RE = re.compile(r"/REF\s+(\d+)\s+(\d{2})(\d{2})(\d{2})\b")
_AMT = r"(\d[\d\s]*,\d{2})(?=\s|/|$)"  # 银行会在长数字中间插空格，如 '1575 1,60' = 15751,60
_RE_B, _RE_D, _RE_U = (re.compile(rf"/{k}\s+{_AMT}") for k in "BDU")


def _cents_of(txt: str) -> int:
    return int((Decimal(re.sub(r"\s", "", txt).replace(",", ".")) * 100).quantize(Decimal(1), ROUND_HALF_UP))


def card_settlement(tx):
    """Global Payments 结算入账。银行说明格式：'KOMB /REF 编号 DDMMYY /B 总额 /D Disagio /U 增值税'。
    （已用 Global Payments 结算单核对：/B = 终端刷卡总额，/D = Disagio（不含税），/U = 增值税。）
    返回 dict(ref_no, ref_date, gross, disagio, ust)（金额为分），不是结算入账或解析不全返回 None。"""
    if tx.cents <= 0 or "global payments" not in tx.desc.lower():
        return None
    m = _SETTLE_RE.search(tx.desc)
    b, d, u = _RE_B.search(tx.desc), _RE_D.search(tx.desc), _RE_U.search(tx.desc)
    if not (m and b and d and u):
        return None
    try:
        ref_date = date(2000 + int(m.group(4)), int(m.group(3)), int(m.group(2)))
        return {"ref_no": m.group(1), "ref_date": ref_date, "gross": _cents_of(b.group(1)),
                "disagio": _cents_of(d.group(1)), "ust": _cents_of(u.group(1))}
    except (ValueError, InvalidOperation):
        return None


def card_fee_txns(txns):
    """为每笔刷卡结算入账生成「手续费 = 终端刷卡总额(/B) − 实际到账」支出行（即 Disagio + 增值税 − DCC 返还）。
    支出日期 = 到账日期。交叉检查：手续费与 /D + /U 相差超过 5 € 时不生成（说明格式可能变了）。
    返回 [(插入位置下标, Txn)]。"""
    out = []
    for i, tx in enumerate(txns):
        st = card_settlement(tx)
        if not st:
            continue
        fee = st["gross"] - tx.cents
        listed = st["disagio"] + st["ust"]
        if fee <= 0 or abs(fee - listed) > 500:
            continue
        dcc = listed - fee  # DCC 返还（>0 表示结算单里有 DCC-Rabatt）
        desc = (f"Kartengebühr Global Payments | Abrechnung per {st['ref_date']:%d.%m.%Y}: "
                f"Umsatz {fmt_eur(st['gross'])} − Auszahlung {fmt_eur(tx.cents)} "
                f"(Disagio {fmt_eur(st['disagio'])} + USt {fmt_eur(st['ust'])}" + (f" − DCC {fmt_eur(dcc)}" if dcc else "") + ")")
        key = hashlib.sha1(f"cardfee|{st['ref_no']}".encode("utf-8")).hexdigest()
        out.append((i, Txn(tx.date, -fee, desc, key, auto=True)))
    return out


def income_kind(desc: str):
    """收入行的去向：('platform', 渠道) 外卖平台到账 / ('deposit', None) 现金存入银行 / ('revenue', 渠道) 其他。"""
    d = desc.lower()
    ch = guess_channel(desc)
    if "global payments" in d and _SETTLE_RE.search(desc):   # 刷卡结算入账（已扣手续费的实际到账）
        return "platform", "card"
    if ch in ("lieferando", "foodora", "wolt"):
        return "platform", ch
    if "eigenerlag" in d:
        return "deposit", None
    return "revenue", ch


# 平台打款通常在结算期结束后几天到账：用「到账日 − 惯常延迟」估计销售归属的月份（已用 10、11 月账单核对）
PAYOUT_LAG_DAYS = {"lieferando": 3, "foodora": 5, "wolt": 3}


def payout_period(desc: str, booking: date, channel: str) -> str:
    """打款归属的销售月份 'YYYY-MM'。刷卡：取结算说明里的截止日（精确）；平台：到账日减去惯常延迟（估计）。"""
    if channel == "card":
        m = _SETTLE_RE.search(desc)
        if m:
            try:
                d = date(2000 + int(m.group(4)), int(m.group(3)), int(m.group(2)))
                return f"{d.year}-{d.month:02d}"
            except ValueError:
                pass
    d = booking - timedelta(days=PAYOUT_LAG_DAYS.get(channel, 0))
    return f"{d.year}-{d.month:02d}"


# ------------------------------------------------------------------ 银行收入：类型 + 对应的销售期间
INCOME_TYPES = ("card", "wolt", "foodora", "lieferando", "other", "deposit")  # GP / Wolt / Foodora / Lieferando / 其他收入 / 现金存入银行


def income_type(desc: str) -> str:
    """按银行说明猜收入类型（只是默认选项，用户自己选择并勾选）。"""
    d = desc.lower()
    if "global payments" in d and _SETTLE_RE.search(desc):
        return "card"
    ch = guess_channel(desc)
    if ch in ("lieferando", "foodora", "wolt"):
        return ch
    if "eigenerlag" in d:
        return "deposit"
    return "other"


def _month_end(d: date) -> date:
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _foodora_bounds(y: int, m: int):
    return [date(y, m, 7), date(y, m, 15), date(y, m, 22), _month_end(date(y, m, 1))]


def income_period(channel: str, booking: date, desc: str = "", prev_end=None):
    """这笔到账对应的销售期间 (start, end)；确定不了返回 (None, None)。结算周期按 10、11 月账单归纳：
    GP：结算说明里的截止日，起点 = 上一次结算次日（没有就从当月 1 日）；
    Wolt：半月（1–15 / 16–月底），到账在期末后 1–2 天；
    Lieferando：每周日–周六，周六后的第一个周二前后到账；
    Foodora：每月 1–7、8–15、16–22、23–月底，到账在期末后 3–4 天。"""
    if channel == "card":
        m = _SETTLE_RE.search(desc)
        if not m:
            return None, None
        try:
            end = date(2000 + int(m.group(4)), int(m.group(3)), int(m.group(2)))
        except ValueError:
            return None, None
        start = prev_end + timedelta(days=1) if prev_end and prev_end < end else end.replace(day=1)
        return start, end
    if channel == "wolt":
        end = booking.replace(day=1) - timedelta(days=1) if booking.day <= 15 else booking.replace(day=15)
        return (end.replace(day=1) if end.day == 15 else end.replace(day=16)), end
    if channel == "lieferando":
        d = booking - timedelta(days=1)
        while d.weekday() != 5:
            d -= timedelta(days=1)
        return d - timedelta(days=6), d
    if channel == "foodora":
        c = booking - timedelta(days=2)
        prev_m = c.replace(day=1) - timedelta(days=1)
        cands = sorted(_foodora_bounds(prev_m.year, prev_m.month) + _foodora_bounds(c.year, c.month))
        end = max(b for b in cands if b <= c)
        prev = max(b for b in cands if b < end)
        return prev + timedelta(days=1), end
    return None, None


def income_period_for(known_ends, channel: str, booking: date, desc: str = ""):
    """同 income_period，但 GP 的起点用已知的上一次结算截止日（known_ends：同渠道已记录的期间截止日）。"""
    s0, e0 = income_period(channel, booking, desc)
    if channel == "card" and e0:
        prev = max((x for x in known_ends if x < e0), default=None)
        return income_period(channel, booking, desc, prev)
    return s0, e0
