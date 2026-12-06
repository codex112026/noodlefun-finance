"""银行流水 → 「收入」子页：银行入账里由你自己选择导入的收入（GP / Wolt / Foodora / Lieferando / 其他收入）。
每笔到账对应一个销售期间：期间内录入的营业额 − 到账 = 刷卡机手续费 / 平台抽成（列入支出）。"""
from datetime import date as _date

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from . import bankimport as B
from .i18n import fmt_eur
from .widgets import MoneyEdit, MonthPicker, NavDateEdit, cell, iso, make_table

TYPES = tuple(t for t in B.INCOME_TYPES if t != "deposit")   # 现金存入银行不是收入，不在这里手动添加


class IncomeTab(QWidget):
    changed = Signal()

    def __init__(self, db, tr):
        super().__init__()
        self.db, self.tr = db, tr
        t = tr
        self.date = NavDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("dd.MM.yyyy")
        self.kind = QComboBox()
        for k in TYPES:
            self.kind.addItem(t("inc_" + k), k)
        self.amount = MoneyEdit()
        self.note = QLineEdit()
        self.note.setPlaceholderText(t("note"))
        self.btn_add = QPushButton(t("add"))
        box = QGroupBox(t("sub_income"))
        f = QHBoxLayout(box)
        for w in (QLabel(t("date")), self.date, QLabel(t("inc_type")), self.kind, QLabel(t("amount")), self.amount):
            f.addWidget(w)
        f.addWidget(self.note, 1)
        f.addWidget(self.btn_add)

        self.month = MonthPicker()
        self.table = make_table([t("date"), t("inc_type"), t("note"), t("amount"), t("col_period"), t("col_recorded"), t("col_fee")])
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.btn_del = QPushButton(t("remove"))
        self.lbl_total = QLabel()
        bar = QHBoxLayout()
        bar.addWidget(QLabel(t("month")))
        bar.addWidget(self.month)
        bar.addStretch()
        bar.addWidget(self.lbl_total)
        main = QVBoxLayout(self)
        main.addWidget(box)
        main.addLayout(bar)
        main.addWidget(self.table, 1)
        main.addWidget(self.btn_del, 0, Qt.AlignLeft)
        main.addWidget(QLabel(t("inc_hint")))

        self.btn_add.clicked.connect(self.add)
        self.btn_del.clicked.connect(self.remove)
        self.month.dateChanged.connect(self.reload)
        self.reload()

    def add(self):
        c = self.amount.cents()
        if c <= 0:
            return
        kind, d = self.kind.currentData(), self.date.date()
        py = _date(d.year(), d.month(), d.day())
        s, e = B.income_period_for(self.db.income_period_ends(kind), kind, py, self.note.text())
        self.db.add_platform_payout(iso(d), kind, c, self.note.text(), None, s.isoformat() if s else None, e.isoformat() if e else None)
        self.db.conn.commit()
        self.amount.clear()
        self.note.clear()
        self.month.blockSignals(True)
        self.month.setDate(d)
        self.month.blockSignals(False)
        self.reload()
        self.changed.emit()

    def remove(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        inc = [self.table.item(r, 0).data(Qt.UserRole + 1) for r in rows if self.table.item(r, 0).data(Qt.UserRole + 2) == "inc"]
        cash = [self.table.item(r, 0).data(Qt.UserRole + 1) for r in rows if self.table.item(r, 0).data(Qt.UserRole + 2) == "cash"]
        n = len(inc) + len(cash)
        if not n:
            return
        msg = self.tr("confirm_delete") if n == 1 else self.tr("confirm_delete_n", n=n)
        if QMessageBox.question(self, self.tr("delete"), msg + "\n" + self.tr("undo_reimport")) == QMessageBox.Yes:
            if inc:
                self.db.delete_bank_incomes(inc)
            if cash:
                self.db.delete_cash_moves(cash)
            self.reload()
            self.changed.emit()

    def reload(self, *_):
        y, m = self.month.ym()
        rows = self.db.bank_incomes_in_month(y, m)
        self.table.setRowCount(0)
        total = 0
        for a in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            c = a["channel"]
            rec = fee = None
            per = ""
            if a["period_start"] and a["period_end"]:
                per = f"{_date.fromisoformat(a['period_start']):%d.%m.}–{_date.fromisoformat(a['period_end']):%d.%m.}"
                r = self.db.revenue_channel_between(c, a["period_start"], a["period_end"])
                if r > a["amount"]:
                    rec, fee = r, r - a["amount"]
            it = cell(_date.fromisoformat(a["date"]).strftime("%d.%m.%Y"))
            it.setData(Qt.UserRole + 1, a["id"])
            it.setData(Qt.UserRole + 2, "inc")
            self.table.setItem(i, 0, it)
            self.table.setItem(i, 1, cell(self.tr("inc_" + c) if c in B.INCOME_TYPES else c))
            self.table.setItem(i, 2, cell(a["note"]))
            self.table.setItem(i, 3, cell(fmt_eur(a["amount"]), right=True))
            self.table.setItem(i, 4, cell(per))
            self.table.setItem(i, 5, cell(fmt_eur(rec) if rec is not None else "", right=True))
            self.table.setItem(i, 6, cell(fmt_eur(fee) if fee is not None else "", right=True))
            total += a["amount"]
        for a in self.db.cash_moves_in_month(y, m):      # 现金存入银行：单独列出，可以单独撤销，不计入到账合计
            i = self.table.rowCount()
            self.table.insertRow(i)
            it = cell(_date.fromisoformat(a["date"]).strftime("%d.%m.%Y"))
            it.setData(Qt.UserRole + 1, a["id"])
            it.setData(Qt.UserRole + 2, "cash")
            self.table.setItem(i, 0, it)
            self.table.setItem(i, 1, cell(self.tr("inc_cash_row")))
            self.table.setItem(i, 2, cell(a["note"]))
            self.table.setItem(i, 3, cell(fmt_eur(a["amount"]), right=True))
            for col in (4, 5, 6):
                self.table.setItem(i, col, cell(""))
        self.lbl_total.setText(f"{self.tr('inc_total')}: {fmt_eur(total)}  ({self.tr('records_n', n=len(rows))})")
