"""「资金结余」页：区分现金和银行，期初可选「按软件记录」或「手动输入」，现金可手动盘点。"""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from PySide6.QtCore import Qt
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtCore import QRegularExpression
from PySide6.QtWidgets import (
    QButtonGroup, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton, QVBoxLayout, QWidget,
)

from . import analysis as A
from .i18n import fmt_eur
from . import explain as X
from .hover import HoverExplain, ROLE_KEY, row_key
from .widgets import MonthPicker, cell, make_table


class SignedMoneyEdit(QLineEdit):
    """可为负数、可留空（= 未填写）的金额输入。value() 返回分或 None。"""

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignRight)
        self.setMinimumWidth(150)
        self.setValidator(QRegularExpressionValidator(QRegularExpression(r"^-?\d{0,9}([.,]\d{0,2})?$"), self))

    def value(self):
        t = self.text().strip().replace(" ", "").replace(",", ".")
        if t in ("", "-", ".", "-."):
            return None
        try:
            return int((Decimal(t) * 100).quantize(Decimal(1), ROUND_HALF_UP))
        except InvalidOperation:
            return None

    def set_value(self, c):
        if c is None:
            self.clear()
        else:
            self.setText(("-" if c < 0 else "") + f"{abs(c) // 100},{abs(c) % 100:02d}")


class FundsTab(QWidget):
    """资金结余：现金账 / 银行账分开计算；计算完后输入真实在手的现金和银行结余并保存，看与软件计算的差额。"""

    def __init__(self, db, tr):
        super().__init__()
        self.db, self.tr = db, tr
        t = tr
        self.month = MonthPicker()
        self.r_soft = QRadioButton(t("fu_mode_software"))
        self.r_manual = QRadioButton(t("fu_mode_manual"))
        grp = QButtonGroup(self)
        grp.addButton(self.r_soft)
        grp.addButton(self.r_manual)
        self.open_cash, self.open_bank = SignedMoneyEdit(), SignedMoneyEdit()
        self.close_cash, self.close_bank = SignedMoneyEdit(), SignedMoneyEdit()
        self.dep_adj = SignedMoneyEdit()
        self.lbl_dep = QLabel()
        self.lbl_counted = QLabel()
        self.lbl_warn = QLabel()
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setStyleSheet("color:#d9534f")
        self.btn_save = QPushButton(t("fu_save"))
        self.table = make_table([t("pr_item"), t("fd_cash"), t("fd_bank"), t("total")])

        top = QHBoxLayout()
        top.addWidget(QLabel(t("month")))
        top.addWidget(self.month)
        top.addStretch()
        box1 = QGroupBox(t("fu_mode"))
        v1 = QVBoxLayout(box1)
        v1.addWidget(self.r_soft)
        v1.addWidget(self.r_manual)
        form1 = QFormLayout()
        form1.addRow(t("fu_open_cash"), self.open_cash)
        form1.addRow(t("fu_open_bank"), self.open_bank)
        form1.addRow(t("fu_deposit_adj"), self.dep_adj)
        form1.addRow(self.lbl_dep)
        v1.addLayout(form1)
        box2 = QGroupBox(t("fu_real_head"))                      # 计算完后：手动输入真实在手的现金和银行结余
        form2 = QFormLayout(box2)
        form2.addRow(t("fu_real_cash"), self.close_cash)
        form2.addRow(t("fu_real_bank"), self.close_bank)
        form2.addRow(self.lbl_counted)
        main = QVBoxLayout(self)
        main.addLayout(top)
        main.addWidget(box1)
        main.addWidget(self.table, 1)
        main.addWidget(box2)
        main.addWidget(self.btn_save, 0, Qt.AlignLeft)
        main.addWidget(self.lbl_warn)

        self._f = None
        self._hv = HoverExplain(self.table, self._explain)         # 鼠标停 2.5 秒显示运算过程
        self.month.dateChanged.connect(self.load)
        self.r_soft.toggled.connect(self._toggle)
        self.btn_save.clicked.connect(self.save)
        self.load()

    def key(self):
        y, m = self.month.ym()
        return f"{y}-{m:02d}"

    def _toggle(self, *_):
        manual = self.r_manual.isChecked()
        self.open_cash.setEnabled(manual)
        self.open_bank.setEnabled(manual)

    def load(self, *_):
        rec = self.db.get_funds(self.key())
        manual = bool(rec and rec["mode"] == "manual")
        self.r_manual.setChecked(manual)
        self.r_soft.setChecked(not manual)
        self.open_cash.set_value(rec["open_cash"] if rec else None)
        self.open_bank.set_value(rec["open_bank"] if rec else None)
        self.close_cash.set_value(rec["close_cash"] if rec else None)
        self.close_bank.set_value(rec["close_bank"] if rec else None)
        self.dep_adj.set_value((rec["deposit_adj"] or None) if rec else None)
        self._toggle()
        self.refresh()

    def save(self):
        cc, cb = self.close_cash.value(), self.close_bank.value()
        from datetime import date as _d
        self.db.save_funds(
            self.key(), mode="manual" if self.r_manual.isChecked() else "software",
            open_cash=self.open_cash.value(), open_bank=self.open_bank.value(),
            close_cash=cc, close_bank=cb, deposit_adj=self.dep_adj.value() or 0,
            counted_at=_d.today().isoformat() if (cc is not None or cb is not None) else None)
        self.refresh()
        self.window().statusBar().showMessage(self.tr("fu_saved"), 3000)

    def refresh(self):
        """按已保存的设置显示计算结果（改了输入框要点「保存」才生效）。"""
        y, m = self.month.ym()
        f = A.funds(self.db, y, m)
        t = self.tr
        self.lbl_dep.setText(f"{t('fu_deposit_auto')}: {fmt_eur(self.db.cash_moves_total(y, m))}")
        ca = f["real"]["counted_at"]
        self.lbl_counted.setText(t("fu_counted", d="/".join(reversed(ca.split("-")))) if ca else "")
        self.lbl_warn.setText("")
        self.table.setRowCount(0)

        self._f = f
        self._ym = (y, m)

        def add(label, cash="", bank="", total="", bold=False, key=None):
            i = self.table.rowCount()
            self.table.insertRow(i)
            it0 = cell(label, bold=bold)
            it0.setData(ROLE_KEY, key)
            self.table.setItem(i, 0, it0)
            for c, v in ((1, cash), (2, bank), (3, total)):
                self.table.setItem(i, c, cell(v, right=True, bold=bold))

        fe = fmt_eur
        add(t("fd_pnl"), total=fe(f["summary"]["profit"]), bold=True, key="pnl")
        if f["ledger"] is None:
            self.lbl_warn.setText(t("fu_no_prev") if f["mode"] == "software" else t("fd_no_open"))
            return
        L, c, d = f["ledger"], f["calc"], f["diff"]
        add(t("fd_open"), fe(L["cash"]["open"]), fe(L["bank"]["open"]), fe(L["cash"]["open"] + L["bank"]["open"]), key="open")
        add(t("fd_income"), fe(L["cash"]["in"]), fe(L["bank"]["in"]), fe(L["cash"]["in"] + L["bank"]["in"]), key="income")
        add(t("fd_expense"), fe(-L["cash"]["out"]), fe(-L["bank"]["out"]), fe(-(L["cash"]["out"] + L["bank"]["out"])), key="expense")
        add(t("fd_deposit"), fe(L["cash"]["transfer"]), fe(L["bank"]["transfer"]), fe(0), key="deposit")
        add(t("fd_close_calc"), fe(c["cash"]), fe(c["bank"]), fe(c["total"]), bold=True, key="calc")
        r = f["real"]
        add(t("fd_real"), fe(r["cash"]) if r["cash"] is not None else "—", fe(r["bank"]) if r["bank"] is not None else "—",
            fe(f["used"]["total"]) if f["used"]["cash_manual"] or f["used"]["bank_manual"] else "—", bold=True, key="real")
        add(t("fd_diff"), fe(d["cash"]) if d["cash"] is not None else "—", fe(d["bank"]) if d["bank"] is not None else "—",
            fe(d["total"]) if (f["used"]["cash_manual"] or f["used"]["bank_manual"]) else "—", bold=True, key="diff")

    def _explain(self, row, col):
        k = row_key(self.table, row)
        if not k or col == 0 or self._f is None:
            return None
        return X.funds_cell(self._f, self.tr, k, col, self.db, *self._ym)
