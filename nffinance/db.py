import sqlite3
from datetime import date as _date
from pathlib import Path

from .paths import data_dir

CHANNELS = ["cash", "card", "lieferando", "foodora", "wolt"]


def month_range(year: int, month: int):
    start = _date(year, month, 1)
    end = _date(year + (month == 12), (month % 12) + 1, 1)
    return start.isoformat(), end.isoformat()  # [start, end)


class Database:
    def __init__(self, path=None):
        self.path = Path(path) if path else data_dir() / "finance.db"
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        # 数据库放在 OneDrive 等同步文件夹时，用单文件模式，避免 -wal/-shm 文件同步出错
        self.conn.execute("PRAGMA journal_mode=DELETE")
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS revenue(
                date TEXT PRIMARY KEY,
                cash INTEGER NOT NULL DEFAULT 0,
                card INTEGER NOT NULL DEFAULT 0,
                lieferando INTEGER NOT NULL DEFAULT 0,
                foodora INTEGER NOT NULL DEFAULT 0,
                wolt INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS categories(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS expenses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                category TEXT NOT NULL,
                amount INTEGER NOT NULL,
                note TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_exp_date ON expenses(date);
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS workers(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                hourly INTEGER NOT NULL DEFAULT 0,       -- 时薪（分）
                cap INTEGER NOT NULL DEFAULT 0,          -- 封顶月薪（分），0=不封顶
                salary INTEGER NOT NULL DEFAULT 0,       -- 月薪（分），仅用于自动计算时薪
                method TEXT NOT NULL DEFAULT 'rough',    -- rough | at
                rest_days INTEGER NOT NULL DEFAULT 8,
                daily_hours REAL NOT NULL DEFAULT 8,
                weekly_hours REAL NOT NULL DEFAULT 40,
                ot_mult REAL NOT NULL DEFAULT 1.5,       -- 加班时间折算倍率
                active INTEGER NOT NULL DEFAULT 1        -- 1=在职 0=离职
            );
            CREATE TABLE IF NOT EXISTS work_entries(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                worker_id INTEGER NOT NULL,
                date TEXT NOT NULL,
                start INTEGER NOT NULL,                  -- 距 0:00 的分钟数
                end INTEGER NOT NULL,
                break_min INTEGER NOT NULL DEFAULT 0,
                minutes INTEGER NOT NULL                 -- 实际工作分钟数
            );
            CREATE INDEX IF NOT EXISTS idx_we ON work_entries(worker_id, date);
            CREATE TABLE IF NOT EXISTS payroll_months(
                worker_id INTEGER NOT NULL,
                ym TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'daily',      -- daily=按每日工时 | total=直接输入总工时
                total_minutes INTEGER NOT NULL DEFAULT 0,
                ot_minutes INTEGER NOT NULL DEFAULT 0,   -- 加班时间（分钟，另计）
                transfer INTEGER NOT NULL DEFAULT 0,     -- 转账金额（分）
                cash INTEGER NOT NULL DEFAULT 0,         -- 现金金额（分）
                manual_amount INTEGER NOT NULL DEFAULT 0, -- 直接输入的金额（分）（mode=manual 时，不按公式计算）
                mgmt_fee INTEGER NOT NULL DEFAULT 0,     -- 管理费（分）
                PRIMARY KEY(worker_id, ym)
            );
            CREATE TABLE IF NOT EXISTS bank_imports(
                hash TEXT PRIMARY KEY,                   -- 交易指纹，防止重复导入
                batch TEXT NOT NULL,
                kind TEXT NOT NULL,                      -- expense | revenue
                ref TEXT NOT NULL,                       -- 支出 id 或 营业额渠道
                date TEXT NOT NULL,
                amount INTEGER NOT NULL,
                descr TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS bank_rules(key TEXT PRIMARY KEY, target TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS platform_payouts(      -- 外卖平台实际到账（来自银行流水，不计入营业额）
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL, channel TEXT NOT NULL, amount INTEGER NOT NULL, note TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS platform_statements(   -- 平台账单（PDF）：账单上的到账和抽成为准
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL, doc_key TEXT NOT NULL UNIQUE, doc_no TEXT NOT NULL DEFAULT '',
                inv_date TEXT, p_start TEXT, p_end TEXT,
                sales INTEGER NOT NULL DEFAULT 0,             -- 账单销售额
                fees INTEGER NOT NULL DEFAULT 0,              -- 抽成（含增值税）
                vat INTEGER NOT NULL DEFAULT 0,               -- 其中增值税
                payout INTEGER NOT NULL DEFAULT 0,            -- 实际到账（没有打款 = 0，余额结转）
                arrival_date TEXT, arrival_src TEXT,          -- 到账日期（bank 匹配银行流水 / auto 无打款按账单日 / manual 手动）
                bank_income_id INTEGER,
                file_name TEXT NOT NULL DEFAULT '', vat_estimated INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS cash_moves(            -- 现金存入银行（Eigenerlag），不计入营业额
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL, amount INTEGER NOT NULL, note TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS month_funds(           -- 每月资金设置（期初来源、手动期初、手动期末）
                month TEXT PRIMARY KEY,                       -- YYYY-MM
                mode TEXT NOT NULL DEFAULT 'software',        -- software=按软件记录 / manual=手动输入
                open_cash INTEGER, open_bank INTEGER,
                close_cash INTEGER, close_bank INTEGER,       -- 手动盘点 / 银行实际余额（可空）
                deposit_adj INTEGER NOT NULL DEFAULT 0,       -- 其他现金<->银行调整（存入为正）
                adjust INTEGER NOT NULL DEFAULT 0,            -- 利润分析：扣除的补缴/一次性费用
                adjust_note TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS category_groups(       -- 支出类别 -> 成本分组
                category TEXT PRIMARY KEY, grp TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS overtime(
                worker_id INTEGER NOT NULL,
                ym TEXT NOT NULL,                        -- 'YYYY-MM'
                amount INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(worker_id, ym)
            );
            """
        )
        # 旧版数据库升级：给 workers 补列
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(workers)")}
        if "ot_mult" not in cols:
            self.conn.execute("ALTER TABLE workers ADD COLUMN ot_mult REAL NOT NULL DEFAULT 1.5")
        if "active" not in cols:
            self.conn.execute("ALTER TABLE workers ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
        if "method" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(expenses)")}:
            # 付款方式：cash 现金 / bank 银行。银行导入的支出 = bank，其余（手动录入的）先按 cash，可在支出页修改
            self.conn.execute("ALTER TABLE expenses ADD COLUMN method TEXT")
            self.conn.execute("UPDATE expenses SET method='bank' WHERE id IN "
                              "(SELECT CAST(ref AS INTEGER) FROM bank_imports WHERE kind='expense')")
            self.conn.execute("UPDATE expenses SET method='cash' WHERE method IS NULL")
        if "counted_at" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(month_funds)")}:
            self.conn.execute("ALTER TABLE month_funds ADD COLUMN counted_at TEXT")   # 真实余额的记录日期
        if self.get_setting("preset_cats_v1", "") != "1":   # 预设支出类型：GP / Wolt / Foodora / Lieferando（可在支出页自己选）
            for n in ("GP", "Wolt", "Foodora", "Lieferando"):
                self.add_category(n)
            self.set_setting("preset_cats_v1", "1")
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(platform_payouts)")}
        if "matched_stmt" not in have:
            self.conn.execute("ALTER TABLE platform_payouts ADD COLUMN matched_stmt INTEGER")   # 已被平台账单接管（不重复计入）
        for col in ("period", "period_start", "period_end"):   # period_start/end：这笔到账对应的销售期间
            if col not in have:
                self.conn.execute(f"ALTER TABLE platform_payouts ADD COLUMN {col} TEXT")
        pcols = {r["name"] for r in self.conn.execute("PRAGMA table_info(payroll_months)")}
        if "manual_amount" not in pcols:
            self.conn.execute("ALTER TABLE payroll_months ADD COLUMN manual_amount INTEGER NOT NULL DEFAULT 0")
        if "mgmt_fee" not in pcols:
            self.conn.execute("ALTER TABLE payroll_months ADD COLUMN mgmt_fee INTEGER NOT NULL DEFAULT 0")
        # 每月费率快照：为空表示沿用工人当前的时薪/封顶/倍率；有值表示该月固定按当时的费率计算
        for col, typ in (("hourly", "INTEGER"), ("cap", "INTEGER"), ("ot_mult", "REAL")):
            if col not in pcols:
                self.conn.execute(f"ALTER TABLE payroll_months ADD COLUMN {col} {typ}")
        self.conn.commit()

    # ---- 金额一律以「分」存储（整数），避免浮点误差 ----
    def save_revenue(self, d: str, cents: dict, note: str = ""):
        vals = [int(cents.get(c, 0)) for c in CHANNELS]
        self.conn.execute(
            "INSERT INTO revenue(date,cash,card,lieferando,foodora,wolt,note) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET cash=excluded.cash, card=excluded.card, "
            "lieferando=excluded.lieferando, foodora=excluded.foodora, wolt=excluded.wolt, note=excluded.note",
            [d, *vals, note],
        )
        self.conn.commit()

    def get_revenue(self, d: str):
        return self.conn.execute("SELECT * FROM revenue WHERE date=?", [d]).fetchone()

    def add_revenue_amount(self, d: str, channel: str, cents: int):
        """把金额累加到某天某渠道（cents 可为负，用于撤销）；全部归零且无备注时删除当天记录。"""
        r = self.get_revenue(d)
        vals = {c: (r[c] if r else 0) for c in CHANNELS}
        vals[channel] = max(0, vals[channel] + int(cents))
        note = r["note"] if r else ""
        if not any(vals.values()) and not note:
            self.delete_revenue(d)
        else:
            self.save_revenue(d, vals, note)

    def delete_revenue(self, d: str):
        self.conn.execute("DELETE FROM revenue WHERE date=?", [d])
        self.conn.commit()

    def revenues_in_month(self, y: int, m: int):
        s, e = month_range(y, m)
        return self.conn.execute(
            "SELECT * FROM revenue WHERE date>=? AND date<? ORDER BY date", [s, e]
        ).fetchall()

    # ---- 支出 ----
    def categories(self):
        return [r["name"] for r in self.conn.execute("SELECT name FROM categories ORDER BY name COLLATE NOCASE")]

    def add_category(self, name: str) -> bool:
        name = name.strip()
        if not name:
            return False
        try:
            self.conn.execute("INSERT INTO categories(name) VALUES(?)", [name])
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def remove_category(self, name: str):
        # 只删除类别名；已有支出记录保留原类别文字
        self.conn.execute("DELETE FROM categories WHERE name=?", [name])
        self.conn.commit()

    def add_expense(self, d: str, category: str, cents: int, note: str = "", method: str = "cash"):
        cur = self.conn.execute(
            "INSERT INTO expenses(date,category,amount,note,method) VALUES(?,?,?,?,?)",
            [d, category, int(cents), note, "bank" if method == "bank" else "cash"]
        )
        self.conn.commit()
        return cur.lastrowid

    def update_expense(self, exp_id: int, d: str, category: str, cents: int, note: str = "", method=None):
        self.conn.execute(
            "UPDATE expenses SET date=?, category=?, amount=?, note=? WHERE id=?",
            [d, category, int(cents), note, exp_id],
        )
        if method in ("cash", "bank"):
            self.conn.execute("UPDATE expenses SET method=? WHERE id=?", [method, exp_id])
        self.conn.commit()

    def delete_expense(self, exp_id: int):
        self.conn.execute("DELETE FROM expenses WHERE id=?", [exp_id])
        self.conn.commit()

    def expenses_in_month(self, y: int, m: int):
        s, e = month_range(y, m)
        return self.conn.execute(
            "SELECT * FROM expenses WHERE date>=? AND date<? ORDER BY date, id", [s, e]
        ).fetchall()

    def expenses_between(self, d1: str, d2: str):
        """d1 到 d2（含两端，ISO 日期）之间的支出。"""
        return self.conn.execute(
            "SELECT * FROM expenses WHERE date>=? AND date<=? ORDER BY date, id", [d1, d2]
        ).fetchall()

    def expenses_all(self):
        return self.conn.execute("SELECT * FROM expenses ORDER BY date, id").fetchall()

    def delete_expenses(self, ids):
        """批量删除（一次事务）。返回删除条数。"""
        ids = [int(i) for i in ids]
        self.conn.executemany("DELETE FROM expenses WHERE id=?", [(i,) for i in ids])
        # 单独撤销：来自银行导入的记录同时去掉「已导入」标记，之后可以再次导入
        self.conn.executemany("DELETE FROM bank_imports WHERE kind='expense' AND CAST(ref AS INTEGER)=?", [(i,) for i in ids])
        self.conn.commit()
        return len(ids)

    def expenses_on(self, d: str):
        return self.conn.execute("SELECT * FROM expenses WHERE date=? ORDER BY id", [d]).fetchall()

    # ---- 工资结算 ----
    def workers(self):
        return self.conn.execute("SELECT * FROM workers ORDER BY active DESC, name COLLATE NOCASE").fetchall()

    def get_worker(self, wid: int):
        return self.conn.execute("SELECT * FROM workers WHERE id=?", [wid]).fetchone()

    def save_worker(self, w: dict, wid=None, rate_from=None):
        """新增（wid=None）或更新；姓名重复返回 None，否则返回 id。

        更新时若时薪/封顶/倍率有变化，新费率从 rate_from（'YYYY-MM'，默认当月）起生效；
        之前已有数据的月份保持按旧费率计算。"""
        vals = [w["name"].strip(), int(w["hourly"]), int(w["cap"]), int(w["salary"]), w["method"],
                int(w["rest_days"]), float(w["daily_hours"]), float(w["weekly_hours"]),
                float(w.get("ot_mult", 1.5)), int(w.get("active", 1))]
        if not vals[0]:
            return None
        try:
            if wid is None:
                cur = self.conn.execute(
                    "INSERT INTO workers(name,hourly,cap,salary,method,rest_days,daily_hours,weekly_hours,"
                    "ot_mult,active) VALUES(?,?,?,?,?,?,?,?,?,?)", vals)
                wid = cur.lastrowid
            else:
                old = self.get_worker(wid)
                self.conn.execute(
                    "UPDATE workers SET name=?,hourly=?,cap=?,salary=?,method=?,rest_days=?,daily_hours=?,"
                    "weekly_hours=?,ot_mult=?,active=? WHERE id=?", vals + [wid])
                if old and (int(old["hourly"]), int(old["cap"]), float(old["ot_mult"])) != (vals[1], vals[2], vals[8]):
                    self.rates_effective_from(
                        wid, {"hourly": old["hourly"], "cap": old["cap"], "ot_mult": old["ot_mult"]},
                        rate_from or _date.today().strftime("%Y-%m"))
            self.conn.commit()
            return wid
        except sqlite3.IntegrityError:
            return None

    def rates_effective_from(self, wid: int, old: dict, from_ym: str):
        """费率变更后整理各月快照：from_ym 之前已有数据的月份固定为旧费率（已有快照的不动），
        from_ym 及之后的月份清除快照，改用工人当前费率。不提交，由调用方提交。"""
        for ym in self.months_with_data(wid):
            if ym < from_ym:
                self.conn.execute("INSERT OR IGNORE INTO payroll_months(worker_id,ym) VALUES(?,?)", [wid, ym])
                self.conn.execute(
                    "UPDATE payroll_months SET hourly=?, cap=?, ot_mult=? WHERE worker_id=? AND ym=? AND hourly IS NULL",
                    [int(old["hourly"]), int(old["cap"]), float(old["ot_mult"]), wid, ym])
            else:
                self.conn.execute(
                    "UPDATE payroll_months SET hourly=NULL, cap=NULL, ot_mult=NULL WHERE worker_id=? AND ym=?",
                    [wid, ym])

    def month_rates(self, wid: int, y: int, m: int):
        """该月固定的费率 {'hourly','cap','ot_mult'}；没有快照（沿用当前费率）返回 None。"""
        r = self.conn.execute("SELECT hourly, cap, ot_mult FROM payroll_months WHERE worker_id=? AND ym=?",
                              [wid, f"{y}-{m:02d}"]).fetchone()
        if r and r["hourly"] is not None:
            return {"hourly": r["hourly"], "cap": r["cap"], "ot_mult": r["ot_mult"]}
        return None

    def delete_worker(self, wid: int):
        self.conn.execute("DELETE FROM work_entries WHERE worker_id=?", [wid])
        self.conn.execute("DELETE FROM overtime WHERE worker_id=?", [wid])
        self.conn.execute("DELETE FROM payroll_months WHERE worker_id=?", [wid])
        self.conn.execute("DELETE FROM workers WHERE id=?", [wid])
        self.conn.commit()

    def add_entry(self, wid, d, start, end, break_min, minutes):
        self.conn.execute(
            "INSERT INTO work_entries(worker_id,date,start,end,break_min,minutes) VALUES(?,?,?,?,?,?)",
            [wid, d, start, end, break_min, minutes])
        self.conn.commit()

    def update_entry(self, eid, d, start, end, break_min, minutes):
        self.conn.execute(
            "UPDATE work_entries SET date=?,start=?,end=?,break_min=?,minutes=? WHERE id=?",
            [d, start, end, break_min, minutes, eid])
        self.conn.commit()

    def delete_entry(self, eid):
        self.conn.execute("DELETE FROM work_entries WHERE id=?", [eid])
        self.conn.commit()

    def entries(self, wid, y, m):
        s, e = month_range(y, m)
        return self.conn.execute(
            "SELECT * FROM work_entries WHERE worker_id=? AND date>=? AND date<? ORDER BY date, start, id",
            [wid, s, e]).fetchall()

    def get_overtime(self, wid, y, m) -> int:
        r = self.conn.execute("SELECT amount FROM overtime WHERE worker_id=? AND ym=?",
                              [wid, f"{y}-{m:02d}"]).fetchone()
        return r["amount"] if r else 0

    def set_overtime(self, wid, y, m, cents: int):
        self.conn.execute(
            "INSERT INTO overtime(worker_id,ym,amount) VALUES(?,?,?) "
            "ON CONFLICT(worker_id,ym) DO UPDATE SET amount=excluded.amount",
            [wid, f"{y}-{m:02d}", int(cents)])
        self.conn.commit()

    _MONTH_KEYS = ("mode", "total_minutes", "ot_minutes", "transfer", "cash", "manual_amount", "mgmt_fee")

    def get_month(self, wid, y, m) -> dict:
        r = self.conn.execute("SELECT * FROM payroll_months WHERE worker_id=? AND ym=?",
                              [wid, f"{y}-{m:02d}"]).fetchone()
        if r:
            return {k: r[k] for k in self._MONTH_KEYS}
        return {"mode": "daily", "total_minutes": 0, "ot_minutes": 0, "transfer": 0, "cash": 0,
                "manual_amount": 0, "mgmt_fee": 0}

    def set_month(self, wid, y, m, **fields):
        cur = self.get_month(wid, y, m)
        cur.update(fields)
        self.conn.execute(
            "INSERT INTO payroll_months(worker_id,ym,mode,total_minutes,ot_minutes,transfer,cash,manual_amount,mgmt_fee) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(worker_id,ym) DO UPDATE SET mode=excluded.mode, "
            "total_minutes=excluded.total_minutes, ot_minutes=excluded.ot_minutes, transfer=excluded.transfer, "
            "cash=excluded.cash, manual_amount=excluded.manual_amount, mgmt_fee=excluded.mgmt_fee",
            [wid, f"{y}-{m:02d}", cur["mode"], int(cur["total_minutes"]), int(cur["ot_minutes"]),
             int(cur["transfer"]), int(cur["cash"]), int(cur["manual_amount"]), int(cur["mgmt_fee"])])
        self.conn.commit()

    def months_with_data(self, wid) -> list:
        rows = self.conn.execute(
            "SELECT substr(date,1,7) ym FROM work_entries WHERE worker_id=? UNION "
            "SELECT ym FROM payroll_months WHERE worker_id=? UNION SELECT ym FROM overtime WHERE worker_id=?",
            [wid, wid, wid]).fetchall()
        return sorted(r["ym"] for r in rows)

    # ---- 全年统计 ----
    def revenue_by_month(self, y: int) -> dict:
        rows = self.conn.execute(
            "SELECT substr(date,6,2) m, SUM(cash+card+lieferando+foodora+wolt) t FROM revenue "
            "WHERE date>=? AND date<? GROUP BY m", [f"{y}-01-01", f"{y + 1}-01-01"]).fetchall()
        return {int(r["m"]): r["t"] or 0 for r in rows}

    def expense_by_month(self, y: int) -> dict:
        rows = self.conn.execute(
            "SELECT substr(date,6,2) m, SUM(amount) t FROM expenses WHERE date>=? AND date<? GROUP BY m",
            [f"{y}-01-01", f"{y + 1}-01-01"]).fetchall()
        return {int(r["m"]): r["t"] or 0 for r in rows}

    def revenue_channel_totals(self, y: int) -> dict:
        r = self.conn.execute(
            "SELECT " + ",".join(f"COALESCE(SUM({c}),0) {c}" for c in CHANNELS) + " FROM revenue WHERE date>=? AND date<?",
            [f"{y}-01-01", f"{y + 1}-01-01"]).fetchone()
        return {c: r[c] for c in CHANNELS}

    def expense_category_totals(self, y: int) -> dict:
        rows = self.conn.execute(
            "SELECT category, SUM(amount) t FROM expenses WHERE date>=? AND date<? GROUP BY category ORDER BY category",
            [f"{y}-01-01", f"{y + 1}-01-01"]).fetchall()
        return {r["category"]: r["t"] for r in rows}

    # ---- 银行流水导入 ----
    def imported_hashes(self) -> set:
        return {r["hash"] for r in self.conn.execute("SELECT hash FROM bank_imports")}

    def record_import(self, h, batch, kind, ref, d, amount, descr):
        self.conn.execute("INSERT OR IGNORE INTO bank_imports(hash,batch,kind,ref,date,amount,descr) VALUES(?,?,?,?,?,?,?)",
                          [h, batch, kind, str(ref), d, int(amount), descr[:300]])

    # ---- 平台到账 / 现金存入 ----
    def add_platform_payout(self, d, channel, cents, note="", period=None, start=None, end=None):
        """银行收入（GP / Wolt / Foodora / Lieferando / 其他）。start/end = 这笔到账对应的销售期间（ISO 日期）。"""
        cur = self.conn.execute(
            "INSERT INTO platform_payouts(date,channel,amount,note,period,period_start,period_end) VALUES(?,?,?,?,?,?,?)",
            [d, channel, int(cents), note[:200], period, start, end])
        return cur.lastrowid

    def bank_incomes_in_month(self, y: int, m: int):
        s, e = month_range(y, m)
        return self.conn.execute("SELECT * FROM platform_payouts WHERE date>=? AND date<? ORDER BY date, id", [s, e]).fetchall()

    # ---- 平台账单（PDF）----
    def add_statement(self, r: dict, file_name: str = ""):
        """新增一张账单；已存在（同平台同期间同金额）返回 None。"""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO platform_statements(platform,doc_key,doc_no,inv_date,p_start,p_end,sales,fees,vat,payout,file_name,vat_estimated)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [r["platform"], r["key"], r.get("doc_no", ""), r["inv_date"], r["start"], r["end"], r["sales"], r["fees"], r["vat"],
             r["payout"], file_name[:200], 1 if r.get("vat_estimated") else 0])
        return cur.lastrowid if cur.rowcount else None

    def statements(self):
        return self.conn.execute("SELECT * FROM platform_statements ORDER BY p_start, platform, id").fetchall()

    def statements_arriving_in_month(self, y: int, m: int):
        s, e = month_range(y, m)
        return self.conn.execute("SELECT * FROM platform_statements WHERE arrival_date>=? AND arrival_date<?", [s, e]).fetchall()

    def statements_pending(self):
        return self.conn.execute("SELECT * FROM platform_statements WHERE arrival_date IS NULL").fetchall()

    def delete_statements(self, ids):
        ids = [int(i) for i in ids]
        self.conn.executemany("UPDATE platform_payouts SET matched_stmt=NULL WHERE matched_stmt=?", [(i,) for i in ids])
        self.conn.executemany("DELETE FROM platform_statements WHERE id=?", [(i,) for i in ids])
        self.conn.commit()
        return len(ids)

    def set_statement_arrival(self, sid: int, d_iso):
        """手动设置到账日期（d_iso=None 清除，回到待匹配）。手动设置会解除和银行流水的匹配。"""
        self.conn.execute("UPDATE platform_payouts SET matched_stmt=NULL WHERE matched_stmt=?", [sid])
        self.conn.execute("UPDATE platform_statements SET arrival_date=?, arrival_src=?, bank_income_id=NULL WHERE id=?",
                          [d_iso, "manual" if d_iso else None, sid])
        if not d_iso:
            self.match_statements()
        self.conn.commit()

    def match_statements(self) -> int:
        """账单 ↔ 银行流水：账单打款金额 = 银行收入里同平台同金额的一笔（账单日后 25 天内）→ 到账日期取银行入账日。
        没有打款的账单（余额结转）按账单日记。手动设置过日期的不动。返回新匹配的数量。"""
        from datetime import date as _d, timedelta as _td
        n = 0
        for st in self.conn.execute("SELECT * FROM platform_statements WHERE arrival_src IS NULL OR arrival_src='auto'").fetchall():
            if st["payout"] <= 0:
                self.conn.execute("UPDATE platform_statements SET arrival_date=?, arrival_src='auto' WHERE id=?", [st["inv_date"], st["id"]])
                continue
            base = _d.fromisoformat(st["inv_date"])
            row = self.conn.execute(
                "SELECT id, date FROM platform_payouts WHERE channel=? AND amount=? AND matched_stmt IS NULL AND date>=? AND date<=? ORDER BY date LIMIT 1",
                [st["platform"], st["payout"], (base - _td(days=3)).isoformat(), (base + _td(days=25)).isoformat()]).fetchone()
            if row:
                self.conn.execute("UPDATE platform_payouts SET matched_stmt=? WHERE id=?", [st["id"], row["id"]])
                self.conn.execute("UPDATE platform_statements SET arrival_date=?, arrival_src='bank', bank_income_id=? WHERE id=?",
                                  [row["date"], row["id"], st["id"]])
                n += 1
        self.conn.commit()
        return n

    def delete_bank_incomes(self, ids):
        ids = [int(i) for i in ids]
        self.conn.executemany("UPDATE platform_statements SET arrival_date=NULL, arrival_src=NULL, bank_income_id=NULL WHERE bank_income_id=?",
                              [(i,) for i in ids])
        self.conn.executemany("DELETE FROM platform_payouts WHERE id=?", [(i,) for i in ids])
        self.conn.executemany("DELETE FROM bank_imports WHERE kind='platform' AND CAST(ref AS INTEGER)=?", [(i,) for i in ids])
        self.conn.commit()
        return len(ids)

    def cash_moves_in_month(self, y: int, m: int):
        s, e = month_range(y, m)
        return self.conn.execute("SELECT * FROM cash_moves WHERE date>=? AND date<? ORDER BY date, id", [s, e]).fetchall()

    def delete_cash_moves(self, ids):
        ids = [int(i) for i in ids]
        self.conn.executemany("DELETE FROM cash_moves WHERE id=?", [(i,) for i in ids])
        self.conn.executemany("DELETE FROM bank_imports WHERE kind='deposit' AND CAST(ref AS INTEGER)=?", [(i,) for i in ids])
        self.conn.commit()
        return len(ids)

    def revenue_channel_between(self, channel: str, d1: str, d2: str) -> int:
        """d1～d2（含）已录入的某渠道营业额合计（分）。"""
        if channel not in CHANNELS:
            return 0
        return self.conn.execute(f"SELECT COALESCE(SUM({channel}),0) t FROM revenue WHERE date>=? AND date<=?", [d1, d2]).fetchone()["t"]

    def income_period_ends(self, channel: str) -> list:
        from datetime import date as _d
        return [_d.fromisoformat(r["period_end"]) for r in self.conn.execute(
            "SELECT period_end FROM platform_payouts WHERE channel=? AND period_end IS NOT NULL", [channel])]

    def platform_payout_totals(self, y: int, m: int, by: str = "period") -> dict:
        """银行实际到账合计。by='period'：按销售归属月份（真实营业额现金流）；by='date'：按银行到账日期（资金余额）。"""
        if by == "date":
            s, e = month_range(y, m)
            rows = self.conn.execute(
                "SELECT channel, SUM(amount) t FROM platform_payouts WHERE date>=? AND date<? GROUP BY channel", [s, e])
        else:
            rows = self.conn.execute(
                "SELECT channel, SUM(amount) t FROM platform_payouts WHERE COALESCE(period, substr(date,1,7))=? GROUP BY channel",
                [f"{y}-{m:02d}"])
        return {r["channel"]: r["t"] for r in rows}

    def add_cash_move(self, d, cents, note=""):
        cur = self.conn.execute("INSERT INTO cash_moves(date,amount,note) VALUES(?,?,?)", [d, int(cents), note[:200]])
        return cur.lastrowid

    def cash_moves_total(self, y: int, m: int) -> int:
        s, e = month_range(y, m)
        return self.conn.execute("SELECT COALESCE(SUM(amount),0) t FROM cash_moves WHERE date>=? AND date<?", [s, e]).fetchone()["t"]

    # ---- 每月资金设置 ----
    def get_funds(self, key: str):
        return self.conn.execute("SELECT * FROM month_funds WHERE month=?", [key]).fetchone()

    def save_funds(self, key: str, **kw):
        """kw 里给什么就更新什么（值可为 None = 清空）。"""
        if self.get_funds(key) is None:
            self.conn.execute("INSERT INTO month_funds(month) VALUES(?)", [key])
        for k, v in kw.items():
            if k not in ("mode", "open_cash", "open_bank", "close_cash", "close_bank", "deposit_adj", "adjust", "adjust_note", "counted_at"):
                raise KeyError(k)
            self.conn.execute(f"UPDATE month_funds SET {k}=? WHERE month=?", [v, key])
        self.conn.commit()

    # ---- 类别分组 ----
    def category_groups(self) -> dict:
        return {r["category"]: r["grp"] for r in self.conn.execute("SELECT * FROM category_groups")}

    def set_category_group(self, category: str, grp: str):
        self.conn.execute("INSERT INTO category_groups(category,grp) VALUES(?,?) ON CONFLICT(category) DO UPDATE SET grp=excluded.grp", [category, grp])
        self.conn.commit()

    def get_rule(self, key: str):
        r = self.conn.execute("SELECT target FROM bank_rules WHERE key=?", [key]).fetchone()
        return r["target"] if r else None

    def set_rule(self, key: str, target: str):
        if key:
            self.conn.execute("INSERT INTO bank_rules(key,target) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET target=excluded.target",
                              [key, target])

    def last_batch(self):
        r = self.conn.execute("SELECT batch, COUNT(*) n FROM bank_imports GROUP BY batch ORDER BY batch DESC LIMIT 1").fetchone()
        return (r["batch"], r["n"]) if r else (None, 0)

    def undo_batch(self, batch: str):
        """撤销一批导入：删除导入的支出，从营业额渠道里减回金额。返回 (支出条数, 收入条数)。"""
        n_exp = n_rev = 0
        for r in self.conn.execute("SELECT * FROM bank_imports WHERE batch=?", [batch]).fetchall():
            if r["kind"] == "expense":
                self.conn.execute("DELETE FROM expenses WHERE id=?", [int(r["ref"])])
                n_exp += 1
            elif r["kind"] == "platform":
                self.conn.execute("UPDATE platform_statements SET arrival_date=NULL, arrival_src=NULL, bank_income_id=NULL WHERE bank_income_id=?", [int(r["ref"])])
                self.conn.execute("DELETE FROM platform_payouts WHERE id=?", [int(r["ref"])])
                n_rev += 1
            elif r["kind"] == "deposit":
                self.conn.execute("DELETE FROM cash_moves WHERE id=?", [int(r["ref"])])
                n_rev += 1
            else:
                self.add_revenue_amount(r["date"], r["ref"], -r["amount"])
                n_rev += 1
        self.conn.execute("DELETE FROM bank_imports WHERE batch=?", [batch])
        self.conn.commit()
        return n_exp, n_rev

    # ---- 设置 / 备份 ----
    def get_setting(self, key, default=None):
        r = self.conn.execute("SELECT value FROM settings WHERE key=?", [key]).fetchone()
        return r["value"] if r else default

    def set_setting(self, key, value):
        self.conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            [key, str(value)],
        )
        self.conn.commit()

    def close(self):
        try:
            self.conn.commit()
            self.conn.close()
        except Exception:
            pass

    def backup_to(self, dest: str):
        out = sqlite3.connect(dest)
        with out:
            self.conn.backup(out)
        out.close()
