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
        v1.addLayout(form1)
        box2 = QGroupBox(t("fd_close_used"))
        form2 = QFormLayout(box2)
        form2.addRow(t("fu_close_cash"), self.close_cash)
        form2.addRow(t("fu_close_bank"), self.close_bank)
        form2.addRow(t("fu_deposit_adj"), self.dep_adj)
        form2.addRow(self.lbl_dep)
        main = QVBoxLayout(self)
        main.addLayout(top)
        main.addWidget(box1)
        main.addWidget(box2)
        main.addWidget(self.btn_save, 0, Qt.AlignLeft)
        main.addWidget(self.lbl_warn)
        main.addWidget(QLabel(t("fu_calc_head")))
        main.addWidget(self.table, 1)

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
        adj = rec["deposit_adj"] if rec else 0
        self.dep_adj.set_value(adj or None)
        self._toggle()
        self.refresh()

    def save(self):
        self.db.save_funds(
            self.key(), mode="manual" if self.r_manual.isChecked() else "software",
            open_cash=self.open_cash.value(), open_bank=self.open_bank.value(),
            close_cash=self.close_cash.value(), close_bank=self.close_bank.value(),
            deposit_adj=self.dep_adj.value() or 0)
        self.refresh()
        self.window().statusBar().showMessage(self.tr("fu_saved"), 3000)

    def refresh(self):
        """按已保存的设置显示计算结果（改了输入框要点「保存本月设置」才生效）。"""
        y, m = self.month.ym()
        f = A.funds(self.db, y, m)
        t = self.tr
        self.lbl_dep.setText(f"{t('fu_deposit_auto')}: {fmt_eur(self.db.cash_moves_total(y, m))}")
        self.lbl_warn.setText("")
        self.table.setRowCount(0)

        def add(label, cash="", bank="", total="", bold=False):
            i = self.table.rowCount()
            self.table.insertRow(i)
            self.table.setItem(i, 0, cell(label, bold=bold))
            for c, v in ((1, cash), (2, bank), (3, total)):
                self.table.setItem(i, c, cell(v, right=True, bold=bold))

        s = f["summary"]
        add(t("fd_pnl"), total=fmt_eur(s["profit"]), bold=True)
        add(t("fd_result_cb"), total=fmt_eur(f["result_cash_basis"]))
        if f["opening"] is None:
            self.lbl_warn.setText(t("fu_no_prev") if f["mode"] == "software" else t("fd_no_open"))
            return
        o, c, u = f["opening"], f["calc"], f["used"]
        add(t("fd_open"), fmt_eur(o["cash"]), fmt_eur(o["bank"]), fmt_eur(o["cash"] + o["bank"]))
        add(t("fd_deposit"), fmt_eur(-f["deposits"]), fmt_eur(f["deposits"]), fmt_eur(0))
        add(t("fd_close_calc"), fmt_eur(c["cash"]), fmt_eur(c["bank"]), fmt_eur(c["total"]))
        add(t("fd_close_used"), fmt_eur(u["cash"]) + (" *" if u["cash_manual"] else ""),
            fmt_eur(u["bank"]) + (" *" if u["bank_manual"] else ""), fmt_eur(u["total"]), bold=True)
        add(t("fd_gap"), total=fmt_eur(f["model_gap"]))
        add(t("fd_change"), total=fmt_eur(f["change"]), bold=True)
