"""「成本利润」页：采购、人工、固定费用、平台佣金 → 利润、占营业额的比例、扭亏需要的涨价幅度。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from . import analysis as A
from .funds_ui import SignedMoneyEdit
from .i18n import fmt_eur
from . import explain as X
from .hover import HoverExplain, ROLE_KEY, row_key
from .widgets import MonthPicker, cell, make_table


def pct(x):
    return f"{x * 100:.1f} %".replace(".", ",")


class GroupsDialog(QDialog):
    """给每个支出类别选成本组。保存后才写入；没保存过的类别用默认分组。"""

    def __init__(self, db, tr, parent=None):
        super().__init__(parent)
        self.db, self.tr = db, tr
        self.setWindowTitle(tr("pu_groups_title"))
        self.resize(460, 520)
        self.table = make_table([tr("category"), tr("pu_groups")])
        saved = db.category_groups()
        cats = sorted(set(db.categories()) | set(saved))
        self.combos = {}
        for c in cats:
            i = self.table.rowCount()
            self.table.insertRow(i)
            self.table.setItem(i, 0, cell(c))
            cb = QComboBox()
            for g in A.GROUPS:
                cb.addItem(tr("grp_" + g), g)
            cb.setCurrentIndex(A.GROUPS.index(saved.get(c) or A.default_group(c)))
            self.table.setCellWidget(i, 1, cb)
            self.combos[c] = cb
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.table)
        lay.addWidget(box)

    def accept(self):
        for c, cb in self.combos.items():
            self.db.set_category_group(c, cb.currentData())
        super().accept()


class ProfitTab(QWidget):
    def __init__(self, db, tr):
        super().__init__()
        self.db, self.tr = db, tr
        t = tr
        self.month = MonthPicker()
        self.target = QDoubleSpinBox()
        self.target.setRange(0, 90)
        self.target.setDecimals(1)
        self.target.setSuffix(" %")
        try:
            self.target.setValue(float(db.get_setting("target_margin", "10")))
        except ValueError:
            self.target.setValue(10.0)
        self.adjust = SignedMoneyEdit()
        self.adjust_note = QLineEdit()
        self.adjust_note.setPlaceholderText(t("pu_adjust_note"))
        self.btn_apply = QPushButton(t("pu_save"))
        self.btn_groups = QPushButton(t("pu_groups"))
        self.table = make_table([t("pr_item"), t("amount"), t("pr_pct"), t("pr_per100")])
        self.lbl_info = QLabel()
        self.lbl_info.setWordWrap(True)

        top = QHBoxLayout()
        top.addWidget(QLabel(t("month")))
        top.addWidget(self.month)
        top.addSpacing(12)
        top.addWidget(QLabel(t("pu_target")))
        top.addWidget(self.target)
        top.addStretch()
        top.addWidget(self.btn_groups)
        adj = QHBoxLayout()
        adj.addWidget(QLabel(t("pu_adjust")))
        adj.addWidget(self.adjust)
        adj.addWidget(self.adjust_note, 1)
        adj.addWidget(self.btn_apply)
        main = QVBoxLayout(self)
        main.addLayout(top)
        main.addLayout(adj)
        main.addWidget(self.table, 1)
        main.addWidget(self.lbl_info)

        self._p = None
        self._hv = [HoverExplain(self.table, self._explain), HoverExplain(self.lbl_info, self._explain_info)]   # 鼠标停 2.5 秒
        self.month.dateChanged.connect(self.load)
        self.btn_apply.clicked.connect(self.save)
        self.btn_groups.clicked.connect(self.edit_groups)
        self.target.valueChanged.connect(lambda _v: self.reload())
        self.load()

    def key(self):
        y, m = self.month.ym()
        return f"{y}-{m:02d}"

    def load(self, *_):
        rec = self.db.get_funds(self.key())
        self.adjust.set_value((rec["adjust"] or None) if rec else None)
        self.adjust_note.setText(rec["adjust_note"] if rec else "")
        self.reload()

    def save(self):
        self.db.set_setting("target_margin", str(self.target.value()))
        self.db.save_funds(self.key(), adjust=self.adjust.value() or 0, adjust_note=self.adjust_note.text().strip())
        self.reload()

    def edit_groups(self):
        if GroupsDialog(self.db, self.tr, self).exec():
            self.reload()

    def reload(self):
        y, m = self.month.ym()
        t = self.tr
        p = A.profit(self.db, y, m, self.target.value() / 100)
        self._p = p
        R = p["revenue"]
        rows = [("pr_revenue_cash", R), ("pr_food", p["food"]), ("platform_gap", p["commission"]), ("pr_gross", p["gross_profit"]),
                ("pr_labor", p["labor"]), ("pr_fixed", p["fixed"]), ("pr_other", p["other"])]
        if p["adjust"]:
            rows.append(("pr_adjust", -p["adjust"]))
        rows += [("pr_total_cost", p["total_cost"]), ("pr_profit", p["profit"])]
        self.table.setRowCount(0)
        for key, v in rows:
            i = self.table.rowCount()
            self.table.insertRow(i)
            bold = key in ("pr_gross", "pr_total_cost", "pr_profit")
            it0 = cell(t(key), bold=bold)
            it0.setData(ROLE_KEY, key)
            self.table.setItem(i, 0, it0)
            self.table.setItem(i, 1, cell(fmt_eur(v), right=True, bold=bold))
            self.table.setItem(i, 2, cell(pct(v / R) if R > 0 else "", right=True, bold=bold))
            self.table.setItem(i, 3, cell(fmt_eur(int(round(v * 10000 / R))) if R > 0 else "", right=True, bold=bold))
        if R <= 0:
            self.lbl_info.setText(t("pr_no_revenue"))
            return
        lines = [f"{t('pr_prime')}: {fmt_eur(p['prime'])} ({pct(p['ratio']['prime'])})"]
        if p.get("break_even"):
            lines.append(f"{t('pr_be')}: {fmt_eur(int(p['break_even']))}")
        if p["profit"] < 0:
            lines.append(f"{t('pr_up_be')}: {pct(p['price_up_break_even'])}")
        tm = self.target.value() / 100
        if p.get("price_up_target") is not None and p["profit"] < R * tm:
            lines.append(f"{t('pr_up_target', t=pct(tm))}: {pct(p['price_up_target'])}")
        lines.append(t("pr_basis_note", b=t("basis_payable") if p["summary"]["basis"] == "payable" else t("basis_paid")))
        self.lbl_info.setText("\n".join(lines))

    def _explain(self, row, col):
        k = row_key(self.table, row)
        return X.profit_cell(self._p, self.tr, k, col) if (k and col and self._p is not None) else None

    def _explain_info(self):
        return X.profit_info(self._p, self.tr) if self._p is not None else None
