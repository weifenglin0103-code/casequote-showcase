"""案件責任與團隊分工：誰建立、誰記錄、誰正式負責、誰協辦、誰督導；分派、代理、交接都留下歷程。

- 負責狀態：沒有負責人＝未分派；人工核對未完成＝暫定（通常是記錄人）；核對完成＝正式。
- 分派只派給在職業務；每次異動記錄原負責人、新負責人、原因與時間，原本的聯絡紀錄保留在案件上。
- 請假代理：代理期間，原負責人的待辦同時出現在代理人的清單。
- 工作量點數：一般詢價 1、標準報價 2、客製需求 3、跨部門 4、大型專案 5；高風險另加 2。主管可調整每案難度。
"""
from __future__ import annotations

import json
from datetime import date
from typing import Optional

from .cases import ASSIGNABLE_ROLES, CaseError, get_case, log_event, resolve_review

MANAGER_ROLES = ("業務主管", "總經理")
PRIORITIES = ("高", "中", "低")
COMPLEXITY = {1: "一般詢價", 2: "標準報價", 3: "客製需求", 4: "跨部門合作", 5: "大型專案"}
DEFAULT_COMPLEXITY = 2
RISK_BONUS = 2


def _manager(role: str):
    if role not in MANAGER_ROLES:
        raise CaseError("只有業務主管或總經理可以分派案件")


def _sales(conn, tenant_id: int, name: str) -> None:
    r = conn.execute("SELECT role FROM staff WHERE tenant_id=? AND name=? AND active=1", (tenant_id, name)).fetchone()
    if r is None:
        raise CaseError(f"「{name}」不是本公司在職員工")
    if r["role"] not in ASSIGNABLE_ROLES:
        raise CaseError(f"案件只能派給{'或'.join(ASSIGNABLE_ROLES)}，不能派給{r['role']}")


def _record(conn, tenant_id, case_id, kind, frm, to, reason, actor):
    conn.execute("INSERT INTO owner_changes (tenant_id, case_id, kind, from_owner, to_owner, reason, actor)"
                 " VALUES (?,?,?,?,?,?,?)", (tenant_id, case_id, kind, frm, to, reason, actor))


def owner_status(case) -> str:
    if not case["owner"]:
        return "未分派"
    if case["needs_review"]:
        return "暫定"
    return "正式"


def people(conn, tenant_id: int, case_id: int) -> dict:
    """案件相關人：資料建立人、記錄人、暫定或正式負責人、協辦、督導主管。"""
    c = get_case(conn, tenant_id, case_id)
    created = c["created_by"]
    if not created:
        r = conn.execute("SELECT actor FROM events WHERE case_id=? AND kind IN ('建立案件','登錄來源') ORDER BY id LIMIT 1",
                         (case_id,)).fetchone()
        created = r["actor"] if r else ""
    recorder = c["recorder"]
    if not recorder:
        r = conn.execute("SELECT imported_by FROM sources WHERE case_id=? AND imported_by IS NOT NULL AND imported_by!=''"
                         " ORDER BY id LIMIT 1", (case_id,)).fetchone()
        recorder = r["imported_by"] if r else ""
    st = owner_status(c)
    return {"資料建立人": created or "—", "記錄人": recorder or "—",
            "正式負責人": c["owner"] if st == "正式" else "（待核對）",
            "暫定負責人": c["owner"] if st == "暫定" else "—",
            "協辦": "、".join(json.loads(c["assist"] or "[]")) or "—",
            "督導主管": c["supervisor"] or "—", "負責狀態": st,
            "優先順序": c["priority"] or "中", "難度": COMPLEXITY.get(c["complexity"] or DEFAULT_COMPLEXITY, ""),
            "核對期限": c["verify_due"] or "", "預計推進日": c["expected_advance_on"] or "",
            "預計成交日": c["expected_close_on"] or ""}


def confirm_owner(conn, tenant_id: int, case_id: int, owner: str, actor: str, role: str, note: str = "") -> None:
    """主管完成核對並指定正式負責人；原記錄人仍保留可追溯。"""
    _manager(role)
    c = get_case(conn, tenant_id, case_id)
    _sales(conn, tenant_id, owner)
    if c["owner"] and not c["recorder"]:
        conn.execute("UPDATE cases SET recorder=? WHERE id=?", (c["owner"], case_id))
    resolve_review(conn, tenant_id, case_id, actor, owner=owner, note=note)
    conn.execute("UPDATE cases SET supervisor=COALESCE(supervisor, ?), verify_due=NULL WHERE id=?", (actor, case_id))
    _record(conn, tenant_id, case_id, "正式分派", c["owner"], owner, note or "完成人工核對", actor)
    conn.commit()


def set_verify_due(conn, tenant_id: int, case_id: int, due: date, actor: str, role: str) -> None:
    """負責人還沒核對完成：主管先設核對期限，待辦才有期限可追。"""
    _manager(role)
    get_case(conn, tenant_id, case_id)
    conn.execute("UPDATE cases SET verify_due=?, supervisor=COALESCE(supervisor, ?) WHERE id=?",
                 (due.isoformat(), actor, case_id))
    log_event(conn, tenant_id, case_id, "設定核對期限", actor, due=due.isoformat())
    conn.commit()


def assign(conn, tenant_id: int, case_ids: list[int], owner: str, actor: str, role: str, reason: str,
           kind: str = "改派") -> int:
    """單筆或批次分派。回傳實際異動的件數（負責人相同的略過）。"""
    _manager(role)
    if not (reason or "").strip():
        raise CaseError("請填寫分派原因")
    _sales(conn, tenant_id, owner)
    n = 0
    for cid in case_ids:
        c = get_case(conn, tenant_id, cid)
        if c["owner"] == owner and not c["needs_review"]:
            continue
        if c["owner"] and not c["recorder"]:
            conn.execute("UPDATE cases SET recorder=? WHERE id=?", (c["owner"], cid))
        conn.execute("UPDATE cases SET owner=?, needs_review=0, review_note=NULL, verify_due=NULL,"
                     " supervisor=COALESCE(supervisor, ?) WHERE id=?", (owner, actor, cid))
        _record(conn, tenant_id, cid, kind, c["owner"], owner, reason.strip(), actor)
        log_event(conn, tenant_id, cid, "改派負責人", actor, from_owner=c["owner"], to_owner=owner, reason=reason.strip())
        n += 1
    conn.commit()
    return n


def handover(conn, tenant_id: int, from_owner: str, to_owner: str, actor: str, role: str, reason: str) -> int:
    """離職或調職交接：把進行中案件一次轉給新負責人，聯絡紀錄與歷程都留在案件上。"""
    ids = [r["id"] for r in conn.execute("SELECT id FROM cases WHERE tenant_id=? AND owner=? AND stage NOT IN ('簽約','未成交')",
                                         (tenant_id, from_owner))]
    if not ids:
        raise CaseError(f"{from_owner} 沒有進行中的案件")
    return assign(conn, tenant_id, ids, to_owner, actor, role, reason, kind="交接")


def set_details(conn, tenant_id: int, case_id: int, actor: str, role: str, *, assist: Optional[list[str]] = None,
                supervisor: Optional[str] = None, priority: Optional[str] = None, complexity: Optional[int] = None,
                expected_advance_on: Optional[date] = None, expected_close_on: Optional[date] = None) -> None:
    """協辦、督導、優先順序、難度由主管設定；預計推進日與預計成交日負責業務也可以填。"""
    c = get_case(conn, tenant_id, case_id)
    manager_fields = any(v is not None for v in (assist, supervisor, priority, complexity))
    if manager_fields:
        _manager(role)
    elif role not in MANAGER_ROLES and actor != c["owner"]:
        raise CaseError("只有負責業務或主管可以修改")
    if assist is not None:
        for a in assist:
            _sales(conn, tenant_id, a)
        if c["owner"] in assist:
            raise CaseError("負責人不必再列為協辦")
        conn.execute("UPDATE cases SET assist=? WHERE id=?", (json.dumps(assist, ensure_ascii=False), case_id))
        _record(conn, tenant_id, case_id, "協辦", None, "、".join(assist) or "（清除）", "設定協辦", actor)
    if supervisor is not None:
        conn.execute("UPDATE cases SET supervisor=? WHERE id=?", (supervisor or None, case_id))
    if priority is not None:
        if priority not in PRIORITIES:
            raise CaseError("優先順序只能是高、中、低")
        conn.execute("UPDATE cases SET priority=? WHERE id=?", (priority, case_id))
    if complexity is not None:
        if complexity not in COMPLEXITY:
            raise CaseError("難度需為 1 到 5")
        conn.execute("UPDATE cases SET complexity=? WHERE id=?", (complexity, case_id))
    if expected_advance_on is not None:
        conn.execute("UPDATE cases SET expected_advance_on=? WHERE id=?", (expected_advance_on.isoformat(), case_id))
    if expected_close_on is not None:
        conn.execute("UPDATE cases SET expected_close_on=? WHERE id=?", (expected_close_on.isoformat(), case_id))
    log_event(conn, tenant_id, case_id, "更新分工", actor, assist=assist, supervisor=supervisor, priority=priority,
              complexity=complexity, expected_advance_on=expected_advance_on, expected_close_on=expected_close_on)
    conn.commit()


def owner_history(conn, tenant_id: int, case_id: int) -> list[dict]:
    get_case(conn, tenant_id, case_id)
    return [dict(r) for r in conn.execute(
        "SELECT at AS 時間, kind AS 類型, COALESCE(from_owner,'') AS 原負責人, COALESCE(to_owner,'') AS 新負責人,"
        " COALESCE(reason,'') AS 原因, actor AS 操作者 FROM owner_changes WHERE case_id=? ORDER BY id DESC", (case_id,))]


# ---------- 請假代理 ----------
def set_away(conn, tenant_id: int, name: str, from_on: date, to_on: date, delegate: str, actor: str, role: str) -> None:
    _manager(role)
    _sales(conn, tenant_id, delegate)
    if delegate == name:
        raise CaseError("代理人不能是本人")
    if to_on < from_on:
        raise CaseError("結束日不能早於開始日")
    conn.execute("INSERT INTO staff_away (tenant_id, name, from_on, to_on, delegate, set_by) VALUES (?,?,?,?,?,?)",
                 (tenant_id, name, from_on.isoformat(), to_on.isoformat(), delegate, actor))
    log_event(conn, tenant_id, None, "設定代理", actor, name=name, delegate=delegate, from_on=from_on, to_on=to_on)
    conn.commit()


def delegated_to(conn, tenant_id: int, delegate: str, on: date) -> list[str]:
    """今天由 delegate 代理的人。"""
    return [r["name"] for r in conn.execute(
        "SELECT name FROM staff_away WHERE tenant_id=? AND delegate=? AND from_on<=? AND to_on>=?",
        (tenant_id, delegate, on.isoformat(), on.isoformat()))]


def away_list(conn, tenant_id: int, on: date) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT name AS 請假人, from_on AS 開始, to_on AS 結束, delegate AS 代理人 FROM staff_away"
        " WHERE tenant_id=? AND to_on>=? ORDER BY from_on", (tenant_id, on.isoformat()))]


# ---------- 階段停留與看板資訊 ----------
def stage_entered(conn, case, as_of: date) -> date:
    for r in conn.execute("SELECT at, detail FROM events WHERE case_id=? AND kind='階段異動' ORDER BY id DESC", (case["id"],)):
        try:
            if json.loads(r["detail"] or "{}").get("to_stage") == case["stage"]:
                d = date.fromisoformat(r["at"][:10])
                if d <= as_of:
                    return d
                break
        except ValueError:
            continue
    first = case["first_contact_on"] or case["created_at"][:10]
    return min(date.fromisoformat(first[:10]), as_of)


def case_card(conn, cfg, tenant_id: int, case, as_of: date, todos: list[dict] | None = None) -> dict:
    """看板與主管清單用：進入階段日、停留天數、最後聯絡、缺少的必填、預計推進日、金額與成交機率（附依據）。"""
    from .dashboards import case_amount
    from .deal_score import score_case
    entered = stage_entered(conn, case, as_of)
    from .contacts import last_contact_info
    _li = last_contact_info(conn, case["id"])       # 與案件頁、主管進度同一個來源（S4-09）
    last = _li["時間"] if _li else None
    from .cases import needs_breakdown
    nb = needs_breakdown(conn, cfg, tenant_id, case["id"])
    missing = nb["缺漏"] + nb["待確認"] + nb["衝突"]
    sc = score_case(conn, cfg, tenant_id, case["id"], as_of, todos)
    return {"進入階段": entered.isoformat(), "停留天數": (as_of - entered).days,
            "最後聯絡": (last or "")[:10] or "尚無紀錄", "最後聯絡來源": _li["來源"] if _li else "",
            "缺少必填": missing, "必填狀態": nb,
            "必填摘要": "、".join(f"{k} {len(nb[k])}" for k in ("缺漏", "待確認", "衝突") if nb[k]) or "必填都已確認",
            "預計推進日": case["expected_advance_on"] or "", "金額": case_amount(conn, case["id"]),
            "金額依據": "最新報價含稅" if case_amount(conn, case["id"]) else "尚無報價",
            "成交機率": sc["score"], "機率依據": "；".join(sc["factors"]), "負責狀態": owner_status(case)}


# ---------- 工作量 ----------
def workload(conn, cfg, tenant_id: int, as_of: date) -> list[dict]:
    """每位業務：進行中件數、工作量點數、逾期、待辦、案件占比。點數＝難度（預設 2），高風險另加 2。"""
    from .dashboards import _todos
    from .supervision import flags
    fl = flags(conn, tenant_id)
    sales = [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務' AND active=1"
                                             " ORDER BY name", (tenant_id,))]
    rows = {n: {"業務": n, "進行中": 0, "點數": 0, "逾期": 0, "待辦": 0, "等待他人": 0, "協辦": 0} for n in sales}
    active = conn.execute("SELECT * FROM cases WHERE tenant_id=? AND stage NOT IN ('簽約','未成交')", (tenant_id,)).fetchall()
    for c in active:
        pts = (c["complexity"] or DEFAULT_COMPLEXITY) + (RISK_BONUS if fl.get(c["id"], {}).get("high_risk") else 0)
        if c["owner"] in rows:
            rows[c["owner"]]["進行中"] += 1
            rows[c["owner"]]["點數"] += pts
        for a in json.loads(c["assist"] or "[]"):
            if a in rows:
                rows[a]["協辦"] += 1
    for t in _todos(conn, cfg, tenant_id, as_of, None):
        if t["責任人"] in rows and t["分類"] != "等待回覆":
            if waiting_on(t):           # 等企業管理者等他人處理的事項另計，不算個人可執行量（S7-02、M7-13）
                rows[t["責任人"]]["等待他人"] += 1
                continue
            rows[t["責任人"]]["待辦"] += 1
            rows[t["責任人"]]["逾期"] += t["分類"] == "逾期"
    total = sum(r["進行中"] for r in rows.values()) or 1
    for r in rows.values():
        r["案件占比"] = f"{round(r['進行中'] / total * 100)}%"
    return sorted(rows.values(), key=lambda r: -r["點數"])


def waiting_on(t: dict) -> str:
    """待辦是否在等他人處理；回傳等待對象，空字串表示本人可執行。"""
    from .mailer import PREVIEW
    if t.get("狀態") == PREVIEW:
        return "企業管理者"
    if t.get("分類") == "等待回覆" or t.get("狀態") == "等待回覆":
        return "客戶"
    return ""


RESP_TYPES = ("業務", "主管", "企業管理者", "等待客戶", "未分派")


def todo_reconcile(conn, cfg, tenant_id: int, as_of: date) -> dict:
    """待辦對帳（G7-05、M7-13）：全部待辦依當前責任分列業務、主管、企業管理者、等待客戶與未分派，
    逐筆附識別碼（案號＋事件＋責任人），讓主管工作台與團隊表的差額可追到實際任務。"""
    from .dashboards import _todos
    staff = {r["name"]: r["role"] for r in conn.execute("SELECT name, role FROM staff WHERE tenant_id=? AND active=1",
                                                       (tenant_id,))}
    items = []
    for t in _todos(conn, cfg, tenant_id, as_of, None):
        w = waiting_on(t)
        role = staff.get(t["責任人"])
        kind = ("等待客戶" if w == "客戶" else "企業管理者" if w == "企業管理者" else
                "業務" if role == "業務" else "主管" if role in ("業務主管", "總經理") else "未分派")
        items.append({"識別碼": f"{t['案號']}｜{t['事件']}｜{t['責任人']}", "案號": t["案號"], "客戶": t["客戶"],
                      "事件": t["事件"], "當前責任": kind, "責任人": t["責任人"],
                      "案件負責人": t.get("案件負責人", t["責任人"]), "期限": t["期限"] or "無期限", "分類": t["分類"]})
    counts = {k: sum(i["當前責任"] == k for i in items) for k in RESP_TYPES}
    open_n = len(items) - counts["等待客戶"]
    sales_exec = counts["業務"]
    return {"全部": len(items), "需處理": open_n, "分列": counts, "明細": items,
            "說明": (f"需處理 {open_n} 筆＝業務可執行 {sales_exec}＋主管 {counts['主管']}＋等企業管理者 "
                   f"{counts['企業管理者']}＋未分派 {counts['未分派']}（另等待客戶回覆 {counts['等待客戶']} 筆不計）")}


def suggest_owner(conn, cfg, tenant_id: int, as_of: date, exclude: str = "") -> dict | None:
    """分派建議（規則，非 AI 預測）：工作量點數最低、逾期最少的在職業務。資料只有在職業務的現況。"""
    w = [r for r in workload(conn, cfg, tenant_id, as_of) if r["業務"] != exclude]
    if not w:
        return None
    best = min(w, key=lambda r: (r["點數"], r["逾期"], r["待辦"]))
    return {"業務": best["業務"], "依據": f"目前點數 {best['點數']}、逾期 {best['逾期']}、待辦 {best['待辦']}（樣本 {len(w)} 位在職業務）"}


# ---------- 越級介入（G3-02、G3-13） ----------
def intervene(conn, tenant_id: int, case_id: int, actor: str, role: str, how: str, to: str, reason: str,
              impact: str, due: date, today: date) -> int:
    """總經理授權介入：寫明原因與影響，建立交辦並保存原主管、介入者、前後內容。"""
    from . import assignments as AS
    if role != "總經理":
        raise CaseError("只有總經理可以授權介入")
    if not (reason or "").strip():
        raise CaseError("請寫明介入原因")
    c = get_case(conn, tenant_id, case_id)
    open_a = [a for a in AS.listing(conn, tenant_id, today) if a["case_id"] == case_id]
    before = "；".join(f"{a['kind']}「{a['title']}」{a['owner']} {a['status']}" for a in open_a) or "無未結交辦"
    aid = AS.create(conn, tenant_id, case_id, "交辦", f"總經理介入：{reason.strip()[:60]}", to, due, actor, role,
                    detail=f"介入方式：{how}；影響：{(impact or '').strip()}", today=today, allow_duplicate=True)
    cur = conn.execute("INSERT INTO interventions (tenant_id, case_id, actor, original, action, reason, impact, before, after)"
                       " VALUES (?,?,?,?,?,?,?,?,?)",
                       (tenant_id, case_id, actor, c["supervisor"] or "", how, reason.strip(), (impact or "").strip(),
                        before, f"交辦 #{aid} 給 {to}，期限 {due}"))
    log_event(conn, tenant_id, case_id, "總經理介入", actor, how=how, to=to, reason=reason.strip())
    conn.commit()
    return cur.lastrowid


def interventions(conn, tenant_id: int, case_id: Optional[int] = None) -> list[dict]:
    sql = ("SELECT i.at AS 時間, c.case_no AS 案號, i.actor AS 介入者, COALESCE(i.original,'') AS 原主管, i.action AS 方式,"
           " i.reason AS 原因, COALESCE(i.impact,'') AS 影響, i.before AS 介入前, i.after AS 介入後"
           " FROM interventions i LEFT JOIN cases c ON c.id=i.case_id WHERE i.tenant_id=?")
    args: list = [tenant_id]
    if case_id:
        sql += " AND i.case_id=?"
        args.append(case_id)
    return [dict(r) for r in conn.execute(sql + " ORDER BY i.id DESC", args)]


def simulate_move(conn, cfg, tenant_id: int, case_id: int, to: str, as_of: date) -> list[dict]:
    """分派前負荷模擬（M3-14）：並列異動前後的件數與點數；只預覽，不改資料。"""
    from .supervision import flags
    c = get_case(conn, tenant_id, case_id)
    pts = (c["complexity"] or DEFAULT_COMPLEXITY) + (RISK_BONUS if flags(conn, tenant_id).get(case_id, {}).get("high_risk") else 0)
    out = []
    for r in workload(conn, cfg, tenant_id, as_of):
        n, p = r["進行中"], r["點數"]
        if r["業務"] == c["owner"] and c["owner"] != to:
            n, p = n - 1, p - pts
        if r["業務"] == to and c["owner"] != to:
            n, p = n + 1, p + pts
        if (n, p) != (r["進行中"], r["點數"]) or r["業務"] in (to, c["owner"]):
            out.append({"業務": r["業務"], "異動前": f"{r['進行中']} 件／{r['點數']} 點", "異動後": f"{n} 件／{p} 點"})
    return out
