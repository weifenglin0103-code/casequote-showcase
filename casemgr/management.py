"""經營與團隊管理：業績達標、獲利、有效報價、預估成交、決策清單、風險訊號、團隊比較與收款。

定義（每個數字都附在畫面上）：
- 成交：期間內推進到「簽約」的案件，依簽約日歸月；金額取最新已核准／已寄出報價。
- 達成率：成交金額（含稅）÷ 同期間目標；沒有設定目標就不計算。
- 預估毛利：未稅報價 − 成本 − 管理費；整體毛利率＝總毛利 ÷ 未稅總額。沒有系統報價（只有歷史報價）的案件成本未知，列為資料不全。
- 有效報價：每案只取最新一版、已寄出、未過效期、案件仍進行中的正式報價。
- 預估成交：有效報價或最新核准報價 × 成交機率（規則估算），另列沒有報價、無法估算的案件。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Optional

from .cases import CaseError, LOST, STAGES
from .dashboards import case_amount, won_on
from .workdays import is_workday

WON = STAGES[-1]
ACTIVE = tuple(s for s in STAGES if s != WON)
MANAGER_ROLES = ("業務主管", "總經理")


# ---------- 期間 ----------
def month_range(d: date) -> tuple[date, date]:
    start = d.replace(day=1)
    nxt = (start + timedelta(days=32)).replace(day=1)
    return start, nxt - timedelta(days=1)


def prev_month_same(d: date) -> tuple[date, date]:
    """上月同期：上個月 1 日到上個月同一天（月底不足就到月底）。"""
    first = d.replace(day=1)
    pm_end_full = first - timedelta(days=1)
    pm_start = pm_end_full.replace(day=1)
    return pm_start, min(pm_end_full, pm_start.replace(day=min(d.day, pm_end_full.day)))


def remaining_workdays(cfg, d: date) -> int:
    _, end = month_range(d)
    hol = cfg.common.holidays
    return sum(1 for i in range((end - d).days) if is_workday(d + timedelta(days=i + 1), hol))


# ---------- 目標 ----------
def set_target(conn, tenant_id: int, month: str, amount: int, actor: str, role: str, owner: str = "") -> None:
    if role not in MANAGER_ROLES:
        raise CaseError("只有業務主管或總經理可以設定目標")
    if amount < 0:
        raise CaseError("目標金額不可為負數")
    date.fromisoformat(month + "-01")
    conn.execute("INSERT INTO sales_targets (tenant_id, month, owner, amount, set_by) VALUES (?,?,?,?,?)"
                 " ON CONFLICT(tenant_id, month, owner) DO UPDATE SET amount=excluded.amount, set_by=excluded.set_by",
                 (tenant_id, month, owner, int(amount), actor))
    conn.commit()


def target(conn, tenant_id: int, month: str, owner: str = "") -> Optional[int]:
    r = conn.execute("SELECT amount FROM sales_targets WHERE tenant_id=? AND month=? AND owner=?",
                     (tenant_id, month, owner)).fetchone()
    return int(r["amount"]) if r else None


# ---------- 報價與獲利 ----------
def latest_quote(conn, case_id: int, statuses=("已核准", "已寄出")):
    return conn.execute(f"SELECT * FROM quotes WHERE case_id=? AND status IN ({','.join('?' * len(statuses))})"
                        " ORDER BY version DESC LIMIT 1", (case_id, *statuses)).fetchone()


def profit_of(conn, case_id: int) -> dict:
    q = latest_quote(conn, case_id)
    if q is None:
        amt = case_amount(conn, case_id)
        return {"未稅": None, "含稅": amt, "成本": None, "毛利": None, "毛利率": None,
                "資料": "沒有系統報價，成本未知" if amt else "沒有報價"}
    base = int(q["cost"]) + int(q["mgmt_fee"])
    price = int(q["price_ex_tax"])
    return {"未稅": price, "含稅": int(q["total_incl_tax"]), "成本": base, "毛利": price - base,
            "毛利率": round((price - base) / price * 100, 1) if price else None,
            "資料": "完整" if int(q["cost"]) > 0 else "成本未填"}


def won_cases(conn, tenant_id: int, start: date, end: date, owner: Optional[str] = None) -> list[dict]:
    sql = "SELECT * FROM cases WHERE tenant_id=? AND stage=?" + (" AND owner=?" if owner else "")
    out = []
    for c in conn.execute(sql, (tenant_id, WON, owner) if owner else (tenant_id, WON)):
        on = won_on(conn, c["id"])
        if not on or not (start.isoformat() <= on <= end.isoformat()):
            continue
        p = profit_of(conn, c["id"])
        first = c["first_contact_on"]
        out.append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "負責": c["owner"] or "",
                    "簽約日": on, "含稅": p["含稅"], "未稅": p["未稅"], "毛利": p["毛利"], "毛利率": p["毛利率"],
                    "資料": p["資料"],
                    "成交天數": (date.fromisoformat(on) - date.fromisoformat(first[:10])).days if first else None})
    return sorted(out, key=lambda r: r["簽約日"])


def effective_quotes(conn, cfg, tenant_id: int, as_of: date, owner: Optional[str] = None) -> list[dict]:
    from .quotes import quote_valid_until
    tenant = conn.execute("SELECT industry FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    sql = "SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(ACTIVE))
    args = [tenant_id, *ACTIVE]
    if owner:
        sql += " AND owner=?"
        args.append(owner)
    out = []
    for c in conn.execute(sql, args):
        q = conn.execute("SELECT * FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                         (c["id"],)).fetchone()
        if q is None or q["status"] != "已寄出" or q["customer_decision"] in ("客戶要求改價", "客戶婉拒"):
            continue
        until = quote_valid_until(cfg, tenant["industry"], q)
        if until < as_of:
            continue
        out.append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "版本": f"v{q['version']}",
                    "含稅": int(q["total_incl_tax"]), "效期": until.isoformat(), "負責": c["owner"] or ""})
    return out


def expected_won(conn, cfg, tenant_id: int, as_of: date, owner: Optional[str] = None) -> dict:
    from .deal_score import score_case
    from .report import todo_items
    todos = todo_items(conn, cfg, tenant_id, as_of)
    sql = "SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(ACTIVE))
    args = [tenant_id, *ACTIVE]
    if owner:
        sql += " AND owner=?"
        args.append(owner)
    rows, unknown = [], []
    for c in conn.execute(sql, args):
        amt = case_amount(conn, c["id"])
        if not amt:
            unknown.append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "階段": c["stage"],
                            "原因": "尚無報價，無法估算"})
            continue
        sc = score_case(conn, cfg, tenant_id, c["id"], as_of, todos)
        rows.append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "階段": c["stage"],
                     "含稅": amt, "成交機率": sc["score"], "預估": round(amt * sc["score"] / 100),
                     "依據": "；".join(sc["factors"])})
    return {"合計": sum(r["預估"] for r in rows), "明細": sorted(rows, key=lambda r: -r["預估"]), "無法估算": unknown,
            "規則": "金額 × 成交機率（規則估算，非統計預測）；資料日期 " + as_of.isoformat()}


def overview(conn, cfg, tenant_id: int, as_of: date, owner: Optional[str] = None) -> dict:
    start, _ = month_range(as_of)
    won = won_cases(conn, tenant_id, start, as_of, owner)
    ps, pe = prev_month_same(as_of)
    prev = won_cases(conn, tenant_id, ps, pe, owner)
    ly = won_cases(conn, tenant_id, start.replace(year=start.year - 1), as_of.replace(year=as_of.year - 1), owner)
    amount = sum(w["含稅"] for w in won)
    tgt = target(conn, tenant_id, as_of.strftime("%Y-%m"), owner or "")
    profit = [w for w in won if w["毛利"] is not None]
    ex = sum(w["未稅"] for w in profit)
    gp = sum(w["毛利"] for w in profit)
    total_cases = conn.execute("SELECT COUNT(*) FROM cases WHERE tenant_id=?" + (" AND owner=?" if owner else ""),
                               (tenant_id, owner) if owner else (tenant_id,)).fetchone()[0]
    eff = effective_quotes(conn, cfg, tenant_id, as_of, owner)
    exp = expected_won(conn, cfg, tenant_id, as_of, owner)
    if won:
        zero_note = ""
    elif total_cases == 0:
        zero_note = "沒有任何案件資料（資料缺漏，不是零成交）"
    else:
        zero_note = f"期間內沒有案件推進到簽約（共 {total_cases} 件案件資料，屬於零成交，不是資料缺漏）"
    return {
        "期間": f"本月（{start} ～ {as_of}）", "範圍": f"{owner} 負責的案件" if owner else "全公司",
        "成交件數": len(won), "成交金額": amount, "成交明細": won, "零成交說明": zero_note,
        "目標": tgt, "達成率": round(amount / tgt * 100, 1) if tgt else None,
        "目標差額": (tgt - amount) if tgt else None, "剩餘工作日": remaining_workdays(cfg, as_of),
        "上月同期": sum(w["含稅"] for w in prev), "上月同期期間": f"{ps} ～ {pe}",
        "去年同期": sum(w["含稅"] for w in ly),
        "毛利": gp, "毛利率": round(gp / ex * 100, 1) if ex else None,
        "毛利資料不全": [w for w in won if w["資料"] != "完整"],
        "有效報價": eff, "有效報價金額": sum(e["含稅"] for e in eff),
        "預估成交": exp,
    }


# ---------- 風險訊號與決策清單 ----------
def risk_signals(conn, cfg, tenant_id: int, as_of: date, big_amount: int = 1_000_000) -> list[dict]:
    from .quotes import quote_valid_until
    from .supervision import flags
    from .todo_rules import last_activity
    out = []
    fl = flags(conn, tenant_id)
    tenant = conn.execute("SELECT industry FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(ACTIVE)),
                          (tenant_id, *ACTIVE)):
        amt = case_amount(conn, c["id"])
        base = {"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "負責": c["owner"] or "未分派",
                "金額": amt}
        if fl.get(c["id"], {}).get("high_risk"):
            out.append({**base, "訊號": "高風險標記", "嚴重度": 3, "原因": fl[c["id"]].get("reason") or "",
                        "建議": "確認處理進度並指定期限"})
        last = last_activity(conn, c, as_of)
        if last and (as_of - last).days >= 14:
            out.append({**base, "訊號": "案件停滯", "嚴重度": 2, "原因": f"{(as_of - last).days} 天沒有更新（最後 {last}）",
                        "建議": "查看停滯原因，指定下次跟進日"})
        q = latest_quote(conn, c["id"], ("已寄出",))
        if q is not None and int(q["total_incl_tax"]) >= big_amount and not q["customer_decision"]:
            until = quote_valid_until(cfg, tenant["industry"], q)
            if 0 <= (until - as_of).days <= 7:
                out.append({**base, "訊號": "大額報價即將失效", "嚴重度": 3, "原因": f"v{q['version']} 於 {until} 到期",
                            "建議": "請業務聯絡客戶確認意願或續報", "期限": until.isoformat()})
        if c["important"]:
            lc = conn.execute("SELECT MAX(contacted_at) FROM contact_logs WHERE case_id=?", (c["id"],)).fetchone()[0]
            if not lc or (as_of - date.fromisoformat(lc[:10])).days >= 14:
                out.append({**base, "訊號": "重要客戶久未聯絡", "嚴重度": 2, "原因": f"最後聯絡 {lc[:10] if lc else '無紀錄'}",
                            "建議": "指定關係維護計畫"})
        if not c["owner"] or c["needs_review"]:
            out.append({**base, "訊號": "未分派" if not c["owner"] else "負責人待核對", "嚴重度": 2,
                        "原因": c["review_note"] or "沒有正式負責人", "建議": "指定正式負責人與核對期限",
                        "期限": c["verify_due"] or ""})
        draft = conn.execute("SELECT cost FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                             (c["id"],)).fetchone()
        if draft is not None and int(draft["cost"]) <= 0:
            out.append({**base, "訊號": "成本缺漏", "嚴重度": 1, "原因": "報價成本為 0", "建議": "補齊成本再送審"})
    # 營收集中：近 12 個月成交金額單一客戶超過一半
    won = won_cases(conn, tenant_id, as_of - timedelta(days=365), as_of)
    tot = sum(w["含稅"] for w in won)
    if tot:
        by: dict[str, int] = {}
        for w in won:
            by[w["客戶"]] = by.get(w["客戶"], 0) + w["含稅"]
        top, v = max(by.items(), key=lambda kv: kv[1])
        if v / tot > 0.5:
            out.append({"case_id": None, "案號": "", "客戶": top, "負責": "", "金額": v, "訊號": "營收集中", "嚴重度": 2,
                        "原因": f"近 12 個月成交 {v / tot:.0%} 來自同一客戶", "建議": "規劃分散客戶來源"})
    # 業績落後：本月已過天數比例 > 達成率
    start, end = month_range(as_of)
    tgt = target(conn, tenant_id, as_of.strftime("%Y-%m"))
    if tgt:
        done = sum(w["含稅"] for w in won_cases(conn, tenant_id, start, as_of))
        elapsed = (as_of - start).days + 1
        if done / tgt < elapsed / ((end - start).days + 1) - 0.1:
            out.append({"case_id": None, "案號": "", "客戶": "團隊", "負責": "", "金額": tgt - done, "訊號": "業績進度落後",
                        "嚴重度": 3, "原因": f"達成 {done / tgt:.0%}，月份已過 {elapsed / ((end - start).days + 1):.0%}",
                        "建議": "檢視預估成交與待推進案件"})
    return sorted(out, key=lambda r: (-r["嚴重度"], -(r["金額"] or 0)))


def decision_list(conn, cfg, tenant_id: int, me: dict, as_of: date) -> list[dict]:
    """需要主管或總經理決策的事項：待我核准、逾期升級的風險、高風險與重要客戶異常；依嚴重度、金額、期限排序。"""
    from . import assignments as AS
    from .quotes import pending_for
    out = []
    for q in pending_for(conn, tenant_id, me["name"]):
        c = conn.execute("SELECT * FROM cases WHERE id=?", (q["case_id"],)).fetchone()
        reasons = [r["說明"] for r in json.loads(q["approval_reasons"] or "[]") if r.get("層級") != "業務主管"]
        out.append({"case_id": c["id"], "類型": "待我核准", "案號": c["case_no"], "客戶": c["company_name"],
                    "原因": "；".join(reasons) or f"報價 v{q['version']} 待核准", "金額": int(q["total_incl_tax"]),
                    "期限": "", "負責主管": me["name"], "建議行動": "審核報價", "處理頁": "核准與寄送", "嚴重度": 3})
    if me["role"] == "總經理":
        for a in AS.escalated(conn, tenant_id, as_of):
            out.append({"case_id": a["case_id"], "類型": "風險逾期升級", "案號": a["case_no"] or "", "客戶": a["company_name"] or "",
                        "原因": f"{a['title']}（{a['owner']}，逾期 {a['逾期天數']} 天）", "金額": a["impact"] or 0,
                        "期限": a["due_on"], "負責主管": a["created_by"], "建議行動": "確認處理方式或改派",
                        "處理頁": "案件頁", "嚴重度": 4})
    mgr = conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務主管' AND active=1 ORDER BY id LIMIT 1",
                       (tenant_id,)).fetchone()
    mgr = mgr["name"] if mgr else "業務主管"
    sup = {r["id"]: r["supervisor"] or mgr for r in conn.execute("SELECT id, supervisor FROM cases WHERE tenant_id=?",
                                                                 (tenant_id,))}
    # 逾期的查核（可疑來信）與逾期的人工核對：主管要先處理
    from .dashboards import _todos
    for t in _todos(conn, cfg, tenant_id, as_of):
        if t["分類"] == "逾期" and t["事件"] in ("可疑來信", "人工核對"):
            out.append({"case_id": t["case_id"], "類型": "查核逾期" if t["事件"] == "可疑來信" else "核對逾期",
                        "案號": t["案號"], "客戶": t["客戶"], "原因": f"{t['原因']}（{t['責任人']}，逾期 {t['逾期天數']} 天）",
                        "金額": case_amount(conn, t["case_id"]), "期限": t["期限"], "負責主管": sup.get(t["case_id"], mgr),
                        "建議行動": t["下一步"], "處理頁": t["處理頁"], "嚴重度": 3})
    for s in risk_signals(conn, cfg, tenant_id, as_of):
        if s["嚴重度"] < 2 and me["role"] == "總經理":
            continue
        out.append({"case_id": s["case_id"], "類型": s["訊號"], "案號": s["案號"], "客戶": s["客戶"], "原因": s["原因"],
                    "金額": s["金額"] or 0, "期限": s.get("期限", ""), "負責主管": sup.get(s["case_id"], mgr),
                    "建議行動": s["建議"], "處理頁": "案件頁", "嚴重度": s["嚴重度"]})
    return sorted(out, key=lambda r: (-r["嚴重度"], -(r["金額"] or 0), r["期限"] or "9999"))


# ---------- 團隊 ----------
def team_stats(conn, cfg, tenant_id: int, as_of: date, months: int = 3) -> list[dict]:
    from .team import workload
    start = (as_of.replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1)
    wl = {r["業務"]: r for r in workload(conn, cfg, tenant_id, as_of)}
    out = []
    for name, w in wl.items():
        won = won_cases(conn, tenant_id, start, as_of, name)
        lost = [c for c in conn.execute("SELECT id FROM cases WHERE tenant_id=? AND owner=? AND stage=?",
                                        (tenant_id, name, LOST))]
        closed = len(won) + len(lost)
        days = [x["成交天數"] for x in won if x["成交天數"] is not None]
        rej = conn.execute("SELECT COUNT(*) FROM approvals a JOIN quotes q ON q.id=a.quote_id JOIN cases c ON c.id=q.case_id"
                           " WHERE c.tenant_id=? AND q.created_by=? AND a.decision='退回' AND a.at>=?",
                           (tenant_id, name, start.isoformat())).fetchone()[0]
        out.append({"業務": name, "進行中": w["進行中"], "點數": w["點數"], "逾期": w["逾期"], "待辦": w["待辦"],
                    "成交件": len(won), "成交金額": sum(x["含稅"] for x in won),
                    "成交率": f"{len(won) / closed:.0%}" if closed else "—",
                    "平均成交天數": round(sum(days) / len(days), 1) if days else None, "退件": rej})
    return out


def trend(conn, tenant_id: int, as_of: date, months: int) -> list[dict]:
    """近 N 個月每位業務的成交金額（含稅），依簽約月。"""
    names = [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務' AND active=1",
                                             (tenant_id,))]
    out = []
    first = as_of.replace(day=1)
    for i in range(months - 1, -1, -1):
        m = first
        for _ in range(i):
            m = (m - timedelta(days=1)).replace(day=1)
        s, e = month_range(m)
        row = {"月份": m.strftime("%Y-%m")}
        for n in names:
            row[n] = sum(w["含稅"] for w in won_cases(conn, tenant_id, s, min(e, as_of), n))
        out.append(row)
    return out


def rejection_reasons(conn, tenant_id: int, start: date, end: date) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT c.case_no AS 案號, q.version AS 版本, q.created_by AS 建立人, a.approver AS 退件人, a.note AS 原因, a.at AS 時間"
        " FROM approvals a JOIN quotes q ON q.id=a.quote_id JOIN cases c ON c.id=q.case_id"
        " WHERE c.tenant_id=? AND a.decision IN ('退回','拒絕') AND substr(a.at,1,10) BETWEEN ? AND ? ORDER BY a.id DESC",
        (tenant_id, start.isoformat(), end.isoformat()))]


def discount_analysis(conn, tenant_id: int) -> list[dict]:
    out = []
    for r in conn.execute("SELECT q.*, c.case_no, c.company_name FROM quotes q JOIN cases c ON c.id=q.case_id"
                          " WHERE c.tenant_id=? AND q.status IN ('已核准','已寄出')", (tenant_id,)):
        sug = int(r["suggested_ex_tax"])
        out.append({"案號": r["case_no"], "客戶": r["company_name"], "版本": f"v{r['version']}", "建立人": r["created_by"],
                    "建議價": sug, "報價": int(r["price_ex_tax"]),
                    "折讓%": round((sug - int(r["price_ex_tax"])) / sug * 100, 1) if sug else 0})
    return out


def personal_analysis(conn, cfg, tenant_id: int, owner: str, as_of: date, months: int = 3) -> dict:
    """個人輔導：開發、需求確認、報價轉換、退件、折扣、毛利、成交速度、回購、逾期。附樣本數。"""
    start = (as_of.replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1)
    cases = [dict(c) for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND owner=?", (tenant_id, owner))]
    new = [c for c in cases if (c["first_contact_on"] or c["created_at"])[:10] >= start.isoformat()]
    confirmed = [c for c in cases if c["stage"] != "可行性評估"]
    quoted = {r[0] for r in conn.execute("SELECT DISTINCT q.case_id FROM quotes q JOIN cases c ON c.id=q.case_id"
                                         " WHERE c.owner=? AND q.status='已寄出'", (owner,))}
    won = won_cases(conn, tenant_id, start, as_of, owner)
    disc = [d["折讓%"] for d in discount_analysis(conn, tenant_id) if d["建立人"] == owner]
    margins = [w["毛利率"] for w in won if w["毛利率"] is not None]
    clients: dict[str, int] = {}
    for c in cases:
        if c["stage"] == WON:
            clients[c["company_name"]] = clients.get(c["company_name"], 0) + 1
    from .dashboards import _todos
    overdue = sum(1 for t in _todos(conn, cfg, tenant_id, as_of, owner) if t["分類"] == "逾期")
    rej = conn.execute("SELECT COUNT(*) FROM approvals a JOIN quotes q ON q.id=a.quote_id WHERE q.created_by=? AND a.decision='退回'",
                       (owner,)).fetchone()[0]
    days = [w["成交天數"] for w in won if w["成交天數"] is not None]
    return {
        "期間": f"近 {months} 個月（{start} ～ {as_of}）", "樣本": f"{len(cases)} 件案件",
        "開發（新案）": len(new),
        "需求確認率": f"{len(confirmed) / len(cases):.0%}" if cases else "—",
        "報價轉換（已寄報價／案件）": f"{len(quoted) / len(cases):.0%}" if cases else "—",
        "退件次數": rej, "平均折讓%": round(sum(disc) / len(disc), 1) if disc else None,
        "平均毛利率%": round(sum(margins) / len(margins), 1) if margins else None,
        "平均成交天數": round(sum(days) / len(days), 1) if days else None,
        "回購客戶": sum(1 for v in clients.values() if v > 1), "逾期待辦": overdue,
        "限制": "樣本少於 5 件時只供參考" if len(cases) < 5 else "",
    }


# ---------- 收款與開票 ----------
BILL_KINDS = ("訂金", "分期", "尾款")


def add_billing(conn, tenant_id: int, case_id: int, kind: str, amount: int, due: date, actor: str, note: str = "") -> int:
    from .cases import get_case
    c = get_case(conn, tenant_id, case_id)
    if c["stage"] != WON:
        raise CaseError("簽約後才能建立收款排程")
    if kind not in BILL_KINDS:
        raise CaseError("款項類型只能是訂金、分期或尾款")
    if amount <= 0:
        raise CaseError("金額需大於 0")
    cur = conn.execute("INSERT INTO billing (tenant_id, case_id, kind, amount, due_on, note, created_by) VALUES (?,?,?,?,?,?,?)",
                       (tenant_id, case_id, kind, int(amount), due.isoformat(), note or None, actor))
    conn.commit()
    return cur.lastrowid


def update_billing(conn, tenant_id: int, bill_id: int, actor: str, *, accepted_on: Optional[date] = None,
                   invoiced_on: Optional[date] = None, invoice_no: str = "", received_on: Optional[date] = None,
                   received_amount: Optional[int] = None) -> None:
    b = conn.execute("SELECT * FROM billing WHERE id=? AND tenant_id=?", (bill_id, tenant_id)).fetchone()
    if b is None:
        raise CaseError("找不到這筆款項")
    if received_on and received_amount is None:
        raise CaseError("請填實收金額")
    if received_amount is not None and received_amount < 0:
        raise CaseError("實收金額不可為負數")
    conn.execute("UPDATE billing SET accepted_on=COALESCE(?,accepted_on), invoiced_on=COALESCE(?,invoiced_on),"
                 " invoice_no=COALESCE(NULLIF(?,''),invoice_no), received_on=COALESCE(?,received_on),"
                 " received_amount=COALESCE(?,received_amount) WHERE id=?",
                 (accepted_on.isoformat() if accepted_on else None, invoiced_on.isoformat() if invoiced_on else None,
                  invoice_no, received_on.isoformat() if received_on else None, received_amount, bill_id))
    from .cases import log_event
    log_event(conn, tenant_id, b["case_id"], "更新收款", actor, item=b["kind"], invoice_no=invoice_no,
              received_amount=received_amount)
    conn.commit()


def finance(conn, tenant_id: int, as_of: date) -> dict:
    """分開呈現成交、認列營收與實收；列出逾期應收與實際毛利（依已收款比例攤成本）。"""
    rows = [dict(r) | {"案號": r["case_no"], "客戶": r["company_name"]} for r in conn.execute(
        "SELECT b.*, c.case_no, c.company_name FROM billing b JOIN cases c ON c.id=b.case_id WHERE b.tenant_id=?"
        " ORDER BY b.due_on", (tenant_id,))]
    won_total = sum(w["含稅"] for w in won_cases(conn, tenant_id, date(as_of.year, 1, 1), as_of))
    recognized = sum(r["amount"] for r in rows if r["accepted_on"])
    received = sum(r["received_amount"] or 0 for r in rows)
    invoiced = sum(r["amount"] for r in rows if r["invoiced_on"])
    overdue = [r for r in rows if not r["received_on"] and r["due_on"] < as_of.isoformat()]
    by_case: dict[int, dict] = {}
    for r in rows:
        d = by_case.setdefault(r["case_id"], {"案號": r["案號"], "客戶": r["客戶"], "應收": 0, "實收": 0})
        d["應收"] += r["amount"]
        d["實收"] += r["received_amount"] or 0
    actual = []
    for cid, d in by_case.items():
        p = profit_of(conn, cid)
        if p["成本"] is not None and p["含稅"]:
            ratio = d["實收"] / p["含稅"]
            actual.append({**d, "已收比例": f"{ratio:.0%}", "實際毛利（依已收比例）": round((p["毛利"] or 0) * ratio)})
    return {"今年成交（含稅）": won_total, "已認列營收": recognized, "已開票": invoiced, "實收": received,
            "應收未收": sum(r["amount"] for r in rows) - received, "逾期應收": overdue, "明細": rows, "實際毛利": actual}
