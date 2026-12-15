"""前台第七輪 11～20 項的資料整理（不含畫面）：業務 S7、業務主管 M7、總經理 G7。

原則與前幾輪一致：數字都由程式整理、可追溯；AI 只依整理好的事實寫草稿，採用前要本人確認。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Optional

from . import management as M
from .cases import LOST, STAGES, log_event

# ---------- 個人設定（S7-11、M7-17、G7-11） ----------


def pref(conn, tid: int, user: str, key: str, default=None):
    r = conn.execute("SELECT value FROM user_prefs WHERE tenant_id=? AND user_name=? AND key=?", (tid, user, key)).fetchone()
    if r is None or r["value"] is None:
        return default
    try:
        return json.loads(r["value"])
    except ValueError:
        return default


def set_pref(conn, tid: int, user: str, key: str, value) -> None:
    conn.execute("INSERT INTO user_prefs (tenant_id, user_name, key, value) VALUES (?,?,?,?)"
                 " ON CONFLICT(tenant_id, user_name, key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')",
                 (tid, user, key, json.dumps(value, ensure_ascii=False)))
    conn.commit()


def reset_pref(conn, tid: int, user: str, key: str) -> None:
    conn.execute("DELETE FROM user_prefs WHERE tenant_id=? AND user_name=? AND key=?", (tid, user, key))
    conn.commit()


def layout(conn, tid: int, user: str, key: str, sections: list[str]) -> dict:
    """個人版面：順序與隱藏。新增的區塊自動排在最後；不存在的舊區塊略過。"""
    saved = pref(conn, tid, user, key, {}) or {}
    order = [s for s in saved.get("order", []) if s in sections] + [s for s in sections if s not in saved.get("order", [])]
    hidden = [s for s in saved.get("hidden", []) if s in sections]
    return {"順序": order, "隱藏": hidden, "顯示": [s for s in order if s not in hidden], "自訂": bool(saved)}


def move(order: list[str], name: str, step: int) -> list[str]:
    out = list(order)
    i = out.index(name)
    j = max(0, min(len(out) - 1, i + step))
    out.insert(j, out.pop(i))
    return out


# ---------- 業務 ----------
QUICK = ("今日", "逾期", "待確認", "等待他人", "全部")
CONFIRM_EVENTS = ("需求確認", "更新需求單", "人工核對", "摘要待確認", "可疑來信")


def quick_filter(todos: list[dict], flt: str) -> list[dict]:
    """快速篩選（S7-12）：各篩選與總數用同一份待辦，數字與清單一致。"""
    from .team import waiting_on
    if flt == "今日":
        return [t for t in todos if t["分類"] == "今日"]
    if flt == "逾期":
        return [t for t in todos if t["分類"] == "逾期"]
    if flt == "待確認":
        return [t for t in todos if t["事件"] in CONFIRM_EVENTS or "確認" in t["事件"]]
    if flt == "等待他人":
        return [t for t in todos if waiting_on(t)]
    return list(todos)


def quick_counts(todos: list[dict]) -> dict:
    return {f: len(quick_filter(todos, f)) for f in QUICK}


def case_header(conn, tid: int, case_id: int, todos: list[dict]) -> dict:
    """固定案件摘要（S7-13）：客戶、案號、階段、報價版本與下一步。"""
    c = conn.execute("SELECT * FROM cases WHERE id=? AND tenant_id=?", (case_id, tid)).fetchone()
    q = conn.execute("SELECT version, status FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                     (case_id,)).fetchone()
    mine = [t for t in todos if t["case_id"] == case_id]
    nxt = mine[0]["下一步"] if mine else ("已結案" if c["stage"] in (STAGES[-1], LOST) else "沒有待辦")
    return {"客戶": c["company_name"], "案號": c["case_no"], "階段": c["stage"],
            "報價版本": f"v{q['version']}（{q['status']}）" if q else "尚無報價", "下一步": nxt}


def customer_timeline(conn, tid: int, case_id: int) -> list[dict]:
    """客戶互動時間軸（S7-14）：同一客戶各案件的電話、郵件、會議、來信、報價、補件與附件合併；
    每筆附原始紀錄（資料表＃編號）與補登標示。"""
    from .contacts import is_backfill
    c = conn.execute("SELECT company_name FROM cases WHERE id=? AND tenant_id=?", (case_id, tid)).fetchone()
    ids = [r["id"] for r in conn.execute("SELECT id FROM cases WHERE tenant_id=? AND company_name=?", (tid, c["company_name"]))]
    qs = ",".join("?" * len(ids))
    cno = {r["id"]: r["case_no"] for r in conn.execute(f"SELECT id, case_no FROM cases WHERE id IN ({qs})", ids)}
    out = []
    for r in conn.execute(f"SELECT * FROM contact_logs WHERE case_id IN ({qs})", ids):
        bf = is_backfill(r["contacted_at"], r["created_at"] or "")
        out.append({"時間": r["contacted_at"][:16], "類型": r["channel"], "內容": f"{r['result']}：{r['summary']}",
                    "案號": cno[r["case_id"]], "記錄人": r["actor"], "原始紀錄": f"聯絡紀錄#{r['id']}",
                    "補登": f"是（{(r['created_at'] or '')[:16]} 補登）" if bf else ""})
    for r in conn.execute(f"SELECT * FROM sources WHERE case_id IN ({qs}) AND duplicate_of IS NULL", ids):
        out.append({"時間": str(r["received_on"] or "")[:16], "類型": r["kind"],
                    "內容": (str(r["ref"] or "") + " " + str(r["body"] or "")[:60]).strip(),
                    "案號": cno[r["case_id"]], "記錄人": r["imported_by"] or "", "原始紀錄": f"來源#{r['id']}", "補登": ""})
    for r in conn.execute(f"SELECT * FROM outbox WHERE case_id IN ({qs})", ids):
        out.append({"時間": (r["at"] if "at" in r.keys() else "")[:16], "類型": "寄信",
                    "內容": f"{r['send_type']} v{r['doc_version']}（{r['status']}）", "案號": cno[r["case_id"]],
                    "記錄人": r["actor"], "原始紀錄": f"寄送#{r['id']}", "補登": ""})
    for r in conn.execute(f"SELECT * FROM events WHERE case_id IN ({qs}) AND (kind LIKE '報價%' OR kind IN"
                          " ('建立報價版本','客戶回應報價','寄出補件信','記錄客戶回覆','採用溝通摘要'))", ids):
        out.append({"時間": r["at"][:16], "類型": "報價" if "報價" in r["kind"] else "補件" if "補件" in r["kind"]
                    else r["kind"], "內容": r["kind"], "案號": cno[r["case_id"]], "記錄人": r["actor"],
                    "原始紀錄": f"異動#{r['id']}", "補登": ""})
    for r in conn.execute(f"SELECT * FROM followups WHERE case_id IN ({qs})", ids):
        out.append({"時間": r["sent_on"], "類型": "補件", "內容": "補件信" + ("（已回覆 " + r["resolved_on"] + "）"
                                                                       if r["resolved_on"] else "（等待回覆）"),
                    "案號": cno[r["case_id"]], "記錄人": "", "原始紀錄": f"補件#{r['id']}", "補登": ""})
    return sorted(out, key=lambda r: r["時間"], reverse=True)


def recent_cases(conn, tid: int, user: str, todos: list[dict], owner_only: Optional[str] = None) -> dict:
    """最近使用案件（S7-16）：最近開啟、收藏、尚未完成；附原案號與最新版本，避免從舊紀錄誤開新案。"""
    from .insights import marks
    mk = marks(conn, tid, user, owner_only)

    def ver(cid):
        q = conn.execute("SELECT version, status FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                         (cid,)).fetchone()
        return f"v{q['version']}（{q['status']}）" if q else "尚無報價"

    def row(r):
        return {"case_id": r["case_id"], "案號": r["case_no"], "客戶": r["company_name"], "最新版本": ver(r["case_id"])}
    open_ids = []
    for t in todos:
        if t["case_id"] not in open_ids:
            open_ids.append(t["case_id"])
    unfinished = []
    for cid in open_ids[:8]:
        c = conn.execute("SELECT id AS case_id, case_no, company_name FROM cases WHERE id=?", (cid,)).fetchone()
        unfinished.append({**row(c), "待辦": sum(t["case_id"] == cid for t in todos)})
    return {"最近開啟": [row(r) for r in mk["最近"]], "收藏": [row(r) for r in mk["收藏"]], "尚未完成": unfinished}


def drafts(conn, tid: int, user: str) -> list[dict]:
    """草稿復原中心（S7-18）：報價試算自動保存、資料摘要草稿、未確認的需求建議值；依案號與版本復原，
    復原只會建立新版本，不覆寫已核准內容。"""
    out = []
    for r in conn.execute("SELECT d.case_id, d.saved_at, c.case_no, c.company_name FROM quote_drafts d JOIN cases c"
                          " ON c.id=d.case_id WHERE c.tenant_id=? AND d.actor=? ORDER BY d.saved_at DESC", (tid, user)):
        q = conn.execute("SELECT version, status FROM quotes WHERE case_id=? AND status!='作廢' ORDER BY version DESC LIMIT 1",
                         (r["case_id"],)).fetchone()
        out.append({"case_id": r["case_id"], "類型": "報價試算（自動保存）", "案號": r["case_no"], "客戶": r["company_name"],
                    "時間": r["saved_at"], "版本": f"將建立 v{(q['version'] if q else 0) + 1}" + (
                        f"；v{q['version']} {q['status']} 不受影響" if q else ""), "頁面": "報價試算"})
    for r in conn.execute("SELECT d.case_id, d.title, d.updated_at, c.case_no, c.company_name FROM case_digests d"
                          " JOIN cases c ON c.id=d.case_id WHERE d.tenant_id=? AND d.created_by=? AND d.status='草稿'",
                          (tid, user)):
        out.append({"case_id": r["case_id"], "類型": "資料摘要（草稿）", "案號": r["case_no"], "客戶": r["company_name"],
                    "時間": r["updated_at"], "版本": f"「{r['title']}」", "頁面": "資料摘要"})
    for r in conn.execute("SELECT c.id AS case_id, c.case_no, c.company_name, COUNT(DISTINCT x.field) AS n FROM candidates x"
                          " JOIN cases c ON c.id=x.case_id WHERE c.tenant_id=? AND c.owner=? AND NOT EXISTS"
                          " (SELECT 1 FROM requirements q WHERE q.case_id=x.case_id AND q.field=x.field)"
                          " GROUP BY c.id", (tid, user)):
        out.append({"case_id": r["case_id"], "類型": "需求確認（中斷）", "案號": r["case_no"], "客戶": r["company_name"],
                    "時間": "", "版本": f"{r['n']} 個建議值未確認", "頁面": "需求確認與補件"})
    return out


def comms_facts(conn, tid: int, case_id: int, limit: int = 30) -> dict:
    """AI 溝通摘要（S7-19）的事實：每筆事件附編號，AI 的每項結論都要引用事件編號。"""
    ev = []
    for r in conn.execute("SELECT id, contacted_at, channel, result, summary FROM contact_logs WHERE case_id=?"
                          " ORDER BY contacted_at DESC LIMIT ?", (case_id, limit)):
        ev.append({"事件": f"C{r['id']}", "時間": r["contacted_at"][:16], "類型": r["channel"],
                   "內容": f"{r['result']}：{r['summary']}"[:300]})
    for r in conn.execute("SELECT id, received_on, kind, body FROM sources WHERE case_id=? AND duplicate_of IS NULL"
                          " AND COALESCE(suspicious,0)=0 ORDER BY id DESC LIMIT ?", (case_id, limit)):
        ev.append({"事件": f"S{r['id']}", "時間": str(r["received_on"] or "")[:16], "類型": r["kind"],
                   "內容": str(r["body"] or "")[:400]})
    return {"案件": case_id, "事件": ev, "缺項": [] if ev else ["聯絡紀錄或來信（沒有可摘要的溝通）"]}


def cited_ok(text: str, facts: dict) -> tuple[bool, list[str]]:
    """檢查 AI 摘要引用的事件都存在；沒有引用或引用不存在的編號都不可採用。"""
    import re
    ids = {e["事件"] for e in facts.get("事件", [])}
    refs = re.findall(r"[CS]\d+", text or "")
    bad = sorted({r for r in refs if r not in ids})
    return bool(refs) and not bad, bad


def adopt_summary(conn, tid: int, case_id: int, actor: str, text: str, facts: dict) -> None:
    from .cases import CaseError
    ok, bad = cited_ok(text, facts)
    if not ok:
        raise CaseError("摘要的結論沒有附原始事件，或引用了不存在的事件" + (f"（{'、'.join(bad)}）" if bad else "")
                        + "，不能採用")
    log_event(conn, tid, case_id, "採用溝通摘要", actor, text=text[:1500])
    conn.commit()


STAGE_W = {s: i for i, s in enumerate(STAGES)}


def daily_plan(todos: list[dict], as_of: date) -> dict:
    """每日規劃（S7-20）：依期限、階段與客戶回覆排序，每項寫出排序原因；等待他人的另列。"""
    from .team import waiting_on
    plan, waiting = [], []
    for t in todos:
        if waiting_on(t):
            waiting.append({**t, "等待": waiting_on(t)})
            continue
        why, score = [], 0
        if t["分類"] == "逾期":
            score += 100 + t.get("逾期天數", 0)
            why.append(f"已逾期 {t.get('逾期天數', 0)} 天")
        elif t["分類"] == "今日":
            score += 80
            why.append("今天到期")
        elif t["分類"] == "未來3天":
            score += 50
            why.append(f"{t['期限']} 到期")
        else:
            why.append("沒有期限")
        if t["事件"] in ("更新需求單", "記錄客戶回覆") or "回覆" in (t.get("原因") or ""):
            score += 30
            why.append("客戶已回覆，等你更新")
        if t["事件"] in ("報價核准", "正式寄送", "寄送報價"):
            score += 20
            why.append("報價階段，影響成交時程")
        plan.append({**t, "_score": score, "排序原因": "；".join(why)})
    plan.sort(key=lambda t: (-t["_score"], t["期限"] or "9999"))
    for i, t in enumerate(plan, 1):
        t["順序"] = i
        t.pop("_score")
    return {"今日規劃": plan, "等待他人": waiting, "基準日": as_of.isoformat()}


# ---------- 業務主管 ----------
CENTER = ("待核准", "重大異常", "待複核", "待分派")


def decision_center(conn, cfg, tid: int, me: dict, as_of: date) -> dict:
    """決策中心（M7-11）：待核准、重大異常、待複核、待分派集中；同案多事項合併並保留每項原因。"""
    from . import assignments as AS
    raw = M.decision_list(conn, cfg, tid, me, as_of)
    groups: dict = {k: [] for k in CENTER}
    for d in M.merge_by_case(raw):
        k = "待核准" if d["類型"] == "待我核准" else ("重大異常" if d.get("嚴重度", 0) >= 3 or d.get("層級") == "重大異常"
                                                   else None)
        if k:
            groups[k].append({"case_id": d.get("case_id"), "案號": d["案號"], "客戶": d["客戶"], "事項數": d["項目數"],
                              "原因": d["事項"], "金額": d.get("金額"), "期限": d.get("期限") or ""})
    for a in AS.listing(conn, tid, as_of):
        if a["status"] == "待複核":
            groups["待複核"].append({"case_id": a["case_id"], "案號": a["case_no"] or "", "客戶": a["company_name"] or "",
                                   "事項數": 1, "原因": [f"{a['kind']}「{a['title']}」{a['owner']} 已回報"],
                                   "金額": a["impact"], "期限": a["due_on"], "assignment_id": a["id"]})
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage NOT IN (?,?) AND (owner IS NULL OR owner=''"
                          " OR needs_review=1)", (tid, STAGES[-1], LOST)):
        groups["待分派"].append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "事項數": 1,
                               "原因": ["尚未指定負責人" if not c["owner"] else f"暫定 {c['owner']}，待主管核對正式負責人"],
                               "金額": None, "期限": c["verify_due"] or ""})
    return groups


def heatmap(conn, cfg, tid: int, as_of: date, days: int = 10) -> dict:
    """工作負荷熱力圖（M7-14）：人員 × 日期的待辦數；逾期另成一欄，無期限另計。"""
    from .dashboards import _todos
    sales = [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND active=1 AND role IN"
                                             " ('業務','業務主管') ORDER BY role DESC, name", (tid,))]
    cols = ["逾期"] + [(as_of + timedelta(days=i)).isoformat() for i in range(days)] + ["無期限"]
    grid = {n: {c: [] for c in cols} for n in sales}
    for t in _todos(conn, cfg, tid, as_of, None):
        if t["責任人"] not in grid or t["分類"] == "等待回覆":
            continue
        col = ("逾期" if t["分類"] == "逾期" else "無期限" if not t["期限"] else t["期限"][:10])
        if col in grid[t["責任人"]]:
            grid[t["責任人"]][col].append(t)
    return {"人員": sales, "欄": cols, "格": grid}


def opportunity_board(conn, cfg, tid: int, as_of: date, big: int = 1_000_000) -> dict:
    """商機看板（M7-15）：高價值案件依階段分欄，分開列客戶預算與已核准報價，附風險。"""
    from .dashboards import case_amount
    from . import datascope as DS
    risk = {}
    for s in M.risk_signals(conn, cfg, tid, as_of):
        if s.get("case_id"):
            risk.setdefault(s["case_id"], []).append(s["訊號"])
    cols: dict = {s: [] for s in M.ACTIVE}
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(M.ACTIVE))
                          + DS.real_sql(), (tid, *M.ACTIVE)):
        q = case_amount(conn, c["id"])
        b = M._budget_value(conn, cfg, tid, c["id"])
        if max(q or 0, b or 0) < big:
            continue
        cols[c["stage"]].append({"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"], "負責": c["owner"] or "未指定",
                                 "客戶預算": b, "已核准報價": q, "風險": "、".join(risk.get(c["id"], [])) or "無"})
    return {"門檻": big, "欄": cols}


def shortcuts(role: str, case: Optional[dict]) -> list[tuple[str, str]]:
    """主管快捷列（M7-16）：依職權與案件狀態顯示適用操作。回傳（按鈕文字, 動作代碼）。"""
    out = [("新增交辦", "assign")]
    if case is None:
        return out
    if not case.get("owner") or case.get("needs_review"):
        out.append(("指定負責人", "owner"))
    else:
        out.append(("改派", "owner"))
    out.append(("提醒負責業務", "remind"))
    if case.get("_review"):
        out.append(("複核回報", "review"))
    out.append(("檢視案件", "open"))
    if role == "總經理":
        out.append(("要求主管回報", "intervene"))
    return out


def assign_facts(conn, cfg, tid: int, case_id: int, as_of: date) -> dict:
    """AI 分派建議（M7-18）：每位業務的成交經驗、同客戶與同產業經驗、工作量點數、逾期、本案難度與客戶需求。"""
    from .team import workload
    c = conn.execute("SELECT * FROM cases WHERE id=? AND tenant_id=?", (case_id, tid)).fetchone()
    wl = {r["業務"]: r for r in workload(conn, cfg, tid, as_of)}
    people = []
    for n, w in wl.items():
        won = conn.execute("SELECT COUNT(*) FROM cases WHERE tenant_id=? AND owner=? AND stage=?", (tid, n, STAGES[-1])).fetchone()[0]
        same = conn.execute("SELECT COUNT(*) FROM cases WHERE tenant_id=? AND owner=? AND company_name=? AND id!=?",
                            (tid, n, c["company_name"], case_id)).fetchone()[0]
        score = won * 2 + same * 3 - w["點數"] - w["逾期"] * 2
        people.append({"業務": n, "成交件數": won, "同客戶經驗": same, "工作量點數": w["點數"], "逾期": w["逾期"],
                       "待辦": w["待辦"], "規則分數": score,
                       "原因": f"成交 {won} 件×2＋同客戶 {same} 件×3－點數 {w['點數']}－逾期 {w['逾期']}×2"})
    people.sort(key=lambda p: -p["規則分數"])
    return {"案件": {"案號": c["case_no"], "客戶": c["company_name"], "階段": c["stage"],
                   "難度": c["complexity"] or 2, "目前負責": c["owner"] or "未指定"},
            "候選人": people, "規則": "成交經驗×2＋同客戶經驗×3－工作量點數－逾期×2；主管可調整或不採用",
            "缺項": [] if people else ["在職業務"]}


REPORT_CHECKS = (("身分核實", ("核實", "登記", "身分", "確認窗口", "致電")), ("折扣處理", ("折扣", "折讓", "優惠", "價格")),
                 ("客戶聯絡", ("聯絡", "電話", "來電", "信件", "回覆", "會議")), ("處理結果", ("結果", "已", "完成", "同意", "拒絕")),
                 ("下次跟進", ("下次", "下週", "跟進", "再聯絡", "/", "月", "日")))


def report_check(conn, tid: int, assignment_id: int) -> dict:
    """AI 回報檢查（M7-19）：先用規則比對交辦要求與回報，列出可能缺漏並附原文；不自動判定結案。"""
    a = conn.execute("SELECT * FROM assignments WHERE id=? AND tenant_id=?", (assignment_id, tid)).fetchone()
    req = f"{a['title']}\n{a['detail'] or ''}"
    rep = a["report"] or ""
    rows = []
    for name, kws in REPORT_CHECKS:
        asked = any(k in req for k in kws) or name in ("處理結果", "下次跟進")
        if not asked:
            continue
        got = any(k in rep for k in kws)
        rows.append({"項目": name, "交辦要求": "是", "回報提到": "有" if got else "未見", "需補充": not got})
    return {"交辦": {"標題": a["title"], "要求原文": req.strip(), "負責": a["owner"], "期限": a["due_on"]},
            "回報原文": rep, "逐項": rows, "缺漏": [r["項目"] for r in rows if r["需補充"]],
            "說明": "規則比對只看關鍵字，主管要對照原文判斷；系統不會自動結案",
            "缺項": [] if rep else ["回報內容（負責人尚未回報）"]}


def team_report_facts(conn, cfg, tid: int, as_of: date, days: int = 30) -> dict:
    """AI 團隊報告（M7-20）：統計期間、資料範圍與缺漏一併標明。"""
    from .ai_insights import team_facts
    start = as_of - timedelta(days=days)
    won = M.won_cases(conn, tid, start, as_of)
    stuck = []
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(M.ACTIVE)),
                          (tid, *M.ACTIVE)):
        stuck.append(c["stage"])
    by_stage = {s: stuck.count(s) for s in M.ACTIVE}
    ae = M.assignment_effect(conn, tid, as_of)
    tf = team_facts(conn, cfg, tid, as_of)
    fs = M.forecast_state(M.expected_won(conn, cfg, tid, as_of))
    gaps = []
    if not fs["可估"]:
        gaps.append("預估成交無法估算（缺核准報價）")
    return {"統計期間": f"{start} 至 {as_of}", "資料範圍": "本公司正式案件（不含測試、展示）",
            "成交": {"件數": len(won), "含稅金額": sum(w["含稅"] for w in won)},
            "成交瓶頸（各階段進行中件數）": by_stage, "跟進效率": {k: ae[k] for k in ("交辦數", "完成率%", "逾期率%", "平均回報天數")},
            "團隊": tf.get("團隊", tf), "預測涵蓋": fs["涵蓋"], "資料缺漏": gaps, "缺項": []}


# ---------- 總經理 ----------
def completeness(conn, cfg, tid: int, as_of: date) -> dict:
    """完整度儀表板（G7-13）：報價、成交日、正式負責人、下次跟進的完整率，逐項附分母與未完成案件。"""
    from . import datascope as DS
    from .dashboards import case_amount
    rows = conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(M.ACTIVE))
                        + DS.real_sql(), (tid, *M.ACTIVE)).fetchall()
    checks = {"報價": lambda c: bool(case_amount(conn, c["id"])),
              "預計成交日": lambda c: bool(c["expected_close_on"]),
              "正式負責人": lambda c: bool(c["owner"]) and not c["needs_review"],
              "下次跟進": lambda c: bool(c["next_followup_on"]) and c["next_followup_on"] >= as_of.isoformat()}
    out = []
    for k, fn in checks.items():
        miss = [c for c in rows if not fn(c)]
        n = len(rows)
        out.append({"項目": k, "完成": n - len(miss), "分母": n,
                    "完整率": f"{round((n - len(miss)) / n * 100)}%" if n else "沒有進行中案件",
                    "未完成案件": [{"case_id": c["id"], "案號": c["case_no"], "客戶": c["company_name"]} for c in miss]})
    return {"進行中案件": len(rows), "項目": out}


def manager_responsibility(conn, tid: int, as_of: date) -> list[dict]:
    """主管責任表（G7-14）：未完成決策、逾期交辦與改善進度；分待主管回報與待總經理驗收。"""
    from . import assignments as AS
    mgrs = [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND active=1 AND role='業務主管'", (tid,))]
    out = []
    for m in mgrs:
        dec = [d for d in M.decisions_log(conn, tid) if d["執行人"] == m and d["狀態"] == "追蹤中"]
        own = [a for a in AS.listing(conn, tid, as_of) if a["owner"] == m]
        made = [a for a in AS.listing(conn, tid, as_of) if a["created_by"] == m]
        out.append({"主管": m, "未完成決策": len(dec), "待主管回報": sum(a["status"] == "進行中" for a in own),
                    "逾期": sum(a["逾期天數"] > 0 for a in own + made),
                    "待總經理驗收": sum(a["status"] == "待複核" for a in own),
                    "改善進度": f"已結 {sum(1 for d in M.decisions_log(conn, tid) if d['執行人'] == m and d['狀態'] == '已結案')}"
                    f"／{sum(1 for d in M.decisions_log(conn, tid) if d['執行人'] == m)} 項決策",
                    "明細": [f"決策：{d['決策']}" for d in dec] + [f"{a['kind']}：{a['title']}（{a['status']}，期限 {a['due_on']}）"
                                                             for a in own]})
    return out


def anomaly_panel(conn, cfg, tid: int, me: dict, as_of: date) -> list[dict]:
    """重大異常面板（G7-15）：風險摘要、歷史處理、決策與交辦同頁，附責任人與時間。"""
    from . import assignments as AS
    from .admin_ops import local_time
    items = [d for d in M.merge_by_case(M.decision_list(conn, cfg, tid, me, as_of))
             if d.get("層級") == "重大異常" or d.get("嚴重度", 0) >= 3]
    out = []
    for d in items:
        cid = d.get("case_id")
        hist = [f"{local_time(r['at'])} {r['actor']} {r['kind']}" for r in conn.execute(
            "SELECT at, actor, kind FROM events WHERE case_id=? ORDER BY id DESC LIMIT 6", (cid,))] if cid else []
        dec = [f"{x['決策']}（{x['執行人']}，{x['狀態']}）" for x in M.decisions_log(conn, tid) if x["案號"] == d["案號"]]
        asg = [f"{a['kind']}「{a['title']}」{a['owner']}，{a['status']}，期限 {a['due_on']}"
               for a in AS.listing(conn, tid, as_of, open_only=False) if a["case_id"] == cid] if cid else []
        out.append({"case_id": cid, "案號": d["案號"], "客戶": d["客戶"], "風險摘要": d["事項"],
                    "金額": d.get("金額"), "金額意義": d.get("金額意義", ""), "負責主管": d.get("負責主管", ""),
                    "歷史處理": hist, "決策": dec, "交辦": asg,
                    "操作影響": "交辦主管會建立交辦並通知；要求查核會記錄在案件歷程；持續追蹤只留紀錄不通知"})
    return out


def approval_timeline(conn, tid: int, case_id: int) -> list[dict]:
    """報價簽核時間軸（G7-16）：依版本列出送審、退回、改價、加簽、核准，分清各版的退回原因與核准意見。"""
    from .quotes import status_trail
    by: dict = {}
    for r in reversed(status_trail(conn, tid, case_id)):
        by.setdefault(r["版本"] or "—", []).append(r)
    out = []
    for v, rows in by.items():
        q = conn.execute("SELECT price_ex_tax, total_incl_tax FROM quotes WHERE case_id=? AND version=?",
                         (case_id, int(v[1:]) if v.startswith("v") else -1)).fetchone()
        out.append({"版本": v, "未稅": q["price_ex_tax"] if q else None,
                    "步驟": [{"時間": r["時間"], "動作": r["動作"], "操作者": r["操作者"], "關卡": r["關卡"],
                            "狀態": r["異動後狀態"], "意見或原因": r["理由"] or ("（空白）" if "核准" in r["動作"] else "")}
                           for r in rows]})
    return out


def snapshot_forecast(conn, cfg, tid: int, as_of: date) -> int:
    """保存當日預測快照（G7-18 的對照基礎）：同一基準日只存一次。"""
    if conn.execute("SELECT 1 FROM forecast_snapshots WHERE tenant_id=? AND as_of=? LIMIT 1", (tid, as_of.isoformat())).fetchone():
        return 0
    exp = M.expected_won(conn, cfg, tid, as_of)
    for r in exp["明細"]:
        conn.execute("INSERT INTO forecast_snapshots (tenant_id, as_of, case_id, amount, probability, expected)"
                     " VALUES (?,?,?,?,?,?)", (tid, as_of.isoformat(), r["case_id"], r["含稅"], r["成交機率"], r["預估"]))
    conn.commit()
    return len(exp["明細"])


def backtest(conn, tid: int, as_of: date) -> list[dict]:
    """回溯估算：已結案（簽約或未成交）且曾有核准報價的案件，以「當時」的核准報價 × 當時階段的規則基準機率，
    對照實際結果。這是用現行規則回推，不是當時實際做過的預測。"""
    from . import datascope as DS
    from .deal_score import BASE
    out = []
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (?,?)" + DS.real_sql(), (tid, STAGES[-1], LOST)):
        q = conn.execute("SELECT * FROM quotes WHERE case_id=? AND status IN ('已核准','已寄出') ORDER BY version DESC LIMIT 1",
                         (c["id"],)).fetchone()
        if q is None:
            continue
        when = str(q["sent_on"] or q["quote_date"] or q["created_at"])[:10]
        if when > as_of.isoformat():
            continue
        stage = "提案"
        for e in conn.execute("SELECT detail, at FROM events WHERE case_id=? AND kind='階段異動' AND substr(at,1,10)<=?"
                              " ORDER BY id", (c["id"], when)):
            to = json.loads(e["detail"] or "{}").get("to_stage")
            if to in BASE:
                stage = to
        p = BASE.get(stage, 35)
        amt = int(q["total_incl_tax"])
        out.append({"報價日": when, "案號": c["case_no"], "當時階段": stage, "規則機率": p, "回溯預估": round(amt * p / 100),
                    "結果": "成交" if c["stage"] == STAGES[-1] else "未成交",
                    "實際": amt if c["stage"] == STAGES[-1] else 0})
    return out


def bias_facts(conn, tid: int, as_of: date) -> dict:
    """AI 預測偏差（G7-18）：
    1. 每日預測快照：同一批案件的當時預測與最終結果（從開始保存快照後才有）；
    2. 回溯估算：已結案案件以當時核准報價套現行規則回推，立即可對照，但標明不是當時實際的預測。
    兩者都沒有樣本時揭露資料不足。"""
    rows = []
    for r in conn.execute("SELECT s.*, c.case_no, c.stage FROM forecast_snapshots s JOIN cases c ON c.id=s.case_id"
                          " WHERE s.tenant_id=? AND s.as_of<? ORDER BY s.as_of", (tid, as_of.isoformat())):
        result = "成交" if r["stage"] == STAGES[-1] else "未成交" if r["stage"] == LOST else "進行中"
        rows.append({"預測日": r["as_of"], "案號": r["case_no"], "預估": r["expected"], "機率": r["probability"],
                     "結果": result, "實際": r["amount"] if result == "成交" else 0})
    closed = [r for r in rows if r["結果"] != "進行中"]
    bt = backtest(conn, tid, as_of)
    pred, act = sum(r["預估"] for r in closed), sum(r["實際"] for r in closed)
    bp, ba = sum(r["回溯預估"] for r in bt), sum(r["實際"] for r in bt)
    hit = [r for r in bt if (r["規則機率"] >= 50) == (r["結果"] == "成交")]
    gaps = [] if (closed or bt) else ["已結案且有核准報價的案件（沒有可對照的樣本）"]
    return {"快照": {"筆數": len(rows), "已結案對照": len(closed), "預估合計": pred, "實際合計": act,
                   "偏差": act - pred if closed else None, "明細": closed[:30],
                   "說明": "每日預測快照，只比對同一批案件；進行中案件不列入"},
            "回溯估算": {"件數": len(bt), "回溯預估合計": bp, "實際合計": ba, "偏差": ba - bp if bt else None,
                     "方向一致率": f"{round(len(hit) / len(bt) * 100)}%" if bt else None, "明細": bt[:30],
                     "說明": "以當時核准報價 × 當時階段的規則基準機率回推；不是當時實際做過的預測，只供檢驗規則"},
            "樣本提醒": "樣本少於 10 件時，偏差只能當參考" if 0 < len(closed) + len(bt) < 10 else "",
            "缺項": gaps}


def risk_facts(conn, cfg, tid: int, as_of: date, days: int = 30) -> dict:
    """AI 風險預警（G7-19）：商機流失、毛利下降、回款延遲，附異常來源與對照期間。"""
    from . import datascope as DS
    cur0, prev0 = as_of - timedelta(days=days), as_of - timedelta(days=days * 2)

    def margin(a, b):
        xs = [r["m"] for r in conn.execute(
            "SELECT (q.price_ex_tax - q.cost) * 100.0 / q.price_ex_tax AS m FROM quotes q JOIN cases c ON c.id=q.case_id"
            " WHERE c.tenant_id=? AND q.price_ex_tax>0 AND q.status IN ('已核准','已寄出') AND substr(q.created_at,1,10)"
            " BETWEEN ? AND ?" + DS.real_sql("c"), (tid, a.isoformat(), b.isoformat()))]
        return (round(sum(xs) / len(xs), 1), len(xs)) if xs else (None, 0)
    mc, nc = margin(cur0, as_of)
    mp, np_ = margin(prev0, cur0)
    stale = []
    from .contacts import last_contact
    for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage IN (%s)" % ",".join("?" * len(M.ACTIVE))
                          + DS.real_sql(), (tid, *M.ACTIVE)):
        lc = last_contact(conn, c["id"])
        if not lc or lc[:10] < (as_of - timedelta(days=14)).isoformat():
            stale.append({"案號": c["case_no"], "客戶": c["company_name"], "最後聯絡": (lc or "無紀錄")[:10]})
    late = [dict(r) for r in conn.execute(
        "SELECT c.case_no AS 案號, b.kind AS 款項, b.amount - COALESCE(b.received_amount,0) AS 未收, b.due_on AS 到期日"
        " FROM billing b JOIN cases c ON c.id=b.case_id WHERE b.tenant_id=? AND b.due_on<? AND"
        " COALESCE(b.received_amount,0)<b.amount", (tid, as_of.isoformat()))]
    gaps = []
    if nc == 0 or np_ == 0:
        gaps.append("毛利對照（其中一期沒有核准報價）")
    return {"對照期間": {"本期": f"{cur0}～{as_of}", "前期": f"{prev0}～{cur0}"},
            "商機流失訊號（14 天未聯絡）": stale, "毛利": {"本期平均%": mc, "本期件數": nc, "前期平均%": mp, "前期件數": np_},
            "回款延遲": late, "缺項": [] if (stale or late or nc) else ["進行中案件、報價或收款資料"], "資料缺漏": gaps}


def decision_effect_facts(conn, cfg, tid: int, as_of: date, window: int = 14) -> dict:
    """AI 決策成效（G7-20）：每項決策前後各 N 天的逾期待辦與交辦完成數，並列同期其他變動，避免把相關當成因果。"""
    out = []
    for d in M.decisions_log(conn, tid):
        day = date.fromisoformat(d["日期"][:10])
        a0, a1 = (day - timedelta(days=window)).isoformat(), day.isoformat()
        b1 = min(as_of, day + timedelta(days=window)).isoformat()

        def n(sql, x, y):
            return conn.execute(sql, (tid, x, y)).fetchone()[0]
        done_sql = "SELECT COUNT(*) FROM assignments WHERE tenant_id=? AND closed_at BETWEEN ? AND ?"
        won_sql = ("SELECT COUNT(*) FROM events WHERE tenant_id=? AND kind='階段異動' AND detail LIKE '%簽約%'"
                   " AND at BETWEEN ? AND ?")         # 階段異動的 detail 含 to_stage
        other = [r["kind"] for r in conn.execute(
            "SELECT DISTINCT kind FROM events WHERE tenant_id=? AND at BETWEEN ? AND ? AND kind IN"
            " ('改派','交接','調整業績目標','總經理介入','核准報價')", (tid, a1, b1))]
        out.append({"決策": d["決策"], "日期": d["日期"][:10], "狀態": d["狀態"],
                    "決策前": {"交辦結案": n(done_sql, a0, a1), "簽約": n(won_sql, a0, a1)},
                    "決策後": {"交辦結案": n(done_sql, a1, b1), "簽約": n(won_sql, a1, b1)},
                    "同期其他變動": other or ["無紀錄"], "觀察天數": (date.fromisoformat(b1) - day).days})
    return {"窗口": f"決策前後各 {window} 天", "決策": out,
            "提醒": "前後差異可能來自同期其他變動，只能當作相關，不能直接當成因果",
            "缺項": [] if out else ["決策紀錄（尚未記錄任何決策）"]}
