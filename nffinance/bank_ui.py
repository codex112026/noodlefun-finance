"""银行流水导入窗口：读取文件 → 列出全部收入/支出 → 勾选需要的 → 按日期写入营业额/支出。"""
import json
import hashlib
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListView, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout,
)

from . import bankimport as B
from .db import CHANNELS
from .i18n import fmt_eur


class BankImportDialog(QDialog):
    imported = Signal()

    def __init__(self, db, tr, parent=None):
        super().__init__(parent)
        self.db, self.tr = db, tr
        self.rows, self.headers, self.txns = [], [], []
        self._skipped = 0
        self._lock = False
        t = tr
        self.setWindowTitle(t("bank_title"))
        self.resize(1100, 760)

        self.btn_file = QPushButton(t("bank_file"))
        self.lbl_file = QLabel()
        top = QHBoxLayout()
        top.addWidget(self.btn_file)
        top.addWidget(self.lbl_file, 1)

        self.header_row = QSpinBox()
        self.header_row.setRange(1, 200)
        self.c_date, self.c_amount, self.c_credit = QComboBox(), QComboBox(), QComboBox()
        self.reverse = QCheckBox(t("bank_reverse"))
        m1 = QHBoxLayout()
        for label, w in ((t("bank_header_row"), self.header_row), (t("bank_col_date"), self.c_date),
                         (t("bank_col_amount"), self.c_amount), (t("bank_col_credit"), self.c_credit)):
            m1.addWidget(QLabel(label))
            m1.addWidget(w)
        m1.addWidget(self.reverse)
        m1.addStretch()
        self.desc_list = QListWidget()
        self.desc_list.setFlow(QListView.LeftToRight)
        self.desc_list.setWrapping(True)
        self.desc_list.setMaximumHeight(64)
        m2 = QHBoxLayout()
        m2.addWidget(QLabel(t("bank_col_desc")))
        m2.addWidget(self.desc_list, 1)

        self.f_kind = QComboBox()
        for k in ("bank_f_all", "bank_f_income", "bank_f_expense"):
            self.f_kind.addItem(t(k))
        self.f_text = QLineEdit()
        self.f_text.setPlaceholderText(t("bank_search"))
        self.btn_ci, self.btn_ce = QPushButton(t("bank_check_income")), QPushButton(t("bank_check_expense"))
        self.btn_ca, self.btn_cn = QPushButton(t("bank_check_all")), QPushButton(t("bank_check_none"))
        f = QHBoxLayout()
        f.addWidget(self.f_kind)
        f.addWidget(self.f_text, 1)
        for b in (self.btn_ci, self.btn_ce, self.btn_ca, self.btn_cn):
            f.addWidget(b)

        self.set_channel = QComboBox()
        for ch in CHANNELS:
            self.set_channel.addItem(t(ch), ch)
        self.btn_set_channel = QPushButton(t("bank_apply_income"))
        self.set_cat = QComboBox()
        self.set_cat.setEditable(True)
        self.set_cat.setMinimumWidth(180)
        self.btn_set_cat = QPushButton(t("bank_apply_expense"))
        a = QHBoxLayout()
        a.addWidget(self.set_channel)
        a.addWidget(self.btn_set_channel)
        a.addSpacing(20)
        a.addWidget(self.set_cat)
        a.addWidget(self.btn_set_cat)
        a.addStretch()

        heads = ["", t("date"), t("amount"), t("bank_desc"), t("bank_kind"), t("bank_target"), t("bank_status")]
        self.table = QTableWidget(0, len(heads))
        self.table.setHorizontalHeaderLabels(heads)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(3, QHeaderView.Stretch)
        for c, w in ((0, 34), (1, 90), (2, 110), (4, 60), (5, 190), (6, 130)):
            h.setSectionResizeMode(c, QHeaderView.Fixed)
            self.table.setColumnWidth(c, w)

        self.lbl_summary = QLabel()
        note = QLabel(t("bank_note"))
        note.setWordWrap(True)
        note.setStyleSheet("color: #e0a030;")
        self.btn_undo = QPushButton(t("bank_undo"))
        self.btn_import = QPushButton(t("bank_import"))
        self.btn_import.setDefault(True)
        btn_close = QPushButton(t("close"))
        bottom = QHBoxLayout()
        bottom.addWidget(self.btn_undo)
        bottom.addStretch()
        bottom.addWidget(self.btn_import)
        bottom.addWidget(btn_close)

        lay = QVBoxLayout(self)
        for part in (top, m1, m2, f, a):
            lay.addLayout(part)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.lbl_summary)
        lay.addWidget(note)
        lay.addLayout(bottom)

        self.btn_file.clicked.connect(self.choose_file)
        self.header_row.valueChanged.connect(lambda _v: self.set_header(self.header_row.value() - 1))
        for c in (self.c_date, self.c_amount, self.c_credit):
            c.currentIndexChanged.connect(self.reparse)
        self.reverse.toggled.connect(self.reparse)
        self.desc_list.itemChanged.connect(self.reparse)
        self.f_kind.currentIndexChanged.connect(self.apply_filter)
        self.f_text.textChanged.connect(self.apply_filter)
        self.btn_ci.clicked.connect(lambda: self.check_where(lambda tx: tx.cents > 0))
        self.btn_ce.clicked.connect(lambda: self.check_where(lambda tx: tx.cents < 0))
        self.btn_ca.clicked.connect(lambda: self.check_where(lambda tx: True))
        self.btn_cn.clicked.connect(lambda: self.check_where(lambda tx: False, only_visible=False))
        self.btn_set_channel.clicked.connect(lambda: self.apply_target(True))
        self.btn_set_cat.clicked.connect(lambda: self.apply_target(False))
        self.table.itemChanged.connect(self.update_summary)
        self.btn_import.clicked.connect(self.do_import)
        self.btn_undo.clicked.connect(self.undo)
        btn_close.clicked.connect(self.accept)
        self.refresh_categories()
        self.update_undo()

    # ---------- 读文件 / 列设置 ----------
    def refresh_categories(self):
        cur = self.set_cat.currentText()
        self.set_cat.clear()
        self.set_cat.addItems(self.db.categories())
        self.set_cat.setEditText(cur)

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, self.tr("bank_file"), "", self.tr("bank_filter"))
        if not path:
            return
        try:
            self.rows, _src = B.read_table(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, self.tr("bank_title"), self.tr("bank_read_error") + str(e))
            return
        self.lbl_file.setText(path)
        self._lock = True
        self.header_row.setValue(B.guess_header_row(self.rows) + 1)
        self._lock = False
        self.set_header(self.header_row.value() - 1)

    def _map_key(self):
        return "bank_map:" + hashlib.sha1("|".join(self.headers).encode("utf-8")).hexdigest()[:16]

    def set_header(self, idx):
        if self._lock:
            return
        self._lock = True
        self.headers = B.headers_of(self.rows, idx)
        saved = self.db.get_setting(self._map_key())
        m = json.loads(saved) if saved else B.detect_columns(self.headers)
        names = [f"{i + 1}: {h}" for i, h in enumerate(self.headers)]
        for combo, key, optional in ((self.c_date, "date", False), (self.c_amount, "amount", False),
                                     (self.c_credit, "credit", True)):
            combo.clear()
            if optional:
                combo.addItem(self.tr("bank_none"), -1)
            for i, n in enumerate(names):
                combo.addItem(n, i)
            combo.setCurrentIndex(max(0, combo.findData(m.get(key, -1))))
        self.reverse.setChecked(bool(m.get("reverse", False)))
        self.desc_list.clear()
        for i, n in enumerate(names):
            it = QListWidgetItem(n)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if i in m.get("desc", []) else Qt.Unchecked)
            it.setData(Qt.UserRole, i)
            self.desc_list.addItem(it)
        self._lock = False
        self.reparse()

    def mapping(self):
        return {
            "date": self.c_date.currentData(), "amount": self.c_amount.currentData(),
            "credit": self.c_credit.currentData() if self.c_credit.currentData() is not None else -1,
            "desc": [self.desc_list.item(i).data(Qt.UserRole) for i in range(self.desc_list.count())
                     if self.desc_list.item(i).checkState() == Qt.Checked],
            "reverse": self.reverse.isChecked(),
        }

    def reparse(self, *_):
        if self._lock or not self.rows:
            return
        m = self.mapping()
        self.txns, self._skipped = B.build_txns(self.rows, self.header_row.value() - 1, m["date"], m["amount"],
                                          m["credit"], m["desc"], m["reverse"])
        # 刷卡结算：按银行说明里的 /B /D /U 自动生成手续费支出行，插在对应入账行之后
        # 现金流口径（默认）：到账金额已扣手续费，不再单独生成手续费；毛额口径才生成
        extra = B.card_fee_txns(self.txns) if self.db.get_setting("report_basis", "cash") == "gross" else []
        for idx, ftx in sorted(extra, key=lambda x: x[0], reverse=True):
            self.txns.insert(idx + 1, ftx)
        done = self.db.imported_hashes()
        for tx in self.txns:
            tx.done = tx.key in done
        self.populate()
        if not self.txns:
            self.lbl_summary.setText(self.tr("bank_no_rows"))

    # ---------- 表格 ----------
    def populate(self):
        t = self.tr
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        cats = self.db.categories()
        gray = QBrush(QColor("#777777"))
        for tx in self.txns:
            r = self.table.rowCount()
            self.table.insertRow(r)
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            internal = B.is_internal(tx.desc)
            ik = B.income_kind(tx.desc)[0] if tx.cents > 0 else None
            on = (not tx.done) and not internal and not tx.off and (tx.cents < 0 or ik in ("platform", "deposit"))
            chk.setCheckState(Qt.Checked if on else Qt.Unchecked)
            if tx.done or tx.cents == 0:
                chk.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(r, 0, chk)
            self.table.setItem(r, 1, QTableWidgetItem(tx.date.strftime("%d.%m.%Y")))
            amt = QTableWidgetItem(fmt_eur(tx.cents))
            amt.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            amt.setForeground(QBrush(QColor("#5cb85c" if tx.cents > 0 else "#d9534f")))
            self.table.setItem(r, 2, amt)
            desc = QTableWidgetItem(tx.desc)
            desc.setToolTip(tx.desc)
            self.table.setItem(r, 3, desc)
            self.table.setItem(r, 4, QTableWidgetItem(t("bank_income") if tx.cents > 0 else t("bank_expense")))
            status = t("bank_done_row") if tx.done else (
                t("bank_auto_fee") if tx.auto
                else (t("bank_internal") if internal else
                      (t("bank_platform") + " → " + B.payout_period(tx.desc, tx.date, B.income_kind(tx.desc)[1])
                       if ik == "platform" else t("bank_deposit") if ik == "deposit" else t("bank_new"))))
            self.table.setItem(r, 6, QTableWidgetItem(status))
            if tx.cents > 0:
                combo = QComboBox()
                for ch in CHANNELS:
                    combo.addItem(t(ch), ch)
                combo.setCurrentIndex(CHANNELS.index(B.guess_channel(tx.desc)))
            else:
                combo = QComboBox()
                combo.setEditable(True)
                combo.addItems(cats)
                combo.setEditText(self.db.get_rule(B.rule_key(tx.desc)) or (B.CARD_FEE_CATEGORY if tx.auto else ""))
            combo.setEnabled(not tx.done and tx.cents != 0)
            self.table.setCellWidget(r, 5, combo)
            if tx.done:
                for c in (1, 2, 3, 4, 6):
                    self.table.item(r, c).setForeground(gray)
        self.table.blockSignals(False)
        self.apply_filter()
        self.update_summary()

    def apply_filter(self, *_):
        kind, text = self.f_kind.currentIndex(), self.f_text.text().strip().lower()
        for r, tx in enumerate(self.txns):
            hide = (kind == 1 and tx.cents <= 0) or (kind == 2 and tx.cents >= 0) or (text and text not in tx.desc.lower())
            self.table.setRowHidden(r, bool(hide))

    def check_where(self, pred, only_visible=True):
        self.table.blockSignals(True)
        for r, tx in enumerate(self.txns):
            item = self.table.item(r, 0)
            if tx.done or tx.cents == 0 or (only_visible and self.table.isRowHidden(r)):
                continue
            item.setCheckState(Qt.Checked if pred(tx) else Qt.Unchecked)
        self.table.blockSignals(False)
        self.update_summary()

    def apply_target(self, income: bool):
        for r, tx in enumerate(self.txns):
            if tx.done or self.table.item(r, 0).checkState() != Qt.Checked or (tx.cents > 0) != income:
                continue
            w = self.table.cellWidget(r, 5)
            if income:
                w.setCurrentIndex(self.set_channel.currentIndex())
            else:
                w.setEditText(self.set_cat.currentText().strip())

    def checked(self):
        return [(r, tx) for r, tx in enumerate(self.txns)
                if not tx.done and tx.cents != 0 and self.table.item(r, 0).checkState() == Qt.Checked]

    def update_summary(self, *_):
        if not self.txns:
            return
        sel = self.checked()
        exp = [tx for _r, tx in sel if tx.cents < 0]
        inc = [tx for _r, tx in sel if tx.cents > 0]
        text = self.tr("bank_summary", ne=len(exp), se=fmt_eur(-sum(t.cents for t in exp)), ni=len(inc),
                       si=fmt_eur(sum(t.cents for t in inc)), n=len(self.txns), d=sum(1 for t in self.txns if t.done))
        if getattr(self, "_skipped", 0):
            text += "  |  " + self.tr("bank_skipped", n=self._skipped)
        self.lbl_summary.setText(text)

    # ---------- 导入 / 撤销 ----------
    def do_import(self):
        sel = self.checked()
        exp = [tx for _r, tx in sel if tx.cents < 0]
        inc = [tx for _r, tx in sel if tx.cents > 0]
        if not sel:
            return
        q = self.tr("bank_confirm", ne=len(exp), se=fmt_eur(-sum(t.cents for t in exp)), ni=len(inc),
                    si=fmt_eur(sum(t.cents for t in inc)))
        if QMessageBox.question(self, self.tr("bank_title"), q) != QMessageBox.Yes:
            return
        batch = datetime.now().strftime("%Y%m%d%H%M%S%f")
        ne = ni = 0
        for r, tx in sel:
            w = self.table.cellWidget(r, 5)
            d = tx.date.isoformat()
            if tx.cents < 0:
                cat = w.currentText().strip() or self.tr("uncategorized")
                self.db.add_category(cat)
                eid = self.db.add_expense(d, cat, -tx.cents, tx.desc[:200])
                self.db.record_import(tx.key, batch, "expense", eid, d, tx.cents, tx.desc)
                self.db.set_rule(B.rule_key(tx.desc), cat)
                ne += 1
            else:
                ch = w.currentData()
                kind, guessed = B.income_kind(tx.desc)
                if kind == "platform" or ch in ("lieferando", "foodora", "wolt"):
                    # 刷卡结算 / 平台打款：记为实际到账（现金流收入），不加进手工录入的营业额
                    pch = guessed if kind == "platform" and ch == B.guess_channel(tx.desc) else ch
                    pid = self.db.add_platform_payout(d, pch, tx.cents, tx.desc, B.payout_period(tx.desc, tx.date, pch))
                    self.db.record_import(tx.key, batch, "platform", pid, d, tx.cents, tx.desc)
                elif kind == "deposit" and ch == B.guess_channel(tx.desc):  # 现金存入银行：记入资金页，不是收入
                    cid = self.db.add_cash_move(d, tx.cents, tx.desc)
                    self.db.record_import(tx.key, batch, "deposit", cid, d, tx.cents, tx.desc)
                else:
                    self.db.add_revenue_amount(d, ch, tx.cents)
                    self.db.record_import(tx.key, batch, "revenue", ch, d, tx.cents, tx.desc)
                ni += 1
        self.db.set_setting(self._map_key(), json.dumps(self.mapping()))
        self.db.conn.commit()
        self.refresh_categories()
        self.reparse()
        self.update_undo()
        self.imported.emit()
        QMessageBox.information(self, self.tr("bank_title"), self.tr("bank_done", ne=ne, ni=ni))

    def update_undo(self):
        self.btn_undo.setEnabled(self.db.last_batch()[0] is not None)

    def undo(self):
        batch, n = self.db.last_batch()
        if not batch:
            return
        if QMessageBox.question(self, self.tr("bank_undo"), self.tr("bank_undo_confirm", n=n)) != QMessageBox.Yes:
            return
        ne, ni = self.db.undo_batch(batch)
        self.reparse()
        self.update_undo()
        self.imported.emit()
        QMessageBox.information(self, self.tr("bank_undo"), self.tr("bank_undo_done", ne=ne, ni=ni))
