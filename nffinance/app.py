import calendar
import os
import getpass
import sys
import threading
import queue
from datetime import date as _date

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from PySide6.QtCore import QDate, QEvent, QObject, QRegularExpression, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QKeySequence, QRegularExpressionValidator, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDateEdit, QDialog, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox,
    QProgressDialog, QPushButton, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from . import payroll as P
from . import vault_sync as _vault_sync
from . import conflict_batch
from . import secret as _secret
from . import report, updater
from .bank_ui import BankImportDialog
from .mail_ui import MailDialog
from .payroll_ui import PayrollTab
from .year_ui import YearTab
from .db import CHANNELS, Database
from .i18n import LANGS, Translator, fmt_eur
from pathlib import Path

from .search import matches
from . import analysis as _an
from . import explain as X
from .funds_ui import FundsTab
from .hover import HoverExplain, ROLE_KEY, row_key
from .single_instance import SingleInstance, bring_to_front
from .income_ui import IncomeTab
from .statements_ui import StatementsTab
from .globalsearch import search_all
from .profit_ui import ProfitTab
from .paths import configured_data_dir, default_data_dir, resource_path, save_data_dir
from .version import __version__
from .widgets import (
    CategoryDelegate, DateDelegate, MoneyDelegate, MoneyEdit, MonthPicker, NavCombo, NavDateEdit, cell, input_text,
    MethodDelegate, iso, link_enter, make_table, parse_cents, qd, sort_cell,
)



# ---------------------------------------------------------------- 营业额
class RevenueTab(QWidget):
    changed = Signal()
    synced = Signal()
    deleted = Signal(str)
    refresh_requested = Signal()

    def __init__(self, db, tr):
        super().__init__()
        self.db, self.tr = db, tr
        self._loading = False
        t = tr
        self.date = NavDateEdit()
        self.edits = {c: MoneyEdit() for c in CHANNELS}
        self.total = QLabel("0,00 €")
        f = self.total.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 3)
        self.total.setFont(f)
        self.note = QLineEdit()
        form = QFormLayout()
        form.addRow(t("date"), self.date)
        for c in CHANNELS:
            form.addRow(t(c), self.edits[c])
        form.addRow(t("total"), self.total)
        form.addRow(t("note"), self.note)
        self.btn_save = QPushButton(t("save"))
        self.btn_del = QPushButton(t("delete"))
        self.btn_vault_refresh = QPushButton("立即同步本月")
        btns = QHBoxLayout()
        btns.addWidget(self.btn_save)
        btns.addWidget(self.btn_del)
        btns.addWidget(self.btn_vault_refresh)
        btns.addStretch()
        box = QGroupBox(t("tab_revenue"))
        lay = QVBoxLayout(box)
        lay.addLayout(form)
        lay.addLayout(btns)

        self.table = make_table([t("date")] + [t(c) for c in CHANNELS] + [t("total")], editable=True)
        self.table.setItemDelegateForColumn(0, DateDelegate(self.table))
        for j in range(1, 6):
            self.table.setItemDelegateForColumn(j, MoneyDelegate(self.table))
        top = QHBoxLayout()
        top.addWidget(box)
        top.addStretch()
        main = QVBoxLayout(self)
        main.addLayout(top)
        main.addWidget(QLabel(t("month_entries")))
        main.addWidget(self.table, 1)
        self.lbl_month_total = QLabel()          # 本月每天录入的金额合计（毛额，只是录入的数字，不是现金流）
        f2 = self.lbl_month_total.font()
        f2.setBold(True)
        self.lbl_month_total.setFont(f2)
        self.lbl_month_total.setWordWrap(True)
        main.addWidget(self.lbl_month_total)

        self.date.dateChanged.connect(self.on_date)
        for e in self.edits.values():
            e.textChanged.connect(self.update_total)
        self.btn_save.clicked.connect(self.save)
        self.btn_del.clicked.connect(self.delete)
        self.btn_vault_refresh.clicked.connect(self.refresh_requested.emit)
        self.table.cellClicked.connect(self.pick_row)
        self.table.itemChanged.connect(self.on_item_changed)
        link_enter([self.date, *self.edits.values(), self.note], self.ask_save)
        self._month = None
        self.on_date()

    def update_total(self):
        self.total.setText(fmt_eur(sum(e.cents() for e in self.edits.values())))

    def on_date(self):
        r = self.db.get_revenue(iso(self.date.date()))
        for c in CHANNELS:
            self.edits[c].set_cents(r[c] if r else 0)
        self.note.setText(r["note"] if r else "")
        self.update_total()
        d = self.date.date()
        if self._month != (d.year(), d.month()):
            self.reload()

    def reload(self):
        d = self.date.date()
        self._month = (d.year(), d.month())
        rows = self.db.revenues_in_month(d.year(), d.month())
        self._loading = True
        self.table.setRowCount(0)
        for r in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            it = cell(_date.fromisoformat(r["date"]).strftime("%d.%m.%Y"))
            it.setData(Qt.UserRole, r["date"])
            it.setData(Qt.UserRole + 1, r["date"])  # 数据库里的原日期（改日期时用来定位）
            self.table.setItem(i, 0, it)
            for j, c in enumerate(CHANNELS, 1):
                ci = cell(fmt_eur(r[c]), right=True)
                ci.setData(Qt.UserRole, r[c])
                self.table.setItem(i, j, ci)
            tot = cell(fmt_eur(sum(r[c] for c in CHANNELS)), right=True, bold=True)
            tot.setFlags(tot.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(i, 6, tot)
        self._loading = False
        sums = {c: sum(r[c] for r in rows) for c in CHANNELS}
        self.lbl_month_total.setText(
            self.tr("rev_month_total", m=f"{d.month():02d}/{d.year()}") + ": "
            + " | ".join(f"{self.tr(c)} {fmt_eur(v)}" for c, v in sums.items())
            + f" | {self.tr('total')} {fmt_eur(sum(sums.values()))}  ({self.tr('rev_days', n=len(rows))})")

    def pick_row(self, row, _col):
        d = _date.fromisoformat(self.table.item(row, 0).data(Qt.UserRole + 1))
        self.date.setDate(qd(d))

    # ---- 表格内双击编辑：日期改变时，数据跟着新日期走 ----
    def on_item_changed(self, item):
        if self._loading or item.column() == 6:
            return
        QTimer.singleShot(0, lambda r=item.row(): self.apply_edit(r))

    def apply_edit(self, row):
        it0 = self.table.item(row, 0)
        if it0 is None:
            return
        key, new = it0.data(Qt.UserRole + 1), it0.data(Qt.UserRole)
        cents = {c: (self.table.item(row, j).data(Qt.UserRole) or 0) for j, c in enumerate(CHANNELS, 1)}
        rec = self.db.get_revenue(key)
        note = rec["note"] if rec else ""
        if new != key:
            if self.db.get_revenue(new) and QMessageBox.question(
                self, self.tr("tab_revenue"), self.tr("overwrite_confirm")
            ) != QMessageBox.Yes:
                self.reload()
                return
            self.db.delete_revenue(key)
            self.deleted.emit(key)
        self.db.save_revenue(new, cents, note)
        self.date.setDate(QDate.fromString(new, "yyyy-MM-dd"))
        self.on_date()
        self.reload()
        self.changed.emit()
        self.synced.emit()
        self.window().statusBar().showMessage(self.tr("saved"), 3000)

    def ask_save(self):
        d = self.date.date().toString("dd.MM.yyyy")
        r = QMessageBox.question(
            self, self.tr("save"), self.tr("save_confirm", d=d, t=self.total.text()),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if r == QMessageBox.Yes:
            self.save()
            self.date.setFocus(Qt.TabFocusReason)

    def save(self):
        self.db.save_revenue(iso(self.date.date()), {c: e.cents() for c, e in self.edits.items()}, self.note.text())
        self.reload()
        self.changed.emit()
        self.synced.emit()
        self.window().statusBar().showMessage(self.tr("saved"), 3000)

    def delete(self):
        if QMessageBox.question(self, self.tr("delete"), self.tr("confirm_delete")) == QMessageBox.Yes:
            deleted_day = iso(self.date.date())
            self.db.delete_revenue(deleted_day)
            self.deleted.emit(deleted_day)
            self.on_date()
            self.reload()
            self.changed.emit()


# ---------------------------------------------------------------- 支出
class CategoryDialog(QDialog):
    def __init__(self, db, tr, parent=None):
        super().__init__(parent)
        self.db, self.tr = db, tr
        self.setWindowTitle(tr("manage_categories"))
        self.list = QListWidget()
        add = QPushButton(tr("add"))
        rem = QPushButton(tr("remove"))
        close = QPushButton(tr("close"))
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(rem)
        row.addStretch()
        row.addWidget(close)
        lay = QVBoxLayout(self)
        lay.addWidget(self.list)
        lay.addLayout(row)
        add.clicked.connect(self.add)
        rem.clicked.connect(self.remove)
        close.clicked.connect(self.accept)
        self.refresh()

    def refresh(self):
        self.list.clear()
        self.list.addItems(self.db.categories())

    def add(self):
        name, ok = QInputDialog.getText(self, self.tr("add"), self.tr("new_category"))
        if ok and not self.db.add_category(name):
            QMessageBox.warning(self, self.tr("add"), self.tr("category_exists"))
        self.refresh()

    def remove(self):
        it = self.list.currentItem()
        if it:
            self.db.remove_category(it.text())
            self.refresh()


class ExpenseTab(QWidget):
    changed = Signal()

    def __init__(self, db, tr):
        super().__init__()
        self.db, self.tr = db, tr
        self._loading = False
        t = tr
        self.date = NavDateEdit()
        self.cat = NavCombo()
        self.cat.setMinimumWidth(180)
        self.btn_cat = QPushButton(t("manage_categories"))
        self.amount = MoneyEdit()
        self.note = QLineEdit()
        self.btn_add = QPushButton(t("add"))
        form = QFormLayout()
        form.addRow(t("date"), self.date)
        row = QHBoxLayout()
        row.addWidget(self.cat)
        row.addWidget(self.btn_cat)
        form.addRow(t("category"), row)
        form.addRow(t("amount"), self.amount)
        self.method = QComboBox()
        self.method.addItem(t("pm_cash"), "cash")
        self.method.addItem(t("pm_bank"), "bank")
        self.method.setCurrentIndex(1 if db.get_setting("last_exp_method", "cash") == "bank" else 0)
        form.addRow(t("pay_method"), self.method)
        form.addRow(t("note"), self.note)
        box = QGroupBox(t("tab_expense"))
        lay = QVBoxLayout(box)
        lay.addLayout(form)
        lay.addWidget(self.btn_add)

        self.month = MonthPicker()
        self.d_from, self.d_to = NavDateEdit(), NavDateEdit()
        for e in (self.d_from, self.d_to):
            e.setCalendarPopup(True)
            e.setDisplayFormat("dd.MM.yyyy")
        self.search = QLineEdit()
        self.search.setPlaceholderText(t("search_ph"))
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(320)
        self.search_all = QCheckBox(t("search_all"))
        self._sort = (0, Qt.AscendingOrder)
        self.table = make_table([t("date"), t("category"), t("note"), t("amount"), t("pay_method")], editable=True)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)  # Ctrl/Shift + 点击多选
        hdr = self.table.horizontalHeader()
        hdr.setSectionsClickable(True)
        hdr.setSortIndicatorShown(True)
        hdr.sectionClicked.connect(self.on_sort)
        self.table.setItemDelegateForColumn(0, DateDelegate(self.table))
        self.table.setItemDelegateForColumn(1, CategoryDelegate(db, self.table))
        self.table.setItemDelegateForColumn(3, MoneyDelegate(self.table))
        self.table.setItemDelegateForColumn(4, MethodDelegate([("cash", t("pm_cash")), ("bank", t("pm_bank"))], self.table))
        self.btn_del = QPushButton(t("remove"))
        self.lbl_total = QLabel()
        bar = QHBoxLayout()
        bar.addWidget(QLabel(t("month")))
        bar.addWidget(self.month)
        bar.addSpacing(12)
        bar.addWidget(QLabel(t("date_from")))
        bar.addWidget(self.d_from)
        bar.addWidget(QLabel(t("date_to")))
        bar.addWidget(self.d_to)
        bar.addStretch()
        bar.addWidget(self.lbl_total)
        sbar = QHBoxLayout()
        sbar.addWidget(QLabel(t("search")))
        sbar.addWidget(self.search)
        sbar.addWidget(self.search_all)
        sbar.addStretch()
        top = QHBoxLayout()
        top.addWidget(box)
        top.addStretch()
        main = QVBoxLayout(self)
        main.addLayout(top)
        main.addLayout(bar)
        main.addLayout(sbar)
        main.addWidget(self.table, 1)
        main.addWidget(self.btn_del, 0, Qt.AlignLeft)

        self.btn_cat.clicked.connect(self.manage)
        self.btn_add.clicked.connect(self.add)
        self.btn_del.clicked.connect(self.remove)
        self.month.dateChanged.connect(self.on_month)
        self.d_from.dateChanged.connect(lambda _d: self.on_range(True))
        self.d_to.dateChanged.connect(lambda _d: self.on_range(False))
        self.search.textChanged.connect(lambda _t: self.reload())
        self.search_all.toggled.connect(lambda _c: self.reload())
        self.table.itemChanged.connect(self.on_item_changed)
        sc = QShortcut(QKeySequence(Qt.Key_Delete), self.table)
        sc.setContext(Qt.WidgetShortcut)
        sc.activated.connect(self.remove)
        link_enter([self.date, self.cat, self.amount, self.note], self.ask_add)
        self.refresh_categories()
        self.set_month_range(*self.month.ym())
        self.reload()

    def refresh_categories(self):
        cur = self.cat.currentText()
        self.cat.clear()
        self.cat.addItems(self.db.categories())
        if cur:
            self.cat.setCurrentText(cur)

    def manage(self):
        CategoryDialog(self.db, self.tr, self).exec()
        self.refresh_categories()

    def ask_add(self):
        if not self.cat.currentText():
            QMessageBox.information(self, self.tr("add"), self.tr("need_category"))
            return
        if self.amount.cents() <= 0:
            self.window().statusBar().showMessage(self.tr("need_amount"), 3000)
            self.amount.setFocus(Qt.TabFocusReason)
            return
        r = QMessageBox.question(
            self, self.tr("add"),
            self.tr("add_confirm", d=self.date.date().toString("dd.MM.yyyy"), c=self.cat.currentText(),
                    a=fmt_eur(self.amount.cents())),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if r == QMessageBox.Yes:
            self.add()
            self.cat.setFocus(Qt.TabFocusReason)

    # ---- 日期范围：默认整月，可改成任意起止日（单日：两个日期选同一天）----
    def set_month_range(self, y, m):
        first = QDate(y, m, 1)
        self.set_range(first, first.addMonths(1).addDays(-1))

    def set_range(self, d1, d2):
        for e, d in ((self.d_from, d1), (self.d_to, d2)):
            e.blockSignals(True)
            e.setDate(d)
            e.blockSignals(False)

    def on_month(self, _d=None):
        self.set_month_range(*self.month.ym())
        self.reload()

    def on_range(self, from_changed):
        if self.d_from.date() > self.d_to.date():  # 起始晚于结束时，另一端跟着走
            (self.d_to if from_changed else self.d_from).blockSignals(True)
            (self.d_to if from_changed else self.d_from).setDate(
                self.d_from.date() if from_changed else self.d_to.date())
            (self.d_to if from_changed else self.d_from).blockSignals(False)
        self.reload()

    def ensure_visible(self, d):
        """新增/改日期后，若该日期不在当前显示范围内，切到该日期所在的整月。"""
        if self.search_all.isChecked() and self.search.text().strip():
            return
        if not (self.d_from.date() <= d <= self.d_to.date()):
            self.month.blockSignals(True)
            self.month.setDate(d)
            self.month.blockSignals(False)
            self.set_month_range(d.year(), d.month())

    # ---- 排序：点表头排序，再点一次反向 ----
    def on_sort(self, col):
        order = self._sort[1]
        if col == self._sort[0]:
            order = Qt.DescendingOrder if order == Qt.AscendingOrder else Qt.AscendingOrder
        else:
            order = Qt.AscendingOrder
        self._sort = (col, order)
        self.apply_sort()

    def apply_sort(self):
        col, order = self._sort
        self.table.sortItems(col, order)
        self.table.horizontalHeader().setSortIndicator(col, order)

    def add(self):
        if not self.cat.currentText():
            QMessageBox.information(self, self.tr("add"), self.tr("need_category"))
            return
        if self.amount.cents() <= 0:
            return
        self.db.add_expense(iso(self.date.date()), self.cat.currentText(), self.amount.cents(), self.note.text(),
                            self.method.currentData())
        self.db.set_setting("last_exp_method", self.method.currentData())
        self.amount.clear()
        self.note.clear()
        self.ensure_visible(self.date.date())
        self.reload()
        self.changed.emit()
        self.window().statusBar().showMessage(self.tr("saved"), 3000)

    def remove(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        ids = [self.table.item(r, 0).data(Qt.UserRole + 1) for r in rows]
        if not ids:
            return
        msg = self.tr("confirm_delete") if len(ids) == 1 else self.tr("confirm_delete_n", n=len(ids))
        if QMessageBox.question(self, self.tr("delete"), msg) == QMessageBox.Yes:
            self.db.delete_expenses(ids)
            self.reload()
            self.changed.emit()

    def reload(self):
        q = self.search.text()
        if q.strip() and self.search_all.isChecked():
            rows = self.db.expenses_all()
        else:
            rows = self.db.expenses_between(iso(self.d_from.date()), iso(self.d_to.date()))
        if q.strip():
            rows = [r for r in rows if matches(r, q)]
        self._loading = True
        self.table.setRowCount(0)
        for r in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            it = sort_cell(_date.fromisoformat(r["date"]).strftime("%d.%m.%Y"), (r["date"], r["id"]))
            it.setData(Qt.UserRole, r["date"])
            it.setData(Qt.UserRole + 1, r["id"])
            self.table.setItem(i, 0, it)
            self.table.setItem(i, 1, sort_cell(r["category"], r["category"].casefold()))
            self.table.setItem(i, 2, sort_cell(r["note"], r["note"].casefold()))
            am = sort_cell(fmt_eur(r["amount"]), r["amount"], right=True)
            am.setData(Qt.UserRole, r["amount"])
            self.table.setItem(i, 3, am)
            pm = sort_cell(self.tr("pm_bank") if (r["method"] or "cash") == "bank" else self.tr("pm_cash"), r["method"] or "cash")
            pm.setData(Qt.UserRole, r["method"] or "cash")
            self.table.setItem(i, 4, pm)
        self.apply_sort()
        self._loading = False
        self.lbl_total.setText(
            f"{self.tr('total_expenses')}: {fmt_eur(sum(r['amount'] for r in rows))}  ({self.tr('records_n', n=len(rows))})")

    # ---- 表格内双击编辑：改日期后记录跟着新日期走 ----
    def on_item_changed(self, item):
        if self._loading:
            return
        it0 = self.table.item(item.row(), 0)
        if it0 is None:
            return
        eid = it0.data(Qt.UserRole + 1)  # 按记录 id 定位，不受排序影响
        QTimer.singleShot(0, lambda: self.apply_edit(eid))

    def apply_edit(self, eid):
        row = next((r for r in range(self.table.rowCount())
                    if self.table.item(r, 0).data(Qt.UserRole + 1) == eid), None)
        if row is None:
            return
        d = self.table.item(row, 0).data(Qt.UserRole)
        cat = self.table.item(row, 1).text()
        note = self.table.item(row, 2).text()
        cents = self.table.item(row, 3).data(Qt.UserRole) or 0
        if cents <= 0 or not cat:
            self.reload()
            return
        self.db.update_expense(eid, d, cat, cents, note, self.table.item(row, 4).data(Qt.UserRole))
        self.ensure_visible(QDate.fromString(d, "yyyy-MM-dd"))
        self.reload()
        self.changed.emit()
        self.window().statusBar().showMessage(self.tr("saved"), 3000)


# ---------------------------------------------------------------- 汇总
class SummaryTab(QWidget):
    def __init__(self, db, tr):
        super().__init__()
        self.db, self.tr = db, tr
        t = tr
        self.month = MonthPicker()
        self.t_ch = make_table([t("channel"), t("amount")])
        self.t_cat = make_table([t("category"), t("amount")])
        self.t_pay = make_table([t("worker"), t("sum_payable"), t("sum_paid"), t("sum_cum")])
        self.t_pay.setMaximumHeight(170)
        self.basis = QComboBox()
        self.basis.addItem(t("basis_payable"), "payable")
        self.basis.addItem(t("basis_paid"), "paid")
        self.basis.setCurrentIndex(0 if db.get_setting("payroll_basis", "payable") == "payable" else 1)
        self.lbl_note = QLabel()
        self.lbl_note.setWordWrap(True)
        self.t_split = make_table([t("sp_title"), t("fd_cash"), t("fd_bank"), t("total")])   # 现金结余 / 银行结余
        self.t_split.setMaximumHeight(190)
        self.lbl_bal = QLabel()
        self._ms, self._basis_cur = None, "payable"
        f = self.lbl_bal.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 4)
        self.lbl_bal.setFont(f)
        self.btn_month = QPushButton(t("export_monthly"))
        self.day = NavDateEdit()
        self.day.setCalendarPopup(True)
        self.day.setDisplayFormat("dd.MM.yyyy")
        self.btn_day = QPushButton(t("export_daily"))

        bar = QHBoxLayout()
        bar.addWidget(QLabel(t("month")))
        bar.addWidget(self.month)
        bar.addWidget(self.btn_month)
        bar.addSpacing(16)
        bar.addWidget(QLabel(t("basis_label")))
        bar.addWidget(self.basis)
        bar.addStretch()
        bar.addWidget(QLabel(t("daily_report_date")))
        bar.addWidget(self.day)
        bar.addWidget(self.btn_day)
        tables = QHBoxLayout()
        for title, tb in ((t("by_channel"), self.t_ch), (t("by_category"), self.t_cat)):
            col = QVBoxLayout()
            col.addWidget(QLabel(title))
            col.addWidget(tb)
            tables.addLayout(col)
        main = QVBoxLayout(self)
        main.addLayout(bar)
        main.addLayout(tables, 1)
        main.addWidget(QLabel(t("pay_detail")))
        main.addWidget(self.t_pay)
        main.addWidget(self.lbl_note)
        main.addWidget(self.t_split)
        main.addWidget(self.lbl_bal, 0, Qt.AlignRight)

        self._hv = [HoverExplain(self.t_ch, self._ex_ch), HoverExplain(self.t_cat, self._ex_cat),   # 鼠标停 2.5 秒显示运算过程
                    HoverExplain(self.t_pay, self._ex_pay), HoverExplain(self.t_split, self._ex_split),
                    HoverExplain(self.lbl_bal, self._ex_bal)]
        self.basis.currentIndexChanged.connect(self.on_basis)
        self.month.dateChanged.connect(self.reload)
        self.btn_month.clicked.connect(self.export_month)
        self.btn_day.clicked.connect(self.export_day)
        self.reload()

    def reload(self):
        y, m = self.month.ym()
        ms = _an.month_summary(self.db, y, m)   # 收入口径（现金流 / 毛额）在设置里，和月报、年报一致
        exps = ms["exps"]
        tot = ms["channels"]
        income = ms["income"]
        note = self.tr("cash_note")
        if ms["missing"]:
            note += "\n" + self.tr("missing_note", c=", ".join(self.tr(c) for c in ms["missing"]))
        if ms["stmt_pending"][0]:
            note += "\n" + self.tr("st_pending_note", n=ms["stmt_pending"][0], a=fmt_eur(ms["stmt_pending"][1]))
        self.lbl_note.setText(note)
        self.t_ch.setRowCount(0)
        for c in [c for c, v in tot.items() if c != "other" or v]:
            i = self.t_ch.rowCount()
            self.t_ch.insertRow(i)
            it0 = cell(self.tr(c))
            it0.setData(ROLE_KEY, ["ch", c])
            self.t_ch.setItem(i, 0, it0)
            self.t_ch.setItem(i, 1, cell(fmt_eur(tot[c]), right=True))
        i = self.t_ch.rowCount()
        self.t_ch.insertRow(i)
        it0 = cell(self.tr("total_income"), bold=True)
        it0.setData(ROLE_KEY, ["total_income"])
        self.t_ch.setItem(i, 0, it0)
        self.t_ch.setItem(i, 1, cell(fmt_eur(income), right=True, bold=True))
        cats = report._cat_totals(exps)
        basis = self.basis.currentData()
        prow = P.month_rows(self.db, y, m)
        pay_total = P.payroll_expense(prow, basis)
        keys = {k: ["cat", k] for k in cats}
        if pay_total:
            cats[report.payroll_label(self.tr, basis)] = pay_total
            keys[report.payroll_label(self.tr, basis)] = ["pay"]
        for c, v in ms["fees"].items():  # 刷卡机手续费 / 平台抽成（录入 − 到账）逐项列入支出
            cats[self.tr("fee_" + c)] = v
            keys[self.tr("fee_" + c)] = ["fee", c]
        self._ms, self._basis_cur = ms, basis
        self.t_cat.setRowCount(0)
        for k, v in cats.items():
            i = self.t_cat.rowCount()
            self.t_cat.insertRow(i)
            it0 = cell(k)
            it0.setData(ROLE_KEY, keys.get(k))
            self.t_cat.setItem(i, 0, it0)
            self.t_cat.setItem(i, 1, cell(fmt_eur(v), right=True))
        i = self.t_cat.rowCount()
        self.t_cat.insertRow(i)
        it0 = cell(self.tr("total_expenses"), bold=True)
        it0.setData(ROLE_KEY, ["total_exp"])
        self.t_cat.setItem(i, 0, it0)
        self.t_cat.setItem(i, 1, cell(fmt_eur(sum(cats.values())), right=True, bold=True))
        self.lbl_bal.setText(f"{self.tr('balance')}: {fmt_eur(income - sum(cats.values()))}")
        fl = ms["flows"]
        self.t_split.setRowCount(0)
        for lab, key, bold in ((self.tr("fd_income"), "in", False), (self.tr("fd_expense"), "out", False),
                               (self.tr("fd_deposit"), "transfer", False), (self.tr("sp_net"), "net", True)):
            i = self.t_split.rowCount()
            self.t_split.insertRow(i)
            sign = -1 if key == "out" else 1
            vals = (fl["cash"][key] * sign, fl["bank"][key] * sign)
            it0 = cell(lab, bold=bold)
            it0.setData(ROLE_KEY, ["split", key])
            self.t_split.setItem(i, 0, it0)
            for col, v in ((1, vals[0]), (2, vals[1]), (3, vals[0] + vals[1])):
                self.t_split.setItem(i, col, cell(fmt_eur(v), right=True, bold=bold))
        self.t_pay.setRowCount(0)
        for w, r in prow:
            i = self.t_pay.rowCount()
            self.t_pay.insertRow(i)
            self.t_pay.setItem(i, 0, cell(w["name"] + ("" if w["active"] else f"  ({self.tr('status_left')})")))
            self.t_pay.setItem(i, 1, cell(fmt_eur(r["total"]), right=True))
            self.t_pay.setItem(i, 2, cell(fmt_eur(r["paid"]), right=True))
            self.t_pay.setItem(i, 3, cell(fmt_eur(r["cum"]), right=True, bold=True))

    # ---- 鼠标停在数字上 2.5 秒：运算过程和用到的数据 ----
    def _ex_ch(self, row, col):
        k = row_key(self.t_ch, row)
        if col != 1 or not k or self._ms is None:
            return None
        y, m = self.month.ym()
        return X.income_total(self._ms, self.tr) if k[0] == "total_income" else X.income_channel(self._ms, self.tr, k[1], y, m)

    def _ex_cat(self, row, col):
        k = row_key(self.t_cat, row)
        if col != 1 or not k or self._ms is None:
            return None
        if k[0] == "cat":
            return X.expense_category(self._ms, self.tr, k[1])
        if k[0] == "fee":
            return X.fee_line(self._ms, self.tr, k[1])
        if k[0] == "pay":
            return X.payroll_total_line(self._ms, self.tr, self._basis_cur)
        return X.expense_total(self._ms, self.tr)

    def _ex_pay(self, row, col):
        return X.payroll_cell(self._ms, self.tr, row, col) if self._ms is not None else None

    def _ex_split(self, row, col):
        k = row_key(self.t_split, row)
        return X.split_cell(self._ms, self.tr, k[1], col) if (k and col and self._ms is not None) else None

    def _ex_bal(self):
        return X.balance(self._ms, self.tr) if self._ms is not None else None

    def on_basis(self):
        self.db.set_setting("payroll_basis", self.basis.currentData())
        self.reload()

    def _ask_path(self, default):
        path, _ = QFileDialog.getSaveFileName(self, self.tr("export_monthly"), default, self.tr("pdf_filter"))
        return path

    def _done(self, path):
        box = QMessageBox.question(self, "PDF", self.tr("pdf_saved") + path + "\n\n" + self.tr("pdf_open"))
        if box == QMessageBox.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def export_month(self):
        y, m = self.month.ym()
        box = QMessageBox(QMessageBox.Question, "PDF", self.tr("pdf_ask_detail"), parent=self)
        b_with = box.addButton(self.tr("pdf_with_detail"), QMessageBox.AcceptRole)
        b_without = box.addButton(self.tr("pdf_without_detail"), QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(b_with)
        box.exec()
        if box.clickedButton() not in (b_with, b_without):
            return  # 取消
        with_detail = box.clickedButton() is b_with
        path = self._ask_path(os.path.join(os.path.expanduser("~"), "Documents", f"NoodleFun_{y}-{m:02d}.pdf"))
        if not path:
            return
        try:
            report.build_monthly(path, self.db, y, m, self.tr, include_expense_detail=with_detail)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "PDF", self.tr("pdf_error") + str(e))
            return
        self._done(path)

    def export_day(self):
        d = iso(self.day.date())
        path = self._ask_path(os.path.join(os.path.expanduser("~"), "Documents", f"NoodleFun_{d}.pdf"))
        if not path:
            return
        try:
            report.build_daily(path, self.db, d, self.tr)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "PDF", self.tr("pdf_error") + str(e))
            return
        self._done(path)


# ---------------------------------------------------------------- 更新
class VaultSyncSignals(QObject):
    done = Signal(str, bool, str)
    reconcile_done = Signal(str, bool, object, str)
    month_done = Signal(str, bool, object, str)
    batch_done = Signal(object, object, str)


class VaultSyncSettingsDialog(QDialog):
    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("NFF ↔ 信息库同步设置")
        self.resize(520, 180)
        self.url = QLineEdit(db.get_setting("vault_api_url", "https://vault-api.noodlefun.at"))
        saved_token = _secret.unprotect(db.get_setting("vault_nff_token", "")) or ""
        self.token = QLineEdit(saved_token)
        self.token.setEchoMode(QLineEdit.Password)
        self.token.setPlaceholderText("Vault API Token（在 API 接入管理中生成）")
        form = QFormLayout()
        form.addRow("Vault API 地址", self.url)
        form.addRow("同步密钥", self.token)
        self.hint = QLabel("请在 Vault 后台「API 接入管理」为 NFF 创建 Token，并同时授予每日营业额读取和写入权限；如需同步删除，还需授予删除权限。Token 只显示一次，可随时在 Vault 后台撤销。")
        self.hint.setWordWrap(True)
        save = QPushButton("保存")
        cancel = QPushButton("取消")
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(save)
        buttons.addWidget(cancel)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.hint)
        layout.addLayout(buttons)
        save.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)

    def persist(self):
        self.db.set_setting("vault_api_url", self.url.text().strip().rstrip("/"))
        token = self.token.text().strip()
        if token:
            protected = _secret.protect(token)
            if not protected:
                QMessageBox.warning(self, "同步设置", "无法使用 Windows DPAPI 安全保存同步密钥。请在 Windows 环境中配置。")
                return False
            self.db.set_setting("vault_nff_token", protected)
        else:
            self.db.set_setting("vault_nff_token", "")
        return True


class UpdateSignals(QObject):
    found = Signal(object)    # info dict 或 None
    failed = Signal(str)


class GlobalSearchDialog(QDialog):
    """搜索全部记录（营业额 / 支出 / 银行收入 / 现金存入 / 工资 / 工时 / 资金记录）。双击一行跳到对应页面。"""

    def __init__(self, db, tr, goto, parent=None):
        super().__init__(parent)
        self.db, self.tr, self.goto = db, tr, goto
        self.setWindowTitle(tr("global_search"))
        self.resize(900, 560)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(tr("gs_ph"))
        self.edit.setClearButtonEnabled(True)
        self.table = make_table([tr("gs_source"), tr("date"), tr("gs_text"), tr("amount")])
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.lbl = QLabel(tr("gs_hint"))
        lay = QVBoxLayout(self)
        lay.addWidget(self.edit)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.lbl)
        self.edit.textChanged.connect(self.run)
        self.table.cellDoubleClicked.connect(self.jump)
        self._rows = []
        self.edit.setFocus()

    def run(self, *_):
        self._rows = search_all(self.db, self.tr, self.edit.text())
        self.table.setRowCount(0)
        for r in self._rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            d = r["date"]
            shown = _date.fromisoformat(d).strftime("%d.%m.%Y") if len(d) == 10 else d
            self.table.setItem(i, 0, cell(r["label"]))
            self.table.setItem(i, 1, cell(shown))
            self.table.setItem(i, 2, cell(r["text"]))
            self.table.setItem(i, 3, cell(fmt_eur(r["cents"]) if r["cents"] is not None else "", right=True))
        self.lbl.setText(self.tr("gs_count", n=len(self._rows)) if self.edit.text().strip() else self.tr("gs_hint"))

    def jump(self, row, _col):
        if 0 <= row < len(self._rows):
            self.goto(self._rows[row]["source"], self.edit.text())


class MainWindow(QMainWindow):
    def __init__(self, db: Database):
        super().__init__()
        self.db = db
        self.tr = Translator(db.get_setting("lang", "zh"))
        self.sig = UpdateSignals()
        self.sig.found.connect(self.on_update_result)
        self.sig.failed.connect(self.on_update_error)
        self._manual = False
        self.vault_sig = VaultSyncSignals()
        self.vault_sig.done.connect(self.on_vault_sync_done)
        self.vault_sig.reconcile_done.connect(self.on_vault_reconcile_done)
        self.vault_sig.month_done.connect(self.on_vault_month_sync_done)
        self.vault_sig.batch_done.connect(self._conflict_batch_done)
        self._conflict_busy = False
        self._vault_queue = queue.Queue()
        self._vault_poll_inflight = False
        threading.Thread(target=self._vault_sync_worker, daemon=True).start()
        self.setWindowIcon(QIcon(str(resource_path("assets/icon.ico"))))
        self.resize(1000, 700)
        self.build()
        # Vault is cloud-hosted while NFF is a local desktop app; poll the current month
        # so Vault-side edits reach NFF without requiring the user to press Sync.
        self.vault_poll_timer = QTimer(self)
        self.vault_poll_timer.timeout.connect(self.poll_vault_month)
        self.vault_poll_timer.start(60_000)

    # 切换语言时整体重建界面
    def build(self):
        t = self.tr
        self.setWindowTitle(f"{t('app_title')}  v{__version__}")
        tabs = QTabWidget()
        self.tabs = tabs
        self.rev = RevenueTab(self.db, t)
        self.exp = ExpenseTab(self.db, t)
        self.inc = IncomeTab(self.db, t)
        self.stmt = StatementsTab(self.db, t)
        self.pay = PayrollTab(self.db, t)
        self.sumt = SummaryTab(self.db, t)
        self.year = YearTab(self.db, t)
        self.funds = FundsTab(self.db, t)
        self.profit = ProfitTab(self.db, t)
        tabs.addTab(self.rev, t("tab_revenue"))
        bank = QTabWidget()                      # 银行流水：支出 / 收入 两个子页
        self.bank = bank
        bank.addTab(self.exp, t("sub_expense"))
        bank.addTab(self.inc, t("sub_income"))
        tabs.addTab(bank, t("tab_bank"))
        tabs.addTab(self.stmt, t("tab_statements"))
        tabs.addTab(self.pay, t("tab_payroll"))
        tabs.addTab(self.sumt, t("tab_summary"))
        tabs.addTab(self.year, t("tab_year"))
        tabs.addTab(self.profit, t("tab_profit"))
        tabs.addTab(self.funds, t("tab_funds"))
        tabs.currentChanged.connect(lambda _i: (self.sumt.reload(), self.year.reload(), self.exp.refresh_categories(),
                                                self.profit.reload(), self.funds.refresh()))
        self.rev.changed.connect(self.sumt.reload)
        self.rev.synced.connect(self.sync_selected_revenue)
        self.rev.deleted.connect(self.delete_vault_revenue)
        self.rev.refresh_requested.connect(self.refresh_vault_month)
        self.exp.changed.connect(self.sumt.reload)
        self.inc.changed.connect(self.sumt.reload)
        self.stmt.changed.connect(self.sumt.reload)
        self.setCentralWidget(tabs)
        self.build_menu()
        QTimer.singleShot(0, lambda: self.rev.date.setFocus(Qt.TabFocusReason))

    def open_search(self):
        dlg = GlobalSearchDialog(self.db, self.tr, self.goto_record, self)
        dlg.show()
        self._search_dlg = dlg   # 保持引用，非模态，可以边搜边切换页面

    def goto_record(self, source, query):
        """搜索结果双击：跳到对应页面（支出页会带上同样的搜索词）。"""
        if source == "exp":
            self.tabs.setCurrentWidget(self.bank)
            self.bank.setCurrentWidget(self.exp)
            self.exp.search_all.setChecked(True)
            self.exp.search.setText(query)
        elif source in ("inc", "cash"):
            self.tabs.setCurrentWidget(self.bank)
            self.bank.setCurrentWidget(self.inc)
        else:
            self.tabs.setCurrentWidget({"rev": self.rev, "pay": self.pay, "work": self.pay, "funds": self.funds}.get(source, self.rev))

    def build_menu(self):
        t = self.tr
        mb = self.menuBar()
        mb.clear()
        m = mb.addMenu(t("menu_file"))
        a = QAction(t("backup"), self, triggered=self.backup)
        m.addAction(a)
        m.addAction(QAction(t("open_data_dir"), self, triggered=lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(self.db.path.parent)))))
        sa = QAction(t("global_search"), self, triggered=self.open_search)
        sa.setShortcut("Ctrl+F")
        m.addAction(sa)
        m.addAction(QAction(t("bank_menu"), self, triggered=self.open_bank))
        m.addAction(QAction(t("mail_menu"), self, triggered=lambda: self.open_mail()))
        m.addAction(QAction("NFF ↔ 信息库同步设置", self, triggered=self.configure_vault_sync))
        m.addAction(QAction(t("change_data_dir"), self, triggered=self.change_data_dir))
        m.addSeparator()
        m.addAction(QAction(t("quit"), self, triggered=self.close))
        lm = mb.addMenu(t("menu_language"))
        for code, name in LANGS.items():
            act = QAction(name, self, checkable=True, checked=(code == t.lang))
            act.triggered.connect(lambda _=False, c=code: self.set_lang(c))
            lm.addAction(act)
        hm = mb.addMenu(t("menu_help"))
        hm.addAction(QAction(t("check_update"), self, triggered=lambda: self.check_update(manual=True)))
        hm.addAction(QAction(t("about"), self, triggered=lambda: QMessageBox.information(
            self, t("about"), t("about_text", v=__version__, p=str(self.db.path)))))

    def configure_vault_sync(self):
        dlg = VaultSyncSettingsDialog(self.db, self)
        if dlg.exec() == QDialog.Accepted:
            if not dlg.persist():
                return
            self.statusBar().showMessage("信息库同步设置已保存", 4000)

    def _vault_credentials(self):
        base = self.db.get_setting("vault_api_url", "").strip()
        token = (_secret.unprotect(self.db.get_setting("vault_nff_token", "")) or "").strip()
        return base, token

    def sync_selected_revenue(self):
        day = iso(self.rev.date.date())
        row = self.db.get_revenue(day)
        if row:
            base, token = self._vault_credentials()
            if base and token:
                channels = {c: int(row[c]) for c in CHANNELS}
                self._vault_queue.put(("reconcile", base, token, day, channels))

    def refresh_vault_month(self):
        if self._conflict_busy or self._vault_poll_inflight:
            return
        base, token = self._vault_credentials()
        if not base or not token:
            QMessageBox.information(self, "信息库同步", "请先在 NFF ↔ 信息库同步设置中填写 API 地址和 Token。")
            return
        d = self.rev.date.date()
        month = f"{d.year():04d}-{d.month():02d}"
        local_rows = [dict(r) for r in self.db.revenues_in_month(d.year(), d.month())]
        self.rev.btn_vault_refresh.setEnabled(False)
        self.statusBar().showMessage(f"正在合并 {month} 的信息库营业额…")
        self._vault_queue.put(("sync_month", base, token, month, local_rows))

    def poll_vault_month(self):
        base, token = self._vault_credentials()
        if not base or not token or not self.rev.btn_vault_refresh.isEnabled() or self._vault_poll_inflight or self._conflict_busy:
            return
        self._vault_poll_inflight = True
        d = _date.today()
        month = f"{d.year:04d}-{d.month:02d}"
        local_rows = [dict(r) for r in self.db.revenues_in_month(d.year, d.month)]
        self._vault_queue.put(("sync_month_auto", base, token, month, local_rows))

    def delete_vault_revenue(self, day):
        base, token = self._vault_credentials()
        if base and token:
            self._vault_queue.put(("delete", base, token, day, None))

    def _vault_sync_worker(self):
        while True:
            action, base, token, day, payload = self._vault_queue.get()
            try:
                if action == "delete":
                    _vault_sync.delete_day(base, token, day)
                    self.vault_sig.done.emit(day, True, "")
                elif action == "reconcile":
                    result = _vault_sync.reconcile_day(base, token, day, payload, getpass.getuser())
                    self.vault_sig.reconcile_done.emit(day, True, result, "")
                elif action == "resolve_batch":
                    completed, failed, error = conflict_batch.submit(
                        payload, lambda d, items: _vault_sync.resolve_conflicts(base, token, d, items, getpass.getuser()),
                        lambda d, result: self.vault_sig.reconcile_done.emit(d, True, {"resolved": True, "vault_updates": result.get("vault_updates", {}), "deferred": result.get("deferred_channels", [])}, ""))
                    self.vault_sig.batch_done.emit(completed, failed, error)
                elif action == "resolve":
                    result = _vault_sync.resolve_conflicts(base, token, day, payload["resolutions"], payload["operator"])
                    self.vault_sig.reconcile_done.emit(day, True, {"status": "resolved", "vault_updates": result.get("vault_updates", {}), "resolved": True, "deferred": result.get("deferred_channels", [])}, "")
                elif action in ("sync_month", "sync_month_auto"):
                    remote_rows = _vault_sync.read_month(base, token, day)
                    remote_by_date = {r["date"]: r for r in remote_rows}
                    local_by_date = {r["date"]: dict(r) for r in payload}
                    imported = []
                    pushed = 0
                    conflicts = []
                    legacy = []
                    checked = 0
                    for date_key, remote in remote_by_date.items():
                        if date_key not in local_by_date:
                            values = {c: int(remote.get(f"{c}_cents", 0)) for c in CHANNELS}
                            if int(remote.get("amount_cents", 0)) > 0 and sum(values.values()) == 0:
                                legacy.append(date_key)
                                continue
                            local_by_date[date_key] = {"date": date_key, **values}
                            imported.append({"date": date_key, "channels": values})
                    vault_updates = {}
                    for date_key, local in local_by_date.items():
                        result = _vault_sync.reconcile_day(base, token, date_key, {c: int(local.get(c, 0)) for c in CHANNELS}, getpass.getuser())
                        checked += 1
                        if date_key not in remote_by_date:
                            pushed += 1
                        updates = result.get("vault_updates") or {}
                        if updates:
                            vault_updates[date_key] = updates
                        if result.get("conflicts"):
                            conflicts.append({"date": date_key, "items": result["conflicts"]})
                    self.vault_sig.month_done.emit(day, True, {
                        "imported": imported, "pushed": pushed, "conflicts": conflicts,
                        "vault_updates": vault_updates, "legacy": legacy, "checked": checked, "automatic": action == "sync_month_auto",
                    }, "")
            except Exception as exc:  # noqa: BLE001
                if action in ("sync_month", "sync_month_auto"):
                    self.vault_sig.month_done.emit(day, False, {"automatic": action == "sync_month_auto"}, str(exc))
                elif action in ("reconcile", "resolve"):
                    self.vault_sig.reconcile_done.emit(day, False, None, str(exc))
                else:
                    self.vault_sig.done.emit(day, False, str(exc))
            finally:
                self._vault_queue.task_done()

    def _apply_vault_values(self, day, values):
        if not values:
            return
        row = self.db.get_revenue(day)
        merged = {c: int(row[c]) if row else 0 for c in CHANNELS}
        merged.update({c: int(v) for c, v in values.items() if c in CHANNELS})
        self.db.save_revenue(day, merged, row["note"] if row else "Vault sync")
        if iso(self.rev.date.date()) == day:
            self.rev.on_date()
        self.rev.reload()
        self.sumt.reload()

    def _ask_conflict_resolution(self, groups):
        if not groups:
            return
        if self._conflict_busy:
            return
        self._conflict_busy = True
        self.rev.btn_vault_refresh.setEnabled(False)
        dlg = QDialog(self)
        dlg.setWindowTitle("营业额数据冲突")
        dlg.resize(850, 480)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel("请选择每项金额的数据来源；暂不处理将保留双方数据。"))
        rows = [(g["date"], item) for g in groups for item in g["items"]]
        table = QTableWidget(len(rows), 5, dlg)
        table.setHorizontalHeaderLabels(["日期", "渠道", "NFF", "Vault", "数据来源"])
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        combos = []
        for i, (day, item) in enumerate(rows):
            for j, value in enumerate((day, self.tr(item["channel"]), fmt_eur(int(item["nff_cents"])), fmt_eur(int(item["vault_cents"])))):
                table.setItem(i, j, QTableWidgetItem(str(value)))
            combo = QComboBox(table)
            for label, value in (("请选择", ""), ("NFF", "nff"), ("Vault", "vault"), ("暂不处理", "skip")):
                combo.addItem(label, value)
            table.setCellWidget(i, 4, combo)
            combos.append(combo)
        layout.addWidget(table)
        progress = QLabel()
        layout.addWidget(progress)
        buttons = QHBoxLayout()
        cancel = QPushButton("取消")
        confirm = QPushButton("统一确认提交")
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(confirm)
        layout.addLayout(buttons)
        def update():
            count = sum(bool(c.currentData()) for c in combos)
            progress.setText(f"已选择 {count}/{len(combos)} 项" + ("；请完成全部选择" if count != len(combos) else ""))
            confirm.setEnabled(count == len(combos))
        for combo in combos:
            combo.currentIndexChanged.connect(update)
        update()
        cancel.clicked.connect(dlg.reject)
        confirm.clicked.connect(dlg.accept)
        if dlg.exec() != QDialog.Accepted:
            self._conflict_batch_done([], None, "已取消，未提交冲突选择")
            return
        try:
            batch = conflict_batch.prepare(groups, [c.currentData() for c in combos])
            base, token = self._vault_credentials()
            if not base or not token:
                raise ValueError("同步配置缺失")
            for day, items in batch.items():
                row = self.db.get_revenue(day)
                if row is None or any(int(row[i["channel"]]) != int(i["nff_cents"]) for i in items):
                    raise ValueError(f"{day} 本地金额已变化，请重新同步")
        except Exception as exc:
            self._conflict_batch_done([], "未提交", str(exc))
            return
        self.centralWidget().setEnabled(False)
        self.menuBar().setEnabled(False)
        self.statusBar().showMessage("正在提交冲突选择…")
        self._vault_queue.put(("resolve_batch", base, token, "", batch))

    def _conflict_batch_done(self, completed, failed, error):
        self.centralWidget().setEnabled(True)
        self.menuBar().setEnabled(True)
        self.rev.btn_vault_refresh.setEnabled(True)
        if failed:
            QMessageBox.warning(self, "冲突提交未全部完成", f"已确认日期：{', '.join(completed) or '无'}\n停止于：{failed}\n{error}\n失败日期可能已在服务器写入；后续日期未提交。请重新同步核对，不要直接重试旧选择。")
        self._conflict_busy = False
        self.statusBar().showMessage(error or f"冲突提交完成：{len(completed)} 天", 8000)

    def on_vault_reconcile_done(self, day, ok, result, error):
        if not ok:
            self.statusBar().showMessage(f"信息库同步失败（{day}）：{error}", 8000)
            return
        if result.get("resolved"):
            self._apply_vault_values(day, result.get("vault_updates", {}))
            if result.get("deferred"):
                self.statusBar().showMessage(f"{day} 的未处理冲突已记录，下次同步时继续提示。", 6000)
            else:
                self.statusBar().showMessage(f"{day} 的冲突已处理并记录审计。", 5000)
            return
        self._apply_vault_values(day, result.get("vault_updates", {}))
        conflicts = result.get("conflicts", [])
        if conflicts:
            self._ask_conflict_resolution([{"date": day, "items": conflicts}])
        else:
            self.statusBar().showMessage(f"信息库同步完成：{day}", 3000)

    def on_vault_sync_done(self, day, ok, error):
        if ok:
            self.statusBar().showMessage(f"信息库已更新：{day}", 3000)
        else:
            self.statusBar().showMessage(f"信息库同步失败（{day}）：{error}", 8000)

    def on_vault_month_sync_done(self, month, ok, result, error):
        self.rev.btn_vault_refresh.setEnabled(not self._conflict_busy)
        automatic = bool(result and result.get("automatic"))
        if automatic:
            self._vault_poll_inflight = False
        if not ok:
            # Keep automatic polling quiet, but expose the same diagnostic in
            # the status bar; manual sync also gets the full error dialog.
            self.statusBar().showMessage(f"信息库自动同步失败（{month}）：{error}", 15000)
            if not automatic:
                QMessageBox.warning(self, "信息库同步失败", error)
            return
        imported = result.get("imported", [])
        for item in imported:
            self.db.save_revenue(item["date"], item["channels"], "Vault import")
        for date_key, updates in (result.get("vault_updates") or {}).items():
            self._apply_vault_values(date_key, updates)
        self.rev.reload()
        self.rev.on_date()
        conflicts = result.get("conflicts", [])
        legacy = result.get("legacy", [])
        legacy_text = ("\n旧版只有总额、没有渠道明细，未导入：" + ", ".join(legacy)) if legacy else ""
        if not automatic:
            QMessageBox.information(
                self, "信息库同步完成",
                f"月份：{month}\n检查日期：{result.get('checked', 0)}\n从 Vault 补入 NFF：{len(imported)} 天"
                f"\nNFF 新增到 Vault：{result.get('pushed', 0)} 天\n待人工处理的渠道冲突：{sum(len(x['items']) for x in conflicts)}"
                f"{legacy_text}",
            )
        if conflicts:
            self._ask_conflict_resolution(conflicts)
            return
        # The manual sync handler previously left the persistent "正在合并…" status
        # message visible even after the worker had emitted month_done successfully.
        # Restore a finite completion message after all UI-side imports/updates finish.
        if not automatic:
            self.statusBar().showMessage(
                f"信息库同步完成：{month}（检查 {result.get('checked', 0)} 天）", 5000
            )

    def set_lang(self, code):
        self.db.set_setting("lang", code)
        self.tr = Translator(code)
        self.build()

    def change_data_dir(self):
        t = self.tr
        cur = self.db.path.parent
        d = QFileDialog.getExistingDirectory(self, t("choose_data_dir_title"), str(cur))
        if not d or Path(d) == cur:
            return
        target = Path(d) / "finance.db"
        try:
            if target.exists():
                QMessageBox.information(self, t("change_data_dir"), t("data_dir_found", p=d) + "\n\n" + t("data_dir_sync_hint"))
            else:
                if QMessageBox.question(self, t("change_data_dir"), t("data_dir_copy", p=d) + "\n\n" + t("data_dir_sync_hint")) != QMessageBox.Yes:
                    return
                self.db.backup_to(str(target))
            new_db = Database(target)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, t("change_data_dir"), t("data_dir_error") + str(e))
            return
        old = self.db
        self.db = new_db
        save_data_dir(d)
        old.close()
        self.tr = Translator(new_db.get_setting("lang", "zh"))  # 语言等设置随数据文件夹一起恢复
        self.build()
        self.statusBar().showMessage(self.tr("data_dir_switched") + d, 6000)

    def open_bank(self):
        dlg = BankImportDialog(self.db, self.tr, self)
        dlg.imported.connect(self.refresh_after_import)
        dlg.exec()

    def refresh_after_import(self):
        self.rev._month = None
        self.rev.on_date()
        self.exp.refresh_categories()
        self.exp.reload()
        self.inc.reload()
        self.stmt.reload()
        self.sumt.reload()

    def open_mail(self, ym=None):
        MailDialog(self.db, self.tr, self, ym).exec()

    def check_month_end(self):
        """月底（当月最后一天，或下月前 5 天内尚未发送）提醒打包发送；每天最多问一次。"""
        db = self.db
        if db.get_setting("mail_remind", "0") != "1" or not db.get_setting("mail_to"):
            return
        today = _date.today()
        if today.day == calendar.monthrange(today.year, today.month)[1]:
            ym = (today.year, today.month)
        elif today.day <= 5:
            ym = (today.year - (today.month == 1), (today.month - 2) % 12 + 1)
        else:
            return
        if db.get_setting("mail_last_sent") == f"{ym[0]}-{ym[1]:02d}" or db.get_setting("mail_snooze") == today.isoformat():
            return
        db.set_setting("mail_snooze", today.isoformat())
        if QMessageBox.question(self, self.tr("mail_title"), self.tr("mail_remind_ask", month=f"{ym[1]:02d}/{ym[0]}")) == QMessageBox.Yes:
            self.open_mail(ym)

    def backup(self):
        path, _ = QFileDialog.getSaveFileName(self, self.tr("backup"), "NoodleFun_backup.db", "SQLite (*.db)")
        if path:
            self.db.backup_to(path)
            QMessageBox.information(self, self.tr("backup"), self.tr("backup_done") + path)

    # ---- 自动更新 ----
    def check_update(self, manual=False):
        self._manual = manual
        if not updater.repo_configured():
            if manual:
                QMessageBox.information(self, self.tr("check_update"), self.tr("update_repo_unset"))
            return

        def work():
            try:
                self.sig.found.emit(updater.check_latest())
            except Exception as e:  # noqa: BLE001
                self.sig.failed.emit(str(e))

        threading.Thread(target=work, daemon=True).start()

    def on_update_error(self, msg):
        if self._manual:
            QMessageBox.warning(self, self.tr("check_update"), self.tr("update_failed") + msg)

    def on_update_result(self, info):
        if not info:
            if self._manual:
                QMessageBox.information(self, self.tr("check_update"), self.tr("update_none"))
            return
        q = QMessageBox.question(self, self.tr("check_update"),
                                 self.tr("update_available", new=info["version"], cur=__version__))
        if q != QMessageBox.Yes:
            return
        dlg = QProgressDialog(self.tr("downloading"), self.tr("cancel"), 0, 100, self)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.show()

        def prog(got, total):
            if total:
                dlg.setValue(int(got * 100 / total))
            QApplication.processEvents()

        try:
            path = updater.download(info, prog, dlg.wasCanceled)
        except Exception as e:  # noqa: BLE001
            dlg.close()
            if str(e) != "cancelled":
                QMessageBox.warning(self, self.tr("check_update"), self.tr("update_failed") + str(e))
            return
        dlg.close()
        self.db.conn.commit()
        updater.run_installer(path)
        QApplication.quit()


def open_database() -> Database:
    """首次运行让用户选择数据文件夹；重装后选回原文件夹即可恢复全部数据与设置。"""
    tr = Translator("zh")
    d = configured_data_dir()
    if d is None:
        if (default_data_dir() / "finance.db").exists():  # 旧版本已有数据：继续使用
            d = default_data_dir()
        else:
            QMessageBox.information(None, tr("choose_data_dir_title"), tr("first_run_msg"))
            chosen = QFileDialog.getExistingDirectory(None, tr("choose_data_dir_title"))
            d = Path(chosen) if chosen else default_data_dir()
        save_data_dir(d)
    while True:
        try:
            db = Database(Path(d) / "finance.db")
            return db
        except Exception as e:  # noqa: BLE001  例如 OneDrive 文件夹暂时不可用
            QMessageBox.warning(None, tr("choose_data_dir_title"), f"{tr('data_dir_error')}\n{d}\n{e}")
            chosen = QFileDialog.getExistingDirectory(None, tr("choose_data_dir_title"))
            d = Path(chosen) if chosen else default_data_dir()
            save_data_dir(d)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # 只允许一个实例：已经有一个在运行就把它带到前台，自己退出（先于打开数据库，避免两个程序同时写同一个文件）
    si = SingleInstance()
    if si.already_running():
        sys.exit(0)
    if not si.listen() and si.already_running():     # 两个实例同时启动时，只留先监听成功的那个
        sys.exit(0)
    holder = []
    si.on_activate = lambda: bring_to_front(holder[0] if holder else None)
    db = open_database()
    w = MainWindow(db)
    holder.append(w)
    w.show()
    QTimer.singleShot(4000, w.check_month_end)
    timer = QTimer(w)
    timer.timeout.connect(w.check_month_end)
    timer.start(30 * 60 * 1000)
    if "--no-update-check" not in sys.argv:
        w.check_update(manual=False)  # 启动时静默检查
    sys.exit(app.exec())
