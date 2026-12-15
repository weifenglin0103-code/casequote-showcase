"""交辦與風險追蹤：每筆都有負責人、要求、期限；業務回報後由主管接受結案或退回補充。

- 交辦：主管要求業務回報（例如「說明停滯原因」）。
- 風險：異常事項（大額報價即將失效、重要客戶久未聯絡…），可填影響金額。
- 逾期未結案的風險會升級到總經理的決策清單；主管確認結果後才算結案，處理歷程全部保留。
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from .cases import CaseError, get_case, log_event

KINDS = ("交辦", "風險")
HELP = "求助"
MANAGER_ROLES = ("業務主管", "總經理")


def _log(conn, aid, actor, action, note=""):
    conn.execute("INSERT INTO assignment_log (assignment_id, actor, action, note) VALUES (?,?,?,?)",
                 (aid, actor, action, note or None))


def get(conn, tenant_id: int, aid: int):
    r = conn.execute("SELECT * FROM assignments WHERE id=? AND tenant_id=?", (aid, tenant_id)).fetchone()
    if r is None:
        raise CaseError("找不到這筆交辦")
    return r


def create(conn, tenant_id: int, case_id: Optional[int], kind: str, title: str, owner: str, due: date, actor: str,
           role: str, detail: str = "", impact: Optional[int] = None, today: Optional[date] = None,
           allow_duplicate: bool = False) -> int:
    if role not in MANAGER_ROLES:
        raise CaseError("只有業務主管或總經理可以交辦")
    if kind not in KINDS:
        raise CaseError("類型只能是交辦或風險")
    if not (title or "").strip():
        raise CaseError("請填寫要求")
    if today and due < today:
        raise CaseError("期限不能早於今天")
    if conn.execute("SELECT 1 FROM staff WHERE tenant_id=? AND name=? AND active=1", (tenant_id, owner)).fetchone() is None:
        raise CaseError(f"「{owner}」不是本公司在職員工")
    if case_id is not None:
        get_case(conn, tenant_id, case_id)
        dup = conn.execute("SELECT id, title, owner FROM assignments WHERE tenant_id=? AND case_id=? AND kind=? AND owner=?"
                           " AND status!='已結案'", (tenant_id, case_id, kind, owner)).fetchone()
        if dup is not None and not allow_duplicate:   # 防止重複交辦（G3-05）：先催辦或補充既有交辦
            raise CaseError(f"這個案件已有給 {owner} 的未結{kind} #{dup['id']}「{dup['title']}」，請直接催辦或補充說明")
    cur = conn.execute("INSERT INTO assignments (tenant_id, case_id, kind, title, detail, owner, due_on, impact, created_by)"
                       " VALUES (?,?,?,?,?,?,?,?,?)", (tenant_id, case_id, kind, title.strip()[:200],
                                                       (detail or "").strip()[:1000] or None, owner, due.isoformat(),
                                                       impact, actor))
    _log(conn, cur.lastrowid, actor, "建立", f"{kind}給 {owner}，期限 {due}")
    log_event(conn, tenant_id, case_id, f"建立{kind}", actor, owner=owner, title=title.strip(), due=due.isoformat())
    conn.commit()
    return cur.lastrowid


def ask_help(conn, tenant_id: int, case_id: int, actor: str, question: str, due: date,
             today: Optional[date] = None) -> int:
    """業務向主管求助：帶入案號、問題與需要回覆的期限；主管回覆後即結案，業務在案件頁看得到回覆。"""
    c = get_case(conn, tenant_id, case_id)
    if not (question or "").strip():
        raise CaseError("請寫下要請主管協助的問題")
    if today and due < today:
        raise CaseError("回覆期限不能早於今天")
    mgr = c["supervisor"] or (conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務主管' AND active=1"
                                          " ORDER BY id LIMIT 1", (tenant_id,)).fetchone() or {"name": None})["name"]
    if not mgr:
        raise CaseError("找不到業務主管")
    cur = conn.execute("INSERT INTO assignments (tenant_id, case_id, kind, title, owner, due_on, created_by)"
                       " VALUES (?,?,?,?,?,?,?)", (tenant_id, case_id, HELP, question.strip()[:200], mgr,
                                                   due.isoformat(), actor))
    _log(conn, cur.lastrowid, actor, "求助", f"{c['case_no']}：{question.strip()[:200]}，請在 {due} 前回覆")
    log_event(conn, tenant_id, case_id, "向主管求助", actor, to=mgr, due=due.isoformat())
    conn.commit()
    return cur.lastrowid


def report(conn, tenant_id: int, aid: int, actor: str, text: str) -> None:
    a = get(conn, tenant_id, aid)
    if actor != a["owner"]:
        raise CaseError("只有被交辦的人可以回報")
    if a["status"] == "已結案":
        raise CaseError("這筆已結案")
    if not (text or "").strip():
        raise CaseError("請填寫回報內容")
    if a["kind"] == HELP:            # 求助：主管回覆即結案
        conn.execute("UPDATE assignments SET status='已結案', report=?, reported_at=datetime('now'), closed_by=?,"
                     " closed_at=datetime('now') WHERE id=?", (text.strip()[:2000], actor, aid))
        _log(conn, aid, actor, "回覆", text.strip()[:300])
        log_event(conn, tenant_id, a["case_id"], "回覆求助", actor, to=a["created_by"])
        conn.commit()
        return
    conn.execute("UPDATE assignments SET status='待複核', report=?, reported_at=datetime('now') WHERE id=?",
                 (text.strip()[:2000], aid))
    _log(conn, aid, actor, "回報", text.strip()[:300])
    log_event(conn, tenant_id, a["case_id"], f"回報{a['kind']}", actor, title=a["title"])
    conn.commit()


def review(conn, tenant_id: int, aid: int, actor: str, role: str, accept: bool, note: str = "",
           new_due: Optional[date] = None) -> None:
    """主管接受（結案）或退回補充（可改期限）。"""
    a = get(conn, tenant_id, aid)
    if role not in MANAGER_ROLES:
        raise CaseError("只有業務主管或總經理可以複核")
    if a["status"] != "待複核":
        raise CaseError("業務還沒回報，不能複核")
    if not accept and not (note or "").strip():
        raise CaseError("退回時請說明要補充什麼")
    if accept:
        conn.execute("UPDATE assignments SET status='已結案', review_note=?, closed_by=?, closed_at=datetime('now')"
                     " WHERE id=?", (note.strip() or None, actor, aid))
    else:
        conn.execute("UPDATE assignments SET status='進行中', review_note=?, due_on=COALESCE(?, due_on) WHERE id=?",
                     (note.strip(), new_due.isoformat() if new_due else None, aid))
    _log(conn, aid, actor, "接受結案" if accept else "退回補充", note)
    log_event(conn, tenant_id, a["case_id"], f"{a['kind']}{'結案' if accept else '退回'}", actor, title=a["title"])
    conn.commit()


def listing(conn, tenant_id: int, as_of: date, owner: Optional[str] = None, open_only: bool = True) -> list[dict]:
    sql = ("SELECT a.*, c.case_no, c.company_name FROM assignments a LEFT JOIN cases c ON c.id=a.case_id"
           " WHERE a.tenant_id=?")
    args: list = [tenant_id]
    if owner:
        sql += " AND a.owner=?"
        args.append(owner)
    if open_only:
        sql += " AND a.status!='已結案'"
    out = []
    for r in conn.execute(sql + " ORDER BY a.due_on, a.id", args):
        d = dict(r)
        d["逾期天數"] = max(0, (as_of - date.fromisoformat(r["due_on"])).days) if r["status"] == "進行中" else 0
        d["升級"] = bool(r["kind"] == "風險" and r["status"] != "已結案" and d["逾期天數"] > 0)
        d["log"] = history(conn, r["id"])
        out.append(d)
    return out


def escalated(conn, tenant_id: int, as_of: date) -> list[dict]:
    """逾期仍未處理的風險：交給總經理。"""
    return [a for a in listing(conn, tenant_id, as_of) if a["升級"]]


def nudge(conn, tenant_id: int, aid: int, actor: str, role: str, note: str = "") -> None:
    """催辦（M3-12）：只催未完成的交辦，保留通知對象與發送紀錄。"""
    if role not in MANAGER_ROLES:
        raise CaseError("只有業務主管或總經理可以催辦")
    a = get(conn, tenant_id, aid)
    if a["status"] == "已結案":
        raise CaseError("這筆已結案，不需要催辦")
    _log(conn, aid, actor, "催辦", f"通知 {a['owner']}" + (f"：{note.strip()[:200]}" if (note or "").strip() else ""))
    log_event(conn, tenant_id, a["case_id"], "催辦", actor, assignment=aid, to=a["owner"])
    conn.commit()


def nudge_overdue(conn, tenant_id: int, as_of: date, actor: str, role: str) -> int:
    n = 0
    for a in listing(conn, tenant_id, as_of):
        if a["status"] == "進行中" and a["逾期天數"]:
            nudge(conn, tenant_id, a["id"], actor, role, "已逾期，請今天回報")
            n += 1
    return n


def history(conn, aid: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT at AS 時間, actor AS 操作者, action AS 動作, COALESCE(note,'') AS 說明 FROM assignment_log"
        " WHERE assignment_id=? ORDER BY id", (aid,))]
