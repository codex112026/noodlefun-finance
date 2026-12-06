"""「平台账单」页：导入 Lieferando / foodora / wolt 的账单 PDF（可选 ZIP，含嵌套 ZIP），到账和抽成以账单为准。"""
import os
from datetime import date as _date

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QVBoxLayout, QWidget,
)

from . import statements as S
from .i18n import fmt_eur
from .widgets import MonthPicker, NavDateEdit, cell, iso, make_table, sort_cell


class ArrivalDialog(QDialog):
    """手动设置到账日期（账单没有匹配到银行流水时用）。"""

    def __init__(self, tr, current_iso, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("st_set_date"))
        self.date = NavDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("dd.MM.yyyy")
        if current_iso:
            self.date.setDate(QDate.fromString(current_iso, "yyyy-MM-dd"))
        self.clear = False
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btn_clear = box.addButton(tr("st_clear_date"), QDialogButtonBox.ResetRole)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        btn_clear.clicked.connect(self._clear)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(tr("st_set_date_hint")))
        lay.addWidget(self.date)
        lay.addWidget(box)

    def _clear(self):
        self.clear = True
        self.accept()


class StatementsTab(QWidget):
    changed = Signal()

    def __init__(self, db, tr):
        super().__init__()
        self.db, self.tr = db, tr
        t = tr
        self.btn_import = QPushButton(t("st_import"))
        self.month = MonthPicker()
        self.only_pending = QCheckBox(t("st_only_pending"))
        self.table = make_table([t("st_platform"), t("st_inv_date"), t("st_period"), t("st_sales"), t("st_fees"), t("st_vat"),
                                 t("st_fees_net"), t("st_payout"), t("st_arrival"), t("st_status")])
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.btn_del = QPushButton(t("remove"))
        self.lbl_total = QLabel()
        self.lbl_hint = QLabel(t("st_hint"))
        self.lbl_hint.setWordWrap(True)
        top = QHBoxLayout()
        top.addWidget(self.btn_import)
        top.addSpacing(16)
        top.addWidget(QLabel(t("st_month")))
        top.addWidget(self.month)
        top.addWidget(self.only_pending)
        top.addStretch()
        top.addWidget(self.lbl_total)
        main = QVBoxLayout(self)
        main.addLayout(top)
        main.addWidget(self.table, 1)
        main.addWidget(self.btn_del, 0, Qt.AlignLeft)
        main.addWidget(self.lbl_hint)
        self.btn_import.clicked.connect(self.do_import)
        self.btn_del.clicked.connect(self.remove)
        self.month.dateChanged.connect(self.reload)
        self.only_pending.toggled.connect(lambda _c: self.reload())
        self.table.cellDoubleClicked.connect(self.edit_arrival)
        self.reload()

    # ---- 导入 ----
    def do_import(self):
        files, _ = QFileDialog.getOpenFileNames(self, self.tr("st_import"), "", "PDF / ZIP (*.pdf *.zip)")
        if not files:
            return
        new = dup = skipped = failed = 0
        skipped_names = []
        for f in files:
            try:
                data = open(f, "rb").read()
                items = S.parse_zip(data, f) if f.lower().endswith(".zip") else [(os.path.basename(f), S.parse_pdf(data))]
            except Exception:
                failed += 1
                continue
            for name, r in items:
                if r is None:
                    skipped += 1
                    skipped_names.append(os.path.basename(name))
                    continue
                if self.db.add_statement(r, os.path.basename(name)):
                    new += 1
                else:
                    dup += 1
        matched = self.db.match_statements()
        self.db.conn.commit()
        self.reload()
        self.changed.emit()
        msg = self.tr("st_done", n=new, d=dup, s=skipped, m=matched, f=failed)
        if skipped_names:
            msg += "\n\n" + self.tr("st_skipped_head") + "\n" + "\n".join(skipped_names[:15])
        QMessageBox.information(self, self.tr("st_import"), msg)

    # ---- 显示 ----
    def reload(self, *_):
        y, m = self.month.ym()
        rows = [r for r in self.db.statements() if (r["inv_date"] or "")[:7] == f"{y}-{m:02d}"]
        if self.only_pending.isChecked():
            rows = [r for r in self.db.statements() if r["arrival_date"] is None]
        self.table.setRowCount(0)
        tot = {"sales": 0, "fees": 0, "vat": 0, "payout": 0}
        for r in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            fd = lambda d: _date.fromisoformat(d).strftime("%d.%m.%Y") if d else ""   # noqa: E731
            it = cell(self.tr("inc_" + r["platform"]))
            it.setData(Qt.UserRole + 1, r["id"])
            self.table.setItem(i, 0, it)
            self.table.setItem(i, 1, cell(fd(r["inv_date"])))
            self.table.setItem(i, 2, cell(f"{_date.fromisoformat(r['p_start']):%d.%m.}–{_date.fromisoformat(r['p_end']):%d.%m.}"))
            self.table.setItem(i, 3, cell(fmt_eur(r["sales"]), right=True))
            self.table.setItem(i, 4, cell(fmt_eur(r["fees"]), right=True))
            self.table.setItem(i, 5, cell(fmt_eur(r["vat"]) + (" ≈" if r["vat_estimated"] else ""), right=True))
            self.table.setItem(i, 6, cell(fmt_eur(r["fees"] - r["vat"]), right=True))
            self.table.setItem(i, 7, cell(fmt_eur(r["payout"]), right=True))
            self.table.setItem(i, 8, cell(fd(r["arrival_date"])))
            src = r["arrival_src"]
            status = (self.tr("st_s_bank") if src == "bank" else self.tr("st_s_auto") if src == "auto"
                      else self.tr("st_s_manual") if src == "manual" else self.tr("st_s_pending"))
            self.table.setItem(i, 9, cell(status))
            for k, key in (("sales", "sales"), ("fees", "fees"), ("vat", "vat"), ("payout", "payout")):
                tot[k] += r[key]
        self.lbl_total.setText(f"{self.tr('st_sales')} {fmt_eur(tot['sales'])} | {self.tr('st_fees')} {fmt_eur(tot['fees'])} "
                               f"({self.tr('st_vat')} {fmt_eur(tot['vat'])}) | {self.tr('st_payout')} {fmt_eur(tot['payout'])}  "
                               f"[{self.tr('records_n', n=len(rows))}]")

    def edit_arrival(self, row, _col):
        sid = self.table.item(row, 0).data(Qt.UserRole + 1)
        cur = next((r for r in self.db.statements() if r["id"] == sid), None)
        if cur is None:
            return
        dlg = ArrivalDialog(self.tr, cur["arrival_date"], self)
        if dlg.exec():
            self.db.set_statement_arrival(sid, None if dlg.clear else iso(dlg.date.date()))
            self.reload()
            self.changed.emit()

    def remove(self):
        ids = [self.table.item(r, 0).data(Qt.UserRole + 1) for r in sorted({i.row() for i in self.table.selectedIndexes()})]
        if not ids:
            return
        msg = self.tr("confirm_delete") if len(ids) == 1 else self.tr("confirm_delete_n", n=len(ids))
        if QMessageBox.question(self, self.tr("delete"), msg) == QMessageBox.Yes:
            self.db.delete_statements(ids)
            self.reload()
            self.changed.emit()
