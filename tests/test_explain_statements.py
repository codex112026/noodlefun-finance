"""悬停说明文字和平台 / 刷卡账单解析的测试（代码测试）。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nffinance import analysis as A, explain as X, statements as S, yearly  # noqa: E402
from nffinance.db import Database  # noqa: E402
from nffinance.i18n import Translator, fmt_eur  # noqa: E402


def mkdb():
    return Database(os.path.join(tempfile.mkdtemp(), "t.db"))


class TestStatementParsing(unittest.TestCase):
    def test_lieferando_text(self):
        t = ("Rechnungsnummer: 4711 Datum: 01-11-2026 Lieferando.at (25-10-2026 bis einschließlich 31-10-2026): 57 Bestellungen im Wert von € 1.340,58 "
             "Zwischensumme € 588,20 MwSt. (20% von € 588,20) € 117,64 Gesamtbetrag dieser Rechnung € 705,84 "
             "Auszahlung auf das Bankkonto AT00 z.Hd. Max € 634,74")
        r = S.parse_text(t)
        self.assertEqual((r["platform"], r["sales"], r["fees"], r["vat"], r["payout"]), ("lieferando", 134058, 70584, 11764, 63474))
        self.assertEqual(r["payout"] + r["fees"], 134058)       # 到账 + 抽成 = 销售额（该周无结转时）

    def test_global_payments_text(self):
        t = ("Global Payments s.r.o. Rechnungsnummer: 1303804951 Rechnungsdatum: 30.11.2026 Abrechnungszeitraum: 01.11.2026 - 30.11.2026 "
             "Abrechnung per: 30.11.2026 Gutschrift auf Ihr Bankkonto EUR 15494,00 Gesamtbetrag aus TRX 15751,60 Disagio exkl. Steuer 216,12- "
             "DCC-Rabatt exkl.Steuer 1,45 MwSt.-Bemessungsgrundlage 214,67- MwSt./Steuer 20% 42,93-")
        r = S._globalpayments(t)
        self.assertEqual((r["platform"], r["sales"], r["payout"], r["fees"], r["vat"]), ("card", 1575160, 1549400, 25760, 4293))
        self.assertEqual(r["payout"] + r["fees"], r["sales"])

    def test_global_payments_inconsistent_numbers_rejected(self):
        t = ("Abrechnungszeitraum: 01.11.2026 - 30.11.2026 Gutschrift auf Ihr Bankkonto EUR 15494,00 Gesamtbetrag aus TRX 15751,60 "
             "Disagio exkl. Steuer 20,00- MwSt./Steuer 20% 4,00-")
        self.assertIsNone(S._globalpayments(t))

    def test_unknown_document_is_skipped(self):
        self.assertIsNone(S.parse_text("Irgendeine Rechnung ohne Plattform"))


class TestStatementsInCashFlow(unittest.TestCase):
    def setUp(self):
        self.db = mkdb()
        self.tr = Translator("zh")
        for key, plat, start, end, inv, sales, fees, vat, pay in [
                ("k1", "card", "2026-11-01", "2026-11-30", "2026-11-30", 1575160, 25760, 4293, 1549400),
                ("k2", "lieferando", "2026-11-01", "2026-11-07", "2026-11-08", 110086, 63132, 10522, 46954)]:
            self.db.add_statement({"platform": plat, "key": key, "inv_date": inv, "start": start, "end": end, "sales": sales,
                                   "fees": fees, "vat": vat, "payout": pay}, "x.pdf")
        self.db.add_platform_payout("2026-11-30", "card", 1549400, "GP", None, "2026-11-01", "2026-11-30")
        self.db.add_platform_payout("2026-11-10", "lieferando", 46954, "Takeaway", None, "2026-11-01", "2026-11-07")
        self.db.match_statements()

    def test_statement_is_authoritative_and_bank_row_not_double_counted(self):
        ms = A.month_summary(self.db, 2026, 11)
        self.assertEqual(ms["fees"], {"card": 25760, "lieferando": 63132})
        self.assertEqual(ms["channels"]["card"], 1549400 + 25760)             # 收入 = 到账 + 抽成
        self.assertEqual(ms["income"] - ms["commission"], 1549400 + 46954)    # 净额 = 到账合计，银行入账没有被重复计入

    def test_unarrived_statement_does_not_count(self):
        self.db.set_statement_arrival(self.db.statements()[1]["id"], None)
        self.db.conn.execute("UPDATE platform_payouts SET matched_stmt=NULL"); self.db.conn.commit()
        self.db.conn.execute("DELETE FROM platform_payouts WHERE channel='lieferando'"); self.db.conn.execute(
            "UPDATE platform_statements SET arrival_date=NULL, arrival_src=NULL, bank_income_id=NULL WHERE platform='lieferando'"); self.db.conn.commit()
        ms = A.month_summary(self.db, 2026, 11)
        self.assertEqual(ms["channels"]["lieferando"], 0)
        self.assertEqual(ms["stmt_pending"][0], 1)


class TestExplain(unittest.TestCase):
    def setUp(self):
        self.db = mkdb()
        self.tr = Translator("zh")
        self.db.save_revenue("2026-11-05", {"cash": 100000, "card": 0, "lieferando": 0, "foodora": 0, "wolt": 0})
        self.db.add_expense("2026-11-06", "采购", 20000, "Metro", "cash")
        self.db.add_expense("2026-11-07", "采购", 30000, "Markt", "bank")
        self.db.add_platform_payout("2026-11-30", "card", 90000, "GP", None, "2026-11-01", "2026-11-30")
        self.db.save_funds("2026-11", mode="manual", open_cash=50000, open_bank=100000)
        self.ms = A.month_summary(self.db, 2026, 11)

    def test_income_and_expense_explanations_contain_numbers_used(self):
        t = X.income_channel(self.ms, self.tr, "cash", 2026, 11)
        self.assertIn(fmt_eur(100000), t)
        t = X.expense_category(self.ms, self.tr, "采购")
        for need in ("Metro", "Markt", fmt_eur(20000), fmt_eur(30000), fmt_eur(50000), "[现金]", "[银行]"):
            self.assertIn(need, t)
        t = X.balance(self.ms, self.tr)
        self.assertIn(fmt_eur(self.ms["income"] - self.ms["total_expenses"]), t)

    def test_split_and_funds_explanations(self):
        self.assertIn(fmt_eur(20000), X.split_cell(self.ms, self.tr, "out", 1))
        self.assertIn(fmt_eur(30000), X.split_cell(self.ms, self.tr, "out", 2))
        f = A.funds(self.db, 2026, 11)
        t = X.funds_cell(f, self.tr, "calc", 1, self.db, 2026, 11)
        self.assertIn(fmt_eur(f["calc"]["cash"]), t)
        self.assertIn(fmt_eur(50000), t)

    def test_negative_numbers_use_minus_sign(self):
        self.assertEqual(X._chain([100, -50, 0, 25]).count("−"), 1)
        self.assertEqual(X._chain([0, 0]), fmt_eur(0))

    def test_german(self):
        t = X.balance(self.ms, Translator("de"))
        self.assertIn("Ergebnis", t)

    def test_year_explanations(self):
        ov = yearly.year_overview(self.db, 2026, "paid")
        t = X.year_cell(self.db, self.tr, 2026, "paid", ["month", 11], 4, ov)
        self.assertIn("月节余", t)
        self.assertIn(fmt_eur(ov["months"][10]["balance"]), t)


if __name__ == "__main__":
    unittest.main(verbosity=2)
