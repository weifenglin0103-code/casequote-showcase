"""報價版本與核准。

- 進入提案後才能建立報價版本；新版本會作廢舊的未寄出版本，改價後必須重新送核。
- 所有報價需業務主管核准；觸及門檻時另需總經理加簽（先主管、後總經理）。
- 核准身分只認試用公司人員名單中「在職且角色相符」的人，不認來信、暱稱或畫面自選身分。
- 不可核准自己建立的報價（專案負責人決定加入，題目素材未明載）。
- 業務主管自己建立的報價，「業務主管」那一關暫時改由總經理核准（各公司只有一位業務主管；已列入待企業回覆事項）。
- 報價單號依報價單範本：Q-客戶代碼-YYMMDD-流水二碼。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import Optional

from .cases import CaseError, get_case, get_tenant, log_event
from .config import Config
from .pricing import QuoteResult, required_approvals
from .workdays import quote_expiry

OPEN_STATUSES = ("待送核", "待加簽", "已核准", "退回")
ROLE_ORDER = ["業務主管", "總經理"]


def save_quote_version(conn, cfg: Config, tenant_id: int, case_id: int, q: QuoteResult,
                       quote_date: date, actor: str, included: Optional[list[str]] = None,
                       excluded: Optional[list[str]] = None, item_notes: Optional[dict] = None) -> int:
    case = get_case(conn, tenant_id, case_id)
    if case["stage"] not in ("提案", "範圍確認", "議價"):
        raise CaseError("需求確認並進入提案階段後才能建立報價版本")
    roles = required_approvals(q.margin, q.total_incl_tax,
                               cfg.common.gm_margin_below, cfg.common.gm_total_incl_tax_at_least)
    ver = conn.execute("SELECT COALESCE(MAX(version),0)+1 AS v FROM quotes WHERE case_id=?",
                       (case_id,)).fetchone()["v"]
    conn.execute(f"UPDATE quotes SET status='作廢' WHERE case_id=? AND status IN ({','.join('?' * len(OPEN_STATUSES))})",
                 (case_id, *OPEN_STATUSES))
    items = [{"code": i.code, "label": i.label, "amount": int(i.amount), "desc": (item_notes or {}).get(i.code, "")}
             for i in q.items]
    tenant = get_tenant(conn, tenant_id)
    head = f"Q-{tenant['code'].upper()}-{quote_date:%y%m%d}-"
    used = [r[0] for r in conn.execute(
        "SELECT q.quote_no FROM quotes q JOIN cases c ON c.id=q.case_id WHERE c.tenant_id=? AND q.quote_no LIKE ?"
        " UNION SELECT quote_no FROM history_quotes WHERE tenant_id=? AND quote_no LIKE ?",
        (tenant_id, head + "%", tenant_id, head + "%"))]
    seq = max([int(x[len(head):]) for x in used if x[len(head):].isdigit()] or [0]) + 1
    quote_no = f"{head}{seq:02d}"
    cur = conn.execute(
        "INSERT INTO quotes (case_id, version, quote_no, quote_date, cost, mgmt_fee, suggested_ex_tax, floor_ex_tax,"
        " price_ex_tax, total_incl_tax, margin, items, required_roles, included, excluded, created_by)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (case_id, ver, quote_no, quote_date.isoformat(), int(q.cost), int(q.mgmt_fee), int(q.suggested_ex_tax),
         int(q.floor_ex_tax), int(q.price_ex_tax), int(q.total_incl_tax), str(q.margin),
         json.dumps(items, ensure_ascii=False), json.dumps(roles, ensure_ascii=False),
         json.dumps(included or [], ensure_ascii=False), json.dumps(excluded or [], ensure_ascii=False), actor),
    )
    log_event(conn, tenant_id, case_id, "建立報價版本", actor, version=ver, price_ex_tax=int(q.price_ex_tax),
              manual_price=q.manual_price, required_roles=roles)
    conn.commit()
    return cur.lastrowid


def get_quote(conn, tenant_id: int, quote_id: int):
    row = conn.execute("SELECT q.* FROM quotes q JOIN cases c ON c.id=q.case_id WHERE q.id=? AND c.tenant_id=?",
                       (quote_id, tenant_id)).fetchone()
    if row is None:
        raise CaseError("找不到報價，或無權查看其他公司的報價")
    return row


def _staff_role_ok(conn, tenant_id: int, name: str, role: str) -> bool:
    return conn.execute("SELECT 1 FROM staff WHERE tenant_id=? AND name=? AND role=? AND active=1",
                        (tenant_id, name, role)).fetchone() is not None


def _creator_is_manager(conn, tenant_id: int, quote) -> bool:
    return _staff_role_ok(conn, tenant_id, quote["created_by"], "業務主管")


def approver_role_for(conn, tenant_id: int, quote, role: str) -> str:
    """實際可核准這一關的職務。業務主管自建的報價，業務主管那一關暫由總經理核准。"""
    if role == "業務主管" and _creator_is_manager(conn, tenant_id, quote):
        return "總經理"
    return role


def pending_role(conn, quote) -> Optional[str]:
    """下一個需要核准的角色；全部完成回傳 None。"""
    done = {r["role"] for r in conn.execute("SELECT role FROM approvals WHERE quote_id=? AND decision='核准'",
                                            (quote["id"],))}
    for role in ROLE_ORDER:
        if role in json.loads(quote["required_roles"]) and role not in done:
            return role
    return None


def approve_quote(conn, tenant_id: int, quote_id: int, approver: str, decision: str = "核准", note: str = "",
                  items: Optional[list[str]] = None) -> str:
    """核准或退回。回傳報價的新狀態。"""
    q = get_quote(conn, tenant_id, quote_id)
    if q["status"] not in ("待送核", "待加簽"):
        raise CaseError(f"報價狀態為「{q['status']}」，不可核准")
    role = pending_role(conn, q)
    if role is None:
        raise CaseError("此報價已完成所有核准")
    if approver == q["created_by"]:
        raise CaseError("不可核准自己建立的報價")
    need = approver_role_for(conn, tenant_id, q, role)
    if not _staff_role_ok(conn, tenant_id, approver, need):
        extra = "（業務主管自建的報價，這一關暫由總經理核准）" if need != role else ""
        raise CaseError(f"{approver} 不是本公司在職的「{need}」，不可核准{extra}")
    if decision not in ("核准", "退回"):
        raise CaseError("決定只能是核准或退回")
    if decision == "退回" and not note.strip():
        raise CaseError("退回需填寫原因")
    try:
        conn.execute("INSERT INTO approvals (quote_id, role, approver, decision, note, items) VALUES (?,?,?,?,?,?)",
                     (quote_id, role, approver, decision, note or None,
                      json.dumps(items, ensure_ascii=False) if decision == "退回" and items else None))
    except sqlite3.IntegrityError:
        conn.rollback()
        raise CaseError("此關卡已有人簽核，請重新整理後再試") from None
    if decision == "退回":
        status = "退回"
    else:
        status = "待加簽" if pending_role(conn, q) else "已核准"
    # 以原狀態為條件更新，避免兩人同時簽核造成狀態錯亂
    cur = conn.execute("UPDATE quotes SET status=? WHERE id=? AND status=?", (status, quote_id, q["status"]))
    if cur.rowcount != 1:
        conn.rollback()
        raise CaseError("報價狀態已被變更，請重新整理後再試")
    log_event(conn, tenant_id, q["case_id"], f"報價{decision}", approver, version=q["version"], role=role,
              status=status, note=note)
    conn.commit()
    return status


def pending_for(conn, tenant_id: int, approver: str) -> list[dict]:
    """此人目前可以簽核的報價：同公司、在職、輪到其職務，且不是自己建立的。
    輪到哪個職務以 approver_role_for 為準（業務主管自建的報價，第一關由總經理核准）。"""
    me = conn.execute("SELECT role FROM staff WHERE tenant_id=? AND name=? AND active=1",
                      (tenant_id, approver)).fetchone()
    if me is None:
        return []
    rows = conn.execute("SELECT q.* FROM quotes q JOIN cases c ON c.id=q.case_id"
                        " WHERE c.tenant_id=? AND q.status IN ('待送核','待加簽') ORDER BY q.id", (tenant_id,))
    mine = []
    for q in rows:
        role = pending_role(conn, q)
        if role is None or q["created_by"] == approver:
            continue
        if approver_role_for(conn, tenant_id, q, role) == me["role"]:
            mine.append(dict(q))
    return mine


def sendable_problems(conn, tenant_id: int, quote_id: int) -> list[str]:
    """寄送前重新查核：同版核准、核准人角色仍有效、租戶、案件、收件地址。"""
    q = get_quote(conn, tenant_id, quote_id)
    case = get_case(conn, tenant_id, q["case_id"])
    problems = []
    if q["status"] != "已核准":
        problems.append(f"報價狀態為「{q['status']}」，不是已核准")
    latest = conn.execute("SELECT MAX(version) AS v FROM quotes WHERE case_id=?", (q["case_id"],)).fetchone()["v"]
    if q["version"] != latest:
        problems.append("不是最新版本")
    appr = {r["role"]: r for r in conn.execute("SELECT * FROM approvals WHERE quote_id=?", (quote_id,))}
    for role in json.loads(q["required_roles"]):
        a = appr.get(role)
        if a is None or a["decision"] != "核准":
            problems.append(f"缺少「{role}」核准")
        elif not _staff_role_ok(conn, tenant_id, a["approver"], approver_role_for(conn, tenant_id, q, role)):
            problems.append(f"核准人 {a['approver']} 已不是在職的「{approver_role_for(conn, tenant_id, q, role)}」")
    if not case["contact_email"]:
        problems.append("案件沒有登記信箱")
    if case["stage"] == "未成交":
        problems.append("案件已結為未成交")
    return problems


def quote_valid_until(cfg: Config, industry: str, quote) -> date:
    return quote_expiry(date.fromisoformat(quote["quote_date"]), cfg.industries[industry].quote_valid_days)
