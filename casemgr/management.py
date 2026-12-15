"""經營與團隊管理：業績達標、獲利、有效報價、預估成交、決策清單、風險訊號、團隊比較與收款。

定義（每個數字都附在畫面上）：
- 成交：期間內推進到「簽約」的案件，依簽約日歸月；金額取最新已核准／已寄出報價。
- 達成率：成交金額（含稅）÷ 同期間目標；沒有設定目標就不計算。
- 預估毛利：未稅報價 − 成本 − 管理費；整體毛利率＝總毛利 ÷ 未稅總額。沒有系統報價（只有歷史報價）的案件成本未知，列為資料不全。
- 有效報價：每案只取最新一版、已寄出、未過效期、案件仍進行中的正式報價。
- 預估成交：有效報價或最新核准報價 × 成交機率（規則估算），另列沒有報價、無法估算的案件。
  每筆附「金額依據」：已核准但還沒寄出的報價不算有效報價，所以兩個數字可能不同（M4-05）。
- 測試／示範案件預設不計入以上指標（datascope）。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Optional

from . import datascope as DS
from .cases import CaseError, LOST, STAGES
from .dashboards import amount_basis, case_amount, won_on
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
def set_target(conn, tenant_id: int, month: str, amount: int, actor: str, role: str, owner: str = "",
               reason: str = "") -> None:
    if role not in MANAGER_ROLES:
        raise CaseError("只有業務主管或總經理可以設定目標")
    if amount < 0:
        raise CaseError("目標金額不可為負數")
    date.fromisoformat(month + "-01")
    old = target(conn, tenant_id, month, owner)
    if old is not None and old != int(amount) and not (reason or "").strip():
        raise CaseError("調整既有目標請寫明原因（會保留舊目標，歷史達成率才能重現）")
    if old != int(amount):     # 目標版本（G3-11）
        conn.execute("INSERT INTO target_history (tenant_id, month, owner, old_amount, new_amount, reason, actor)"
                     " VALUES (?,?,?,?,?,?,?)", (tenant_id, month, owner, old, int(amount), (reason or "").strip(), actor))
    conn.execute("INSERT INTO sales_targets (tenant_id, month, owner, amount, set_by) VALUES (?,?,?,?,?)"
                 " ON CONFLICT(tenant_id, month, owner) DO UPDATE SET amount=excluded.amount, set_by=excluded.set_by",
                 (tenant_id, month, owner, int(amount), actor))
    conn.commit()


def target(conn, tenant_id: int, month: str, owner: str = "") -> Optional[int]:
    r = conn.execute("SELECT amount FROM sales_targets WHERE tenant_id=? AND month=? AND owner=?",
                     (tenant_id, month, owner)).fetchone()
    return int(r["amount"]) if r else None


def target_history(conn, tenant_id: int, month: str = "") -> list[dict]:
    sql = ("SELECT month AS 月份, CASE owner WHEN '' THEN '（團隊）' ELSE owner END AS 對象, old_amount AS 舊目標,"
           " new_amount AS 新目標, COALESCE(reason,'') AS 原因, actor AS 調整人, at AS 時間 FROM target_history WHERE tenant_id=?")
    args: list = [tenant_id]
    if month:
        sql += " AND month=?"
        args.append(month)
    return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC", args)]


def target_allocation(conn, tenant_id: int, period: str) -> dict:
    """分層目標（G3-10）：期間可為 YYYY、YYYY-Qn 或 YYYY-MM；比較團隊目標與個人目標合計的分配差額。"""
    if len(period) == 4:
        months = [f"{period}-{m:02d}" for m in range(1, 13)]
    elif "Q" in period:
        y, q = period.split("-Q")
        months = [f"{y}-{m:02d}" for m in range(3 * int(q) - 2, 3 * int(q) + 1)]
    else:
        months = [period]
    rows = [dict(r) for r in conn.execute(
        f"SELECT owner, SUM(amount) AS amt FROM sales_targets WHERE tenant_id=? AND month IN ({','.join('?' * len(months))})"
        " GROUP BY owner", (tenant_id, *months))]
    team = next((r["amt"] for r in rows if r["owner"] == ""), None)
    people = {r["owner"]: r["amt"] for r in rows if r["owner"]}
    alloc = sum(people.values())
    return {"期間": period, "團隊目標": team, "個人合計": alloc, "個人": people,
            "分配差額": (team - alloc) if team is not None else None,
            "說明": "未設定團隊目標" if team is None else ("已全數分配" if team == alloc else
                                                     f"尚未分配 NT$ {team - alloc:,}" if team > alloc else
                                                     f"個人目標超出團隊 NT$ {alloc - team:,}")}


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
    sql = "SELECT * FROM cases WHERE tenant_id=? AND stage=?" + DS.real_sql() + (" AND owner=?" if owner else "")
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
    sql = "SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(ACTIVE)) + DS.real_sql()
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
    sql = "SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(ACTIVE)) + DS.real_sql()
    args = [tenant_id, *ACTIVE]
    if owner:
        sql += " AND owner=?"
        args.append(owner)
    rows, unknown = [], []
    for c in conn.execute(sql, args):
        amt = case_amount(conn, c["id"])
        if not amt:
            dq = conn.execute("SELECT status FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                              (c["id"],)).fetchone()
            why = (f"最新報價為「{dq['status']}」，尚未核准" if dq else
                   "尚無報價（還在需求或提案前階段）")
            unknown.append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "階段": c["stage"],
                            "原因": why, "預計成交日": c["expected_close_on"] or ""})
            continue
        sc = score_case(conn, cfg, tenant_id, c["id"], as_of, todos)
        rows.append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "階段": c["stage"],
                     "含稅": amt, "金額依據": amount_basis(conn, c["id"]), "成交機率": sc["score"],
                     "預估": round(amt * sc["score"] / 100), "依據": "；".join(sc["factors"]),
                     "預計成交日": c["expected_close_on"] or ""})
    return {"合計": sum(r["預估"] for r in rows), "明細": sorted(rows, key=lambda r: -r["預估"]), "無法估算": unknown,
            "規則": "金額 × 成交機率（規則估算，非統計預測）；資料日期 " + as_of.isoformat()}


def forecast_state(exp: dict) -> dict:
    """預估成交的共用口徑（S3-04、G3-03）：個人頁、團隊、經營總覽與週報都用這個，零元與無法估算分開。"""
    n_est, n_all = len(exp["明細"]), len(exp["明細"]) + len(exp["無法估算"])
    if not n_all:
        text, state = "沒有進行中案件", "無案件"
    elif not n_est:
        text, state = "無法估算", "無法估算"
    else:
        text, state = f"NT$ {exp['合計']:,}", "部分可估" if n_est < n_all else "可估"
    n_period = sum(1 for r in exp["明細"] if r.get("預計成交日"))
    pct = lambda a, b: f"{round(a / b * 100)}%" if b else "—"  # noqa: E731
    return {"顯示": text, "狀態": state, "可估": n_est, "不可估": n_all - n_est, "總件數": n_all,
            "涵蓋": f"可估 {n_est}／{n_all} 件" + (f"（{round(n_est / n_all * 100)}%）" if n_all else ""),
            # 指標名稱與公式（G5-04）
            "可估算金額占比": pct(n_est, n_all), "可納入期間預測占比": pct(n_period, n_all),
            "公式": "可估算金額占比＝有核准報價的進行中案件 ÷ 全部進行中案件；"
                    "可納入期間預測占比＝同時有核准報價與預計成交日的案件 ÷ 全部進行中案件",
            "逐案": ([{"案號": r["案號"], "客戶": r["客戶"], "可估": "是", "缺漏": "" if r.get("預計成交日") else "缺預計成交日"}
                    for r in exp["明細"]]
                   + [{"案號": r["案號"], "客戶": r["客戶"], "可估": "否",
                       "缺漏": r["原因"] + ("" if r.get("預計成交日") else "；缺預計成交日")} for r in exp["無法估算"]])}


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
    total_cases = conn.execute("SELECT COUNT(*) FROM cases WHERE tenant_id=?" + DS.real_sql() + (" AND owner=?" if owner else ""),
                               (tenant_id, owner) if owner else (tenant_id,)).fetchone()[0]
    eff = effective_quotes(conn, cfg, tenant_id, as_of, owner)
    exp = expected_won(conn, cfg, tenant_id, as_of, owner)
    if won:
        zero_note = ""
    elif total_cases == 0:
        zero_note = "沒有任何案件資料（資料缺漏，不是零成交）"
    else:
        zero_note = f"期間內沒有案件推進到簽約（共 {total_cases} 件案件資料，屬於零成交，不是資料缺漏）"
    n_est, n_all = len(exp["明細"]), len(exp["明細"]) + len(exp["無法估算"])
    if not won:
        margin_state = "暫無可計算案件（本期沒有成交）"
    elif not profit:
        margin_state = "成本缺漏，無法計算"
    elif ex and gp == 0:
        margin_state = "0%（毛利為零）"
    else:
        margin_state = ""
    _, mend = month_range(as_of)
    hol = cfg.common.holidays
    wd_total = sum(1 for i in range((mend - start).days + 1) if is_workday(start + timedelta(days=i), hol))
    wd_done = sum(1 for i in range((as_of - start).days + 1) if is_workday(start + timedelta(days=i), hol))
    return {
        "預估涵蓋": {"可估": n_est, "總件數": n_all, "比例": round(n_est / n_all * 100) if n_all else None},
        "預估狀態": "無法估算" if n_all and not n_est else ("沒有進行中案件" if not n_all else ""),
        "毛利狀態": margin_state,
        "工作日進度": {"已過": wd_done, "總數": wd_total, "比例": round(wd_done / wd_total * 100) if wd_total else None},
        "期間": f"本月（{start} ～ {as_of}）", "範圍": f"{owner} 負責的案件" if owner else "全公司",
        "成交件數": len(won), "成交金額": amount, "成交明細": won, "零成交說明": zero_note,
        "目標": tgt, "達成率": round(amount / tgt * 100, 1) if tgt else None,
        "目標差額": (tgt - amount) if tgt else None, "剩餘工作日": remaining_workdays(cfg, as_of),
        "上月同期": sum(w["含稅"] for w in prev), "上月同期期間": f"{ps} ～ {pe}",
        "去年同期": sum(w["含稅"] for w in ly),
        "毛利": gp, "毛利率": round(gp / ex * 100, 1) if ex else None,
        "毛利資料不全": [w for w in won if w["資料"] != "完整"],
        "有效報價": eff, "有效報價金額": sum(e["含稅"] for e in eff),
        "預估成交": exp, "口徑對照": scope_reconcile(eff, exp),
        "資料範圍": DS.scope_note(conn, tenant_id),
    }


def scope_reconcile(eff: list[dict], exp: dict) -> str:
    """有效報價與預估成交的納入範圍說明（M4-05、G4-06）：兩者不同時說明差在哪些案件。"""
    eff_ids = {e["case_id"] for e in eff}
    extra = [r for r in exp["明細"] if r["case_id"] not in eff_ids]
    if not extra:
        return "預估成交的案件都來自有效報價（已寄出、未過效期）"
    kinds: dict[str, int] = {}
    for r in extra:
        k = r["金額依據"].split(" ", 1)[-1]
        kinds[k] = kinds.get(k, 0) + 1
    detail = "、".join(f"{k} {n} 件" for k, n in kinds.items())
    return (f"有效報價只算已寄出且未過效期的報價（{len(eff)} 件）；預估成交另含 {detail}"
            f"（{'、'.join(r['案號'] for r in extra[:5])}{'…' if len(extra) > 5 else ''}），所以兩個數字不同")


# ---------- 風險訊號與決策清單 ----------
def _budget_value(conn, cfg, tenant_id: int, case_id: int) -> Optional[int]:
    """已確認（或建議）的客戶預算；未提供回傳 None，不當成 0 元（S4-06、G4-02）。"""
    from .cases import field_views
    for v in field_views(conn, cfg, tenant_id, case_id):
        if v.field.code in ("budget", "budget_ex_tax"):
            val = v.confirmed if v.status == "已確認" else v.suggested
            try:
                return int(float(str(val).replace(",", ""))) if val not in (None, "") else None
            except ValueError:
                return None
    return None


def budget_context(conn, cfg, tenant_id: int, case_id: int) -> dict:
    """預算比較用的前提（S4-13）：預算、預算期間（合約總額／每月／每年）與合約月數。"""
    from .cases import field_views
    months = None
    for v in field_views(conn, cfg, tenant_id, case_id):
        if v.field.code == "contract_months":
            months = v.confirmed if v.status == "已確認" else v.suggested
    row = conn.execute("SELECT budget_period FROM cases WHERE id=?", (case_id,)).fetchone()
    return {"預算": _budget_value(conn, cfg, tenant_id, case_id), "期間": (row["budget_period"] if row else None) or "合約總額",
            "月數": months}


def _needs(conn, cfg, tenant_id: int, case_id: int) -> dict:
    from .cases import needs_breakdown
    try:
        return needs_breakdown(conn, cfg, tenant_id, case_id)
    except Exception:  # noqa: BLE001 - 產業設定缺欄位時不影響風險清單
        return {"缺漏": [], "待確認": [], "衝突": [], "已確認": []}


ESCALATE = {"逾期天數": 2, "金額": 1_000_000}


def escalation(item: dict, as_of: date, last_action: str = "") -> dict:
    """主管處理中事項的升級門檻（G3-04）：逾期達 N 天，或影響金額達門檻且已逾期，就升級總經理。"""
    od = 0
    if item.get("期限"):
        try:
            od = max(0, (as_of - date.fromisoformat(item["期限"][:10])).days)
        except ValueError:
            od = 0
    met, miss = [], []
    (met if od >= ESCALATE["逾期天數"] else miss).append(f"逾期 {od}／{ESCALATE['逾期天數']} 天")
    amt = item.get("金額")
    (met if (amt or 0) >= ESCALATE["金額"] else miss).append(       # 未評估不寫成 0 元（G7-09）
        (f"{item.get('金額意義') or '影響金額'} NT$ {amt:,}" if amt else "影響金額尚未評估")
        + f"／門檻 NT$ {ESCALATE['金額']:,}")
    should = od >= ESCALATE["逾期天數"] or ((item.get("金額") or 0) >= ESCALATE["金額"] and od > 0)
    return {"門檻": f"逾期 ≥ {ESCALATE['逾期天數']} 天，或金額 ≥ NT$ {ESCALATE['金額']:,} 且已逾期",
            "已符合": "、".join(met) or "無", "尚缺": "、".join(miss) or "無", "上次處理": last_action or "尚無紀錄",
            "建議升級": should}

def risk_signals(conn, cfg, tenant_id: int, as_of: date, big_amount: int = 1_000_000) -> list[dict]:
    from .quotes import quote_valid_until
    from .supervision import flags
    from .todo_rules import last_activity, rule_days
    stall_d = rule_days(conn, tenant_id, "stall_days")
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
        stalled = bool(last and (as_of - last).days >= stall_d)
        behind = bool(last and (as_of - last).days >= rule_days(conn, tenant_id, "stale_days"))
        # 高價值複合風險（M3-04）：預算或報價達門檻，再合併延誤、未排聯絡、衝突；只列一筆，避免重複加權
        value = amt or _budget_value(conn, cfg, tenant_id, c["id"])
        triggers = []
        if behind:
            triggers.append(f"{(as_of - last).days} 天未更新")
        if not c["next_followup_on"]:
            triggers.append("未排下次聯絡")
        nb = _needs(conn, cfg, tenant_id, c["id"])
        if nb["衝突"]:
            triggers.append(f"需求衝突 {len(nb['衝突'])} 項")
        if not amt and value:
            triggers.append("尚無報價（以客戶預算估）")
        if value and value >= big_amount and triggers:
            out.append({**base, "金額": value, "訊號": "高價值複合風險", "嚴重度": 3,
                        "原因": f"金額 NT$ {value:,}（門檻 NT$ {big_amount:,}）；觸發：" + "、".join(triggers),
                        "建議": "要求業務回報並排定下次聯絡；預算不代表已成交金額", "觸發": triggers})
        else:
            if stalled:
                out.append({**base, "訊號": "案件停滯", "嚴重度": 2,
                            "原因": f"{(as_of - last).days} 天沒有更新（最後 {last}，門檻 {stall_d} 天）",
                            "建議": "查看停滯原因，指定下次跟進日"})
            if not c["next_followup_on"] and c["owner"]:          # 未排跟進（M3-10）：補排後自動移除
                out.append({**base, "訊號": "未排跟進", "嚴重度": 1, "原因": "進行中案件沒有下次聯絡日",
                            "建議": "請負責業務排定下次跟進"})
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


ACTION_OF = {  # 訊號 → （按鈕文字, 處理頁, 案件頁定位區塊）
    "負責人待核對": ("指定負責人", "案件頁", "分工"), "未分派": ("指定負責人", "案件頁", "分工"),
    "查核逾期": ("查核來信", "需求確認與補件", ""), "待查核來信": ("查核來信", "需求確認與補件", ""), "核對逾期": ("指定負責人", "案件頁", "分工"),
    "案件停滯": ("要求回報", "案件頁", "交辦"), "高風險標記": ("檢視風險", "案件頁", "交辦"),
    "大額報價即將失效": ("要求回報", "案件頁", "交辦"), "重要客戶久未聯絡": ("要求回報", "案件頁", "交辦"),
    "成本缺漏": ("補齊成本", "報價試算", ""), "待我核准": ("審核報價", "核准與寄送", ""),
    "風險逾期升級": ("裁決處理方式", "案件頁", "交辦"),
    "高價值複合風險": ("要求回報", "案件頁", "交辦"), "未排跟進": ("要求排定跟進", "案件頁", "交辦"),
}
GM_ONLY = ("待我核准", "風險逾期升級")
GM_TIERS = ("待我核准", "重大異常", "主管處理中", "僅供關注")
GM_OPTIONS = ("要求查核", "交辦主管", "持續追蹤")
WATCH = ("高價值複合風險", "未排跟進", "高風險標記", "大額報價即將失效", "重要客戶久未聯絡", "營收集中", "業績進度落後", "案件停滯", "成本缺漏")


def decision_list(conn, cfg, tenant_id: int, me: dict, as_of: date) -> list[dict]:
    """需要主管或總經理處理的事項，分三層：
    - 總經理：「待總經理決策」只有待我核准與逾期升級的風險；一般分派、查核屬「主管處理中」；其他「僅供關注」。
    - 業務主管：全部列為「待我處理」（待我核准另標）。
    依嚴重度、影響金額、期限排序；每項附可執行的動作與追蹤中的交辦。"""
    from . import assignments as AS
    from .quotes import pending_for
    out = []
    mgr = conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務主管' AND active=1 ORDER BY id LIMIT 1",
                       (tenant_id,)).fetchone()
    mgr = mgr["name"] if mgr else "業務主管"
    sup = {r["id"]: r["supervisor"] or mgr for r in conn.execute("SELECT id, supervisor FROM cases WHERE tenant_id=?",
                                                                 (tenant_id,))}
    for q in pending_for(conn, tenant_id, me["name"]):
        c = conn.execute("SELECT * FROM cases WHERE id=?", (q["case_id"],)).fetchone()
        reasons = [r["說明"] for r in json.loads(q["approval_reasons"] or "[]") if r.get("層級") != "業務主管"]
        out.append({"case_id": c["id"], "類型": "待我核准", "案號": c["case_no"],
                    "客戶": ("【測試】" if DS.is_test(c) else "") + c["company_name"],
                    "原因": f"v{q['version']}（{q['status']}）：" + ("；".join(reasons) or "待核准"), "金額": int(q["total_incl_tax"]),
                    "期限": "", "負責主管": me["name"], "建議行動": "審核報價", "嚴重度": 3})
    for a in AS.escalated(conn, tenant_id, as_of):
        steps = "；".join(f"{h['時間'][:10]} {h['操作者']}{h['動作']}{('：' + h['說明']) if h['說明'] else ''}"
                          for h in a["log"])
        out.append({"case_id": a["case_id"], "類型": "風險逾期升級", "案號": a["case_no"] or "", "客戶": a["company_name"] or "",
                    "原因": f"{a['title']}（{a['owner']}，逾期 {a['逾期天數']} 天）", "金額": a["impact"] or 0,
                    "期限": a["due_on"], "負責主管": a["created_by"],
                    "建議行動": "需總經理裁決：延長期限、改派負責人或放棄此案", "歷程": steps, "嚴重度": 4})
    from .dashboards import _todos
    for t in _todos(conn, cfg, tenant_id, as_of):
        if t["事件"] == "可疑來信" and t["分類"] != "逾期":      # 尚未逾期的待查核來信也列出（M4-08）
            out.append({"case_id": t["case_id"], "類型": "待查核來信", "案號": t["案號"], "客戶": t["客戶"],
                        "原因": f"{t['原因']}（{t['責任人']}，收信 {t['期限'] or '日期不明'}，尚未逾期）",
                        "金額": case_amount(conn, t["case_id"]), "期限": t["期限"], "負責主管": sup.get(t["case_id"], mgr),
                        "建議行動": t["下一步"], "嚴重度": 2})
        if t["分類"] == "逾期" and t["事件"] in ("可疑來信", "人工核對"):
            out.append({"case_id": t["case_id"], "類型": "查核逾期" if t["事件"] == "可疑來信" else "核對逾期",
                        "案號": t["案號"], "客戶": t["客戶"], "原因": f"{t['原因']}（{t['責任人']}，逾期 {t['逾期天數']} 天）",
                        "金額": case_amount(conn, t["case_id"]), "期限": t["期限"], "負責主管": sup.get(t["case_id"], mgr),
                        "建議行動": t["下一步"], "嚴重度": 3})
    for s in risk_signals(conn, cfg, tenant_id, as_of):
        out.append({"case_id": s["case_id"], "類型": s["訊號"], "案號": s["案號"], "客戶": s["客戶"], "原因": s["原因"],
                    "金額": s["金額"] or 0, "期限": s.get("期限", ""), "負責主管": sup.get(s["case_id"], mgr),
                    "建議行動": s["建議"], "嚴重度": s["嚴重度"]})
    tracking = {}
    for a in AS.listing(conn, tenant_id, as_of):
        if a["case_id"]:
            tracking.setdefault(a["case_id"], []).append(f"{a['kind']}「{a['title'][:20]}」{a['status']}（{a['owner']}，期限 {a['due_on']}）")
    is_gm = me["role"] == "總經理"
    last_by_case = {r["case_id"]: f"{r['at'][:16]} {r['actor']}{r['kind']}" for r in conn.execute(
        "SELECT e.case_id, e.at, e.actor, e.kind FROM events e JOIN staff s ON s.tenant_id=e.tenant_id AND s.name=e.actor"
        " AND s.role IN ('業務主管','總經理') WHERE e.tenant_id=? AND e.case_id IS NOT NULL"
        " AND e.id IN (SELECT MAX(e2.id) FROM events e2 JOIN staff s2 ON s2.tenant_id=e2.tenant_id AND s2.name=e2.actor"
        " AND s2.role IN ('業務主管','總經理') WHERE e2.tenant_id=? GROUP BY e2.case_id)", (tenant_id, tenant_id))}
    for d in out:
        label, page, focus = ACTION_OF.get(d["類型"], ("開啟案件", "案件頁", ""))
        d["動作"], d["處理頁"], d["定位"] = label, page, focus
        d["追蹤"] = "；".join(tracking.get(d["case_id"], [])) if d["case_id"] else ""
        d.setdefault("歷程", "")
        d["關聯交辦數"] = len(tracking.get(d["case_id"], [])) if d["case_id"] else 0
        d["金額意義"] = amount_meaning(conn, d)
        if is_gm:     # 總經理首頁分「待我核准」「重大異常」「主管處理中」（G4 介面重點）
            d["層級"] = ("待我核准" if d["類型"] == "待我核准" else "重大異常" if d["類型"] in GM_ONLY
                       else "僅供關注" if d["類型"] in WATCH else "主管處理中")
            if d["層級"] == "主管處理中":
                esc = escalation(d, as_of, last_by_case.get(d["case_id"], ""))
                d["升級"] = esc
                if esc["建議升級"]:
                    d["層級"] = "重大異常"
                    d["原因"] += "（已達升級門檻）"
            if d["層級"] == "重大異常":     # 重大案件的決策選項（G4-03）
                d["決策選項"] = list(GM_OPTIONS)
        else:
            d["層級"] = "待我核准" if d["類型"] == "待我核准" else "待我處理"
    rank = {"待我核准": 0, "重大異常": 0, "待我處理": 1, "主管處理中": 2, "僅供關注": 3}
    return sorted(out, key=lambda r: (rank[r["層級"]], -r["嚴重度"], -(r["金額"] or 0), r["期限"] or "9999"))


def amount_meaning(conn, d: dict) -> str:
    """決策項目金額代表什麼（M4-14、G4-02）：報價、客戶預算或影響金額，不混為一談。"""
    if not d.get("金額"):
        return "無金額"
    if d["類型"] == "待我核准":
        return "本版報價含稅"
    if d["類型"] in ("風險逾期升級",):
        return "交辦登記的影響金額"
    if d["類型"] in ("營收集中",):
        return "近 12 個月成交含稅"
    if d["類型"] == "業績進度落後":
        return "距目標差額"
    if "以客戶預算估" in (d.get("原因") or ""):
        return "客戶預算（未報價，非成交金額）"
    if d.get("case_id"):
        return "最新報價含稅（" + amount_basis(conn, d["case_id"]) + "）"
    return "影響金額"


def merge_by_case(items: list[dict]) -> list[dict]:
    """同案多個決策事項合併成一筆（M4-06、G4-13），保留每個待辦原因；金額取最大一筆、不加總，避免重複計算（G4-17）。
    待核准的報價依版本各自一筆，不與其他事項合併。"""
    out, idx = [], {}
    for d in items:
        cid = d.get("case_id")
        if not cid or d["類型"] == "待我核准":
            out.append({**d, "事項": [f"{d['類型']}：{d['原因']}"], "項目數": 1})
            continue
        if cid not in idx:
            idx[cid] = len(out)
            out.append({**d, "事項": [f"{d['類型']}：{d['原因']}"], "項目數": 1, "類型清單": [d["類型"]]})
            continue
        m = out[idx[cid]]
        m["事項"].append(f"{d['類型']}：{d['原因']}")
        m["項目數"] += 1
        m.setdefault("類型清單", [m["類型"]]).append(d["類型"])
        if (d["金額"] or 0) > (m["金額"] or 0):
            m["金額"], m["金額意義"] = d["金額"], d.get("金額意義", m.get("金額意義"))
        if d.get("期限") and (not m.get("期限") or d["期限"] < m["期限"]):
            m["期限"] = d["期限"]
        m["嚴重度"] = max(m["嚴重度"], d["嚴重度"])
    for m in out:
        if m["項目數"] > 1:
            m["原因"] = f"{m['項目數']} 項：" + "；".join(m["事項"])
            m["類型"] = "、".join(dict.fromkeys(m["類型清單"]))
    return out


def count_summary(items: list[dict]) -> dict:
    """待辦筆數與去重後的案件數分開統計（M4-13）。"""
    cases = {d["case_id"] for d in items if d.get("case_id")}
    return {"事項筆數": len(items), "案件數": len(cases), "非案件事項": sum(1 for d in items if not d.get("case_id"))}


def risk_amount(items: list[dict]) -> dict:
    """重大風險涉及金額（G4-17）：同案只算一次（取最大），並列出估算依據。"""
    per: dict = {}
    for d in items:
        if d.get("case_id") and d.get("金額"):
            if d["金額"] > per.get(d["case_id"], (0, ""))[0]:
                per[d["case_id"]] = (d["金額"], d.get("金額意義", ""))
    basis: dict = {}
    for amt, why in per.values():
        basis[why] = basis.get(why, 0) + amt
    raw = sum(d.get("金額") or 0 for d in items if d.get("case_id"))
    # 依金額性質拆分（G5-03）：商機預算、核准／已寄報價、履約、應收、其他影響；沒有金額的列為「尚未評估」（G5-06）
    nature: dict = {"商機預算": 0, "核准或已寄報價": 0, "交辦登記影響": 0, "其他": 0}
    for amt, why in per.values():
        key = ("商機預算" if "預算" in why else "核准或已寄報價" if "報價" in why else
               "交辦登記影響" if "影響" in why else "其他")
        nature[key] += amt
    unassessed = len({d["case_id"] for d in items if d.get("case_id") and not d.get("金額")} - set(per))
    return {"去重金額": sum(a for a, _ in per.values()), "未去重加總": raw, "案件數": len(per), "依據": basis,
            "性質": {k: v for k, v in nature.items() if v}, "尚未評估": unassessed}


# ---------- 經營預測與成效（G4-10、G4-11、G4-12、G4-15） ----------
def forecast_completeness(conn, cfg, tenant_id: int, as_of: date) -> dict:
    """預測完整度：進行中案件中缺報價、缺預計成交日、缺成交機率依據的比例。"""
    rows = conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(ACTIVE))
                        + DS.real_sql(), (tenant_id, *ACTIVE)).fetchall()
    n = len(rows)
    no_q = [r for r in rows if not case_amount(conn, r["id"])]
    no_d = [r for r in rows if not r["expected_close_on"]]
    from .deal_score import score_case
    no_p = [r for r in rows if not score_case(conn, cfg, tenant_id, r["id"], as_of)["factors"]]
    pct = lambda xs: round(len(xs) / n * 100) if n else None  # noqa: E731
    complete = [r for r in rows if r not in no_q and r not in no_d and r not in no_p]
    return {"進行中": n, "缺報價": len(no_q), "缺報價%": pct(no_q), "缺預計成交日": len(no_d), "缺預計成交日%": pct(no_d),
            "缺機率依據": len(no_p), "缺機率依據%": pct(no_p), "完整": len(complete),
            "完整度%": pct(complete) if n else None,
            "缺漏案件": [{"case_id": r["id"], "案號": r["case_no"], "客戶": r["company_name"],
                      "缺少": "、".join(x for x, ok in (("報價", r in no_q), ("預計成交日", r in no_d),
                                                     ("機率依據", r in no_p)) if ok)}
                     for r in rows if r not in complete]}


def followup_rate(conn, cfg, tenant_id: int, as_of: date, big_amount: int = 1_000_000) -> dict:
    """高價值案件已排定下次跟進的比例（G4-11）：金額取報價，沒有報價取客戶預算。"""
    rows = conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(ACTIVE))
                        + DS.real_sql(), (tenant_id, *ACTIVE)).fetchall()
    big = [r for r in rows if (case_amount(conn, r["id"]) or _budget_value(conn, cfg, tenant_id, r["id"]) or 0) >= big_amount]
    done = [r for r in big if r["next_followup_on"] and r["next_followup_on"] >= as_of.isoformat()]
    return {"高價值案件": len(big), "已排跟進": len(done), "占比%": round(len(done) / len(big) * 100) if big else None,
            "門檻": big_amount, "未排": [{"case_id": r["id"], "案號": r["case_no"], "客戶": r["company_name"],
                                     "負責": r["owner"] or ""} for r in big if r not in done]}


FUNNEL = (("草稿／待送審", ("待送核",)), ("審核中", ("待加簽",)), ("已核准", ("已核准",)), ("已寄出", ("已寄出",)))


def quote_funnel(conn, tenant_id: int) -> list[dict]:
    """報價漏斗（G4-12）：每案只取最新一版，依狀態分階段；簽約另列。金額為含稅。"""
    latest = conn.execute(
        "SELECT q.*, c.stage FROM quotes q JOIN cases c ON c.id=q.case_id WHERE c.tenant_id=? AND q.status!='作廢'"
        + DS.real_sql("c") + " AND q.version=(SELECT MAX(version) FROM quotes q2 WHERE q2.case_id=q.case_id"
        " AND q2.status!='作廢')", (tenant_id,)).fetchall()
    out = []
    for label, sts in FUNNEL:
        rows = [q for q in latest if q["status"] in sts and q["stage"] not in (WON, LOST)]
        out.append({"階段": label, "件數": len(rows), "含稅金額": sum(int(q["total_incl_tax"]) for q in rows)})
    won = [q for q in latest if q["stage"] == WON]
    out.append({"階段": "簽約", "件數": len(won), "含稅金額": sum(int(q["total_incl_tax"]) for q in won)})
    return out


def assignment_effect(conn, tenant_id: int, as_of: date, days: int = 90) -> dict:
    """交辦成效（G4-14、G4-15）：完成率、逾期率、平均回報天數與各負責人處理情形。"""
    since = (as_of - timedelta(days=days)).isoformat()
    rows = [dict(r) for r in conn.execute("SELECT * FROM assignments WHERE tenant_id=? AND created_at>=?",
                                          (tenant_id, since))]
    n = len(rows)
    closed = [r for r in rows if r["status"] == "已結案"]
    late = [r for r in rows if (r["reported_at"] or r["closed_at"] or as_of.isoformat())[:10] > r["due_on"]]
    rep = [(date.fromisoformat(r["reported_at"][:10]) - date.fromisoformat(r["created_at"][:10])).days
           for r in rows if r["reported_at"]]
    per: dict = {}
    for r in rows:
        p = per.setdefault(r["owner"], {"負責人": r["owner"], "交辦": 0, "已結案": 0, "逾期": 0, "進行中": 0})
        p["交辦"] += 1
        p["已結案"] += r["status"] == "已結案"
        p["進行中"] += r["status"] == "進行中"
        p["逾期"] += r in late
    state = ("近 {} 天沒有交辦".format(days) if not n else
             f"{n} 件都還在進行中，尚無完成資料" if not closed and not late else "可計算")     # 空白狀態（G5-09）
    return {"期間": f"近 {days} 天", "交辦數": n, "狀態": state, "完成率%": round(len(closed) / n * 100) if n else None,
            "逾期率%": round(len(late) / n * 100) if n else None,
            "平均回報天數": round(sum(rep) / len(rep), 1) if rep else None, "負責人": list(per.values())}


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
        "平均難度": round(sum((c["complexity"] or 2) for c in cases) / len(cases), 1) if cases else None,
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


def add_receipt(conn, tenant_id: int, bill_id: int, amount: int, on: date, actor: str, note: str = "") -> int:
    """一筆入帳（可分多次）；退款用負數。累計實收不能超過應收，也不能小於 0。"""
    b = conn.execute("SELECT * FROM billing WHERE id=? AND tenant_id=?", (bill_id, tenant_id)).fetchone()
    if b is None:
        raise CaseError("找不到這筆款項")
    if amount == 0:
        raise CaseError("入帳金額不能為 0")
    got = conn.execute("SELECT COALESCE(SUM(amount),0) FROM billing_receipts WHERE bill_id=?", (bill_id,)).fetchone()[0]
    if got + amount > b["amount"]:
        raise CaseError(f"累計實收 {got + amount:,} 會超過應收 {b['amount']:,}")
    if got + amount < 0:
        raise CaseError("退款不能超過已收金額")
    if amount < 0 and not (note or "").strip():
        raise CaseError("退款請填寫原因")
    cur = conn.execute("INSERT INTO billing_receipts (bill_id, amount, on_date, note, created_by) VALUES (?,?,?,?,?)",
                       (bill_id, int(amount), on.isoformat(), note or None, actor))
    total = got + amount
    conn.execute("UPDATE billing SET received_amount=?, received_on=? WHERE id=?",
                 (total, on.isoformat() if total >= b["amount"] else None, bill_id))
    from .cases import log_event
    log_event(conn, tenant_id, b["case_id"], "退款" if amount < 0 else "入帳", actor, item=b["kind"], amount=amount,
              received_total=total, remaining=b["amount"] - total)
    conn.commit()
    return cur.lastrowid


def adjust_billing(conn, tenant_id: int, bill_id: int, kind: str, amount: int, actor: str, reason: str) -> None:
    """折讓或取消（G3-16）：降低應收並留下原因；已收超過新應收的部分須先退款。"""
    b = conn.execute("SELECT * FROM billing WHERE id=? AND tenant_id=?", (bill_id, tenant_id)).fetchone()
    if b is None:
        raise CaseError("找不到這筆款項")
    if kind not in ("折讓", "取消"):
        raise CaseError("調整類型只能是折讓或取消")
    if not (reason or "").strip():
        raise CaseError("請填寫原因")
    new = 0 if kind == "取消" else b["amount"] - int(amount)
    if new < 0 or (kind == "折讓" and amount <= 0):
        raise CaseError("折讓金額需大於 0 且不超過應收")
    got = b["received_amount"] or 0
    if got > new:
        raise CaseError(f"已收 {got:,} 超過調整後應收 {new:,}，請先登錄退款")
    note = f"{b['note'] or ''}｜{kind} {b['amount'] - new:,}：{reason.strip()}".strip("｜")
    conn.execute("UPDATE billing SET amount=?, note=?, received_on=CASE WHEN ?>=? AND ?>0 THEN received_on ELSE NULL END"
                 " WHERE id=?", (new, note[:500], got, new, new, bill_id))
    from .cases import log_event
    log_event(conn, tenant_id, b["case_id"], kind, actor, item=b["kind"], before=b["amount"], after=new, reason=reason.strip())
    conn.commit()


def contract_ledger(conn, tenant_id: int, case_id: int, as_of: date) -> dict:
    """逐筆核對合約、排程、開票、入帳與未收餘額（G3-07）；認列（驗收）與實收日期分開，逾期依到期日另計。"""
    rows, left_total, overdue = [], 0, 0
    q = latest_quote(conn, case_id)
    contract = int(q["total_incl_tax"]) if q is not None else None
    paid = 0
    for b in conn.execute("SELECT * FROM billing WHERE tenant_id=? AND case_id=? ORDER BY due_on, id", (tenant_id, case_id)):
        got = b["received_amount"] or 0
        paid += got
        left = b["amount"] - got
        late = left > 0 and date.fromisoformat(b["due_on"]) < as_of
        overdue += left if late else 0
        left_total += left
        rows.append({"款項": b["kind"], "應收": b["amount"], "到期日": b["due_on"], "驗收（認列）": b["accepted_on"] or "",
                     "開票": f"{b['invoiced_on'] or ''} {b['invoice_no'] or ''}".strip(), "已收": got, "未收": left,
                     "實收日": b["received_on"] or "", "狀態": "逾期" if late else ("已收齊" if left <= 0 else "未到期")})
    scheduled = sum(r["應收"] for r in rows)
    return {"合約金額": contract, "排程合計": scheduled, "已收": paid, "合約未收餘額": (contract - paid) if contract else None,
            "排程未收": left_total, "逾期未收": overdue, "明細": rows,
            "差異": None if contract is None else contract - scheduled}


def receipts(conn, bill_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT on_date AS 日期, amount AS 金額, COALESCE(note,'') AS 說明, created_by AS 登錄人 FROM billing_receipts"
        " WHERE bill_id=? ORDER BY id", (bill_id,))]


def aging(conn, tenant_id: int, as_of: date) -> list[dict]:
    """應收帳齡：依約定到期日分組（未到期、1–30、31–60、61–90、90 天以上）。"""
    out = []
    for r in conn.execute("SELECT b.*, c.company_name, c.case_no FROM billing b JOIN cases c ON c.id=b.case_id"
                          " WHERE b.tenant_id=?", (tenant_id,)):
        left = r["amount"] - (r["received_amount"] or 0)
        if left <= 0:
            continue
        days = (as_of - date.fromisoformat(r["due_on"])).days
        grp = "未到期" if days <= 0 else "1–30 天" if days <= 30 else "31–60 天" if days <= 60 else \
            "61–90 天" if days <= 90 else "90 天以上"
        out.append({"客戶": r["company_name"], "案號": r["case_no"], "款項": r["kind"], "到期日": r["due_on"],
                    "未收": left, "逾期天數": max(0, days), "帳齡": grp})
    order = ["90 天以上", "61–90 天", "31–60 天", "1–30 天", "未到期"]
    return sorted(out, key=lambda x: (order.index(x["帳齡"]), -x["未收"]))


def add_cost(conn, tenant_id: int, case_id: int, item: str, amount: int, on: date, actor: str) -> None:
    from .cases import get_case
    get_case(conn, tenant_id, case_id)
    if not (item or "").strip() or amount <= 0:
        raise CaseError("請填寫成本項目與正數金額")
    conn.execute("INSERT INTO case_costs (tenant_id, case_id, item, amount, on_date, created_by) VALUES (?,?,?,?,?,?)",
                 (tenant_id, case_id, item.strip()[:100], int(amount), on.isoformat(), actor))
    conn.commit()


def settlement(conn, tenant_id: int) -> list[dict]:
    """實際毛利結算：預估成本（報價成本＋管理費）對照實際成本，標出差異與未結項目。"""
    out = []
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage=?", (tenant_id, WON)):
        p = profit_of(conn, c["id"])
        actual = conn.execute("SELECT COALESCE(SUM(amount),0), COUNT(*) FROM case_costs WHERE case_id=?",
                              (c["id"],)).fetchone()
        bills = conn.execute("SELECT COALESCE(SUM(amount),0), COALESCE(SUM(received_amount),0) FROM billing WHERE case_id=?",
                             (c["id"],)).fetchone()
        open_items = []
        if not actual[1]:
            open_items.append("尚未登錄實際成本")
        if bills[0] == 0:
            open_items.append("尚未建立收款排程")
        elif bills[1] < bills[0]:
            open_items.append(f"未收 {bills[0] - bills[1]:,}")
        est = p["成本"]
        out.append({"案號": c["case_no"], "客戶": c["company_name"], "未稅": p["未稅"], "預估成本": est,
                    "實際成本": actual[0] if actual[1] else None,
                    "成本差異": (actual[0] - est) if actual[1] and est is not None else None,
                    "實際毛利": (p["未稅"] - actual[0]) if actual[1] and p["未稅"] else None,
                    "未結項目": "、".join(open_items) or "已結清"})
    return out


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


# ---------- 資料可信度、情境預測、決策追蹤（G3-14、G3-15、G3-17） ----------
def data_quality(conn, cfg, tenant_id: int, as_of: date) -> list[dict]:
    """彙整缺報價、缺成本、缺負責人、缺跟進排程與收款排程的案件，每列連回案件。"""
    out = []
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(ACTIVE)),
                          (tenant_id, *ACTIVE)):
        miss = []
        if not case_amount(conn, c["id"]):
            miss.append("報價")
        q = conn.execute("SELECT cost FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                         (c["id"],)).fetchone()
        if q is not None and int(q["cost"] or 0) <= 0:
            miss.append("成本")
        if not c["owner"] or c["needs_review"]:
            miss.append("正式負責人")
        if not c["next_followup_on"]:
            miss.append("下次跟進")
        if miss:
            out.append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "缺少": "、".join(miss)})
    for c in conn.execute("SELECT c.* FROM cases c WHERE c.tenant_id=? AND c.stage=? AND NOT EXISTS"
                          " (SELECT 1 FROM billing b WHERE b.case_id=c.id)", (tenant_id, WON)):
        out.append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "缺少": "收款排程"})
    return out


SCENARIOS = {"保守": 0.7, "基準": 1.0, "樂觀": 1.2}


def scenarios(exp: dict, excluded: Optional[dict] = None) -> list[dict]:
    """保守／基準／樂觀：成交機率分別 ×0.7、×1、×1.2（上限 100%），列出假設、排除案件與涵蓋率。
    傳入 excluded（排除疑似測試案後的 expected_won）時並列兩個版本（G7-07）；不可估時為 None。"""
    def total(e: dict, k: float) -> Optional[int]:
        if not forecast_state(e)["可估"]:
            return None
        return sum(round(r["含稅"] * min(100, r["成交機率"] * k) / 100) for r in e["明細"])
    fs = forecast_state(exp)
    out = []
    for name, k in SCENARIOS.items():
        row = {"情境": name, "假設": f"成交機率 ×{k}（上限 100%）", "預估": total(exp, k),
               "排除": f"{len(exp['無法估算'])} 件尚無報價", "涵蓋": fs["涵蓋"]}
        if excluded is not None:
            row["排除疑似案後"] = total(excluded, k)
            row["排除後涵蓋"] = forecast_state(excluded)["涵蓋"]
        out.append(row)
    return out


def add_decision(conn, tenant_id: int, title: str, owner: str, expected: str, actor: str, role: str,
                 case_id: Optional[int] = None) -> int:
    if role not in MANAGER_ROLES:
        raise CaseError("只有業務主管或總經理可以記錄決策")
    if not (title or "").strip() or not (expected or "").strip():
        raise CaseError("請填寫決策與預期成果")
    cur = conn.execute("INSERT INTO decisions (tenant_id, case_id, title, owner, expected, created_by) VALUES (?,?,?,?,?,?)",
                       (tenant_id, case_id, title.strip()[:200], owner, expected.strip()[:300], actor))
    conn.commit()
    return cur.lastrowid


def close_decision(conn, tenant_id: int, did: int, actual: str, follow_up: str, actor: str) -> None:
    if not (actual or "").strip():
        raise CaseError("請填寫實際成果")
    conn.execute("UPDATE decisions SET actual=?, follow_up=?, closed_at=datetime('now') WHERE id=? AND tenant_id=?",
                 (actual.strip()[:300], (follow_up or "").strip()[:300] or None, did, tenant_id))
    from .cases import log_event
    log_event(conn, tenant_id, None, "決策結案", actor, decision=did)
    conn.commit()


def decisions_log(conn, tenant_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT d.id, d.created_at AS 日期, d.title AS 決策, d.owner AS 執行人, d.expected AS 預期成果,"
        " COALESCE(d.actual,'') AS 實際成果, COALESCE(d.follow_up,'') AS 後續改善, COALESCE(c.case_no,'') AS 案號,"
        " CASE WHEN d.closed_at IS NULL THEN '追蹤中' ELSE '已結案' END AS 狀態"
        " FROM decisions d LEFT JOIN cases c ON c.id=d.case_id WHERE d.tenant_id=? ORDER BY d.closed_at IS NOT NULL, d.id DESC",
        (tenant_id,))]
