"""全年页：12 个月的收入、支出、节余、累计节余，以及全年结余。"""
import os
from datetime import date as _date

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from . import report
from . import yearly
from .db import CHANNELS
from .i18n import fmt_eur
from . import explain as X
from .hover import HoverExplain, ROLE_KEY, row_key
from .widgets import cell, make_table


class YearTab(QWidget):
    def __init__(self, db, tr):
        super().__init__()
        self.db, self.tr = db, tr
        t = tr
        self.year = QSpinBox()
        self.year.setRange(2000, 2100)
        self.year.setValue(_date.today().year)
        self.btn_pdf = QPushButton(t("export_year"))
        self.lbl_basis = QLabel()
        self.lbl_basis.setStyleSheet("color: #999;")
        bar = QHBoxLayout()
        bar.addWidget(QLabel(t("year")))
        bar.addWidget(self.year)
        bar.addWidget(self.btn_pdf)
        bar.addSpacing(16)
        bar.addWidget(self.lbl_basis, 1)

        self.table = make_table([t("month"), t("income"), t("year_expense_all"), t("year_of_which_pay"),
                                 t("month_balance_col"), t("cum_balance")])
        self.t_ch = make_table([t("channel"), t("amount")])
        self.t_cat = make_table([t("category"), t("amount")])
        self.t_ch.setMaximumHeight(210)
        self.t_cat.setMaximumHeight(210)
        low = QHBoxLayout()
        for title, tb in ((t("by_channel"), self.t_ch), (t("by_category"), self.t_cat)):
            col = QVBoxLayout()
            col.addWidget(QLabel(title))
            col.addWidget(tb)
            low.addLayout(col)
        self.lbl_total = QLabel()
        f = self.lbl_total.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 5)
        self.lbl_total.setFont(f)

        main = QVBoxLayout(self)
        main.addLayout(bar)
        main.addWidget(self.table, 1)
        main.addLayout(low)
        main.addWidget(self.lbl_total, 0, Qt.AlignRight)

        self._ov = None
        self._hv = [HoverExplain(self.table, self._ex_month), HoverExplain(self.t_ch, self._ex_ch),   # 鼠标停 2.5 秒显示运算过程
                    HoverExplain(self.t_cat, self._ex_cat), HoverExplain(self.lbl_total, self._ex_total)]
        self.year.valueChanged.connect(self.reload)
        self.btn_pdf.clicked.connect(self.export)
        self.reload()

    def basis(self) -> str:
        return self.db.get_setting("payroll_basis", "payable")

    @staticmethod
    def _money(v, bold=False):
        it = cell(fmt_eur(v), right=True, bold=bold)
        if v < 0:
            it.setForeground(QBrush(QColor("#d9534f")))
        return it

    def reload(self):
        y, basis = self.year.value(), self.basis()
        t = self.tr
        self.lbl_basis.setText(t("year_basis", b=t("basis_payable") if basis == "payable" else t("basis_paid")))
        ov = yearly.year_overview(self.db, y, basis)
        self._ov = ov
        self.table.setRowCount(0)
        rows = [(f"{x['m']:02d} / {y}", x, False) for x in ov["months"]] + [(t("year_total"), ov["total"], True)]
        for label, x, bold in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            it0 = cell(label, bold=bold)
            it0.setData(ROLE_KEY, ["total"] if bold else ["month", x["m"]])
            self.table.setItem(i, 0, it0)
            self.table.setItem(i, 1, self._money(x["income"], bold))
            self.table.setItem(i, 2, self._money(x["expense"], bold))
            self.table.setItem(i, 3, self._money(x["payroll"], bold))
            self.table.setItem(i, 4, self._money(x["balance"], bold))
            self.table.setItem(i, 5, self._money(x.get("cum", x["balance"]), bold))
        self.t_ch.setRowCount(0)
        for c in [c for c, v in ov["channels"].items() if c != "other" or v]:
            i = self.t_ch.rowCount()
            self.t_ch.insertRow(i)
            it0 = cell(t(c))
            it0.setData(ROLE_KEY, ["ch", c])
            self.t_ch.setItem(i, 0, it0)
            self.t_ch.setItem(i, 1, self._money(ov["channels"][c]))
        cats = dict(ov["categories"])
        if ov["payroll_total"]:
            cats[report.payroll_label(t, basis)] = ov["payroll_total"]
        self.t_cat.setRowCount(0)
        for k, v in cats.items():
            i = self.t_cat.rowCount()
            self.t_cat.insertRow(i)
            it0 = cell(k)
            it0.setData(ROLE_KEY, ["cat", k])
            self.t_cat.setItem(i, 0, it0)
            self.t_cat.setItem(i, 1, self._money(v))
        self.lbl_total.setText(f"{t('year_balance')} {y}: {fmt_eur(ov['total']['balance'])}")

    def _ex_month(self, row, col):
        k = row_key(self.table, row)
        if not k or not col or self._ov is None:
            return None
        return X.year_cell(self.db, self.tr, self.year.value(), self.basis(), k, col, self._ov)

    def _ex_ch(self, row, col):
        k = row_key(self.t_ch, row)
        return X.year_channel(self._ov, self.tr, k[1], self.db, self.year.value()) if (k and col == 1 and self._ov) else None

    def _ex_cat(self, row, col):
        k = row_key(self.t_cat, row)
        return X.year_category(self._ov, self.tr, k[1], self.db, self.year.value(), self.basis()) if (k and col == 1 and self._ov) else None

    def _ex_total(self):
        return X.year_balance(self._ov, self.tr, self.year.value()) if self._ov else None

    def export(self):
        y = self.year.value()
        path, _ = QFileDialog.getSaveFileName(
            self, self.tr("export_year"), os.path.join(os.path.expanduser("~"), "Documents", f"NoodleFun_{y}.pdf"),
            self.tr("pdf_filter"))
        if not path:
            return
        try:
            report.build_yearly(path, self.db, y, self.tr)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "PDF", self.tr("pdf_error") + str(e))
            return
        if QMessageBox.question(self, "PDF", self.tr("pdf_saved") + path + "\n\n" + self.tr("pdf_open")) == QMessageBox.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))
