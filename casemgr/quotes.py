"""報價版本與核准。

- 進入提案後才能建立報價版本；新版本會作廢舊的未寄出版本，改價後必須重新送核。
- 所有報價需業務主管核准；觸及分級授權規則（金額、低毛利、超額折扣、特殊條款）時另需總經理加簽，多項規則取最高層級。
- 決定：核准、附條件核准（條件完成前不可寄送）、退回修改、拒絕；業務主管可升級總經理審核。
- 成本合計為 0 視為成本未填，不能送審；個別品項為 0 會在畫面提醒確認是不適用還是漏填。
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
from .pricing import QuoteResult
from .workdays import quote_expiry

OPEN_STATUSES = ("待送核", "待加簽", "已核准", "退回")
ROLE_ORDER = ["業務主管", "總經理"]
DECISIONS = ("核准", "附條件核准", "退回", "拒絕", "升級總經理")
PASSED = ("核准", "附條件核准", "升級總經理")       # 這一關已通過（升級＝主管把決定交給總經理）


def save_quote_version(conn, cfg: Config, tenant_id: int, case_id: int, q: QuoteResult,
                       quote_date: date, actor: str, included: Optional[list[str]] = None,
                       excluded: Optional[list[str]] = None, item_notes: Optional[dict] = None,
                       special_terms: str = "", payment_terms: str = "", submit_note: str = "") -> int:
    from . import approval_policy as AP
    case = get_case(conn, tenant_id, case_id)
    if q.cost <= 0:
        raise CaseError("成本未填，不能送審（避免把缺漏當成零成本）")
    if case["stage"] not in ("提案", "範圍確認", "議價"):
        raise CaseError("需求確認並進入提案階段後才能建立報價版本")
    tenant0 = get_tenant(conn, tenant_id)
    ev = AP.evaluate(conn, cfg, tenant_id, tenant0["industry"], price_ex_tax=q.price_ex_tax,
                     total_incl_tax=q.total_incl_tax, cost=q.cost, mgmt_fee=q.mgmt_fee,
                     suggested_ex_tax=q.suggested_ex_tax, special_terms=special_terms)
    from . import controls as CT                # 防拆單、成本表效期、逾期未收、信用額度（主管審查補強）
    ev["reasons"] += CT.extra_reasons(conn, cfg, tenant_id, case, int(q.total_incl_tax), quote_date)
    roles = ["業務主管"] + (["總經理"] if any(r["層級"] == "總經理" for r in ev["reasons"]) else [])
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
        " price_ex_tax, total_incl_tax, margin, items, required_roles, included, excluded, created_by,"
        " special_terms, payment_terms, submit_note, approval_reasons)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (case_id, ver, quote_no, quote_date.isoformat(), int(q.cost), int(q.mgmt_fee), int(q.suggested_ex_tax),
         int(q.floor_ex_tax), int(q.price_ex_tax), int(q.total_incl_tax), str(q.margin),
         json.dumps(items, ensure_ascii=False), json.dumps(roles, ensure_ascii=False),
         json.dumps(included or [], ensure_ascii=False), json.dumps(excluded or [], ensure_ascii=False), actor,
         special_terms.strip() or None, payment_terms.strip() or None, submit_note.strip() or None,
         json.dumps(ev["reasons"], ensure_ascii=False)),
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
    done = {r["role"] for r in conn.execute("SELECT role FROM approvals WHERE quote_id=? AND decision IN (?,?,?)",
                                            (quote["id"], *PASSED))}
    for role in ROLE_ORDER:
        if role in json.loads(quote["required_roles"]) and role not in done:
            return role
    return None


def exception_reasons(q) -> list[str]:
    """例外報價（G5-02、M5-07）：低於公司標準毛利、低於底價、預算差距過大；核准時每位核准人都要寫意見。"""
    out = []
    sug, price, floor = int(q["suggested_ex_tax"]), int(q["price_ex_tax"]), int(q["floor_ex_tax"])
    if sug and price < sug:
        out.append(f"低於公司標準毛利：較建議價折讓 {(sug - price) / sug:.1%}（差 {sug - price:,} 元）")
    if price < floor:
        out.append(f"低於底價 {floor - price:,} 元")
    keys = q.keys() if hasattr(q, "keys") else ()
    reasons = (q["approval_reasons"] if "approval_reasons" in keys else None) or ""
    if "預算" in reasons:
        try:
            for r in json.loads(reasons):
                txt = r if isinstance(r, str) else " ".join(str(v) for v in (r.values() if isinstance(r, dict) else r))
                if "預算" in txt:
                    out.append(txt[:80])
        except (ValueError, TypeError):
            out.append("預算差距過大")
    return out


def approve_quote(conn, tenant_id: int, quote_id: int, approver: str, decision: str = "核准", note: str = "",
                  items: Optional[list[str]] = None, conditions: Optional[list[str]] = None,
                  expected_version: Optional[int] = None) -> str:
    """核准、附條件核准、退回、拒絕或升級總經理。回傳報價的新狀態。
    expected_version：畫面顯示時的版本；送出時版本或狀態已變就拒絕，避免核准到別的內容。"""
    q = get_quote(conn, tenant_id, quote_id)
    if expected_version is not None and q["version"] != expected_version:
        raise CaseError("報價版本已變更，請重新檢視後再決定")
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
    if decision not in DECISIONS:
        raise CaseError("決定只能是核准、附條件核准、退回、拒絕或升級總經理")
    if decision in ("退回", "拒絕", "升級總經理") and not note.strip():
        raise CaseError(f"{decision}需填寫原因")
    exc = exception_reasons(q)
    if decision in ("核准", "附條件核准") and exc and not note.strip():
        raise CaseError("這是例外報價（" + "；".join(exc) + "），核准時請寫下你的核准意見與後續改善措施")
    conds = [c.strip() for c in (conditions or []) if c and c.strip()]
    if decision == "附條件核准" and not conds:
        raise CaseError("附條件核准需列出條件")
    if decision == "升級總經理":
        if role != "業務主管":
            raise CaseError("只有業務主管這一關可以升級總經理")
        roles = json.loads(q["required_roles"])
        if "總經理" not in roles:
            conn.execute("UPDATE quotes SET required_roles=? WHERE id=?",
                         (json.dumps(roles + ["總經理"], ensure_ascii=False), quote_id))
    try:
        conn.execute("INSERT INTO approvals (quote_id, role, approver, decision, note, items) VALUES (?,?,?,?,?,?)",
                     (quote_id, role, approver, decision, note or None,
                      json.dumps(items, ensure_ascii=False) if decision == "退回" and items else None))
    except sqlite3.IntegrityError:
        conn.rollback()
        raise CaseError("此關卡已有人簽核，請重新整理後再試") from None
    for c in conds:
        conn.execute("INSERT INTO quote_conditions (quote_id, text, set_by) VALUES (?,?,?)", (quote_id, c[:300], approver))
    if decision in ("退回", "拒絕"):
        status = decision
    else:
        q2 = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
        status = "待加簽" if pending_role(conn, q2) else "已核准"
    # 以原狀態為條件更新，避免兩人同時簽核造成狀態錯亂
    cur = conn.execute("UPDATE quotes SET status=? WHERE id=? AND status=?", (status, quote_id, q["status"]))
    if cur.rowcount != 1:
        conn.rollback()
        raise CaseError("報價狀態已被變更，請重新整理後再試")
    if status == "已核准":                       # 最後一關核准：記下內容指紋，寄送與匯出前比對
        from .controls import stamp_approved
        stamp_approved(conn, quote_id)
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
        newer = conn.execute("SELECT 1 FROM quotes WHERE case_id=? AND version>? AND status!='作廢'",
                             (q["case_id"], q["version"])).fetchone()
        if newer:     # 已有新版本：舊版不再列為待核准（G4 核准清單）
            continue
        if approver_role_for(conn, tenant_id, q, role) == me["role"]:
            mine.append(dict(q))
    return mine


def sendable_problems(conn, tenant_id: int, quote_id: int) -> list[str]:
    """寄送前重新查核：同版核准、核准人角色仍有效、租戶、案件、收件地址。"""
    q = get_quote(conn, tenant_id, quote_id)
    case = get_case(conn, tenant_id, q["case_id"])
    problems = []
    from .controls import tamper_problem
    if tamper_problem(q):
        problems.append(tamper_problem(q))
    if q["status"] != "已核准":
        problems.append(f"報價狀態為「{q['status']}」，不是已核准")
    latest = conn.execute("SELECT MAX(version) AS v FROM quotes WHERE case_id=?", (q["case_id"],)).fetchone()["v"]
    if q["version"] != latest:
        problems.append("不是最新版本")
    appr = {r["role"]: r for r in conn.execute("SELECT * FROM approvals WHERE quote_id=?", (quote_id,))}
    for c in open_conditions(conn, quote_id):
        problems.append(f"核准條件未完成：{c['text']}")
    for role in json.loads(q["required_roles"]):
        a = appr.get(role)
        if a is None or a["decision"] not in PASSED:
            problems.append(f"缺少「{role}」核准")
        elif not _staff_role_ok(conn, tenant_id, a["approver"], approver_role_for(conn, tenant_id, q, role)):
            problems.append(f"核准人 {a['approver']} 已不是在職的「{approver_role_for(conn, tenant_id, q, role)}」")
    if not case["contact_email"]:
        problems.append("案件沒有登記信箱")
    if case["stage"] == "未成交":
        problems.append("案件已結為未成交")
    return problems


def send_checklist(conn, cfg: Config, tenant_id: int, quote_id: int, as_of: date, mail_mode: str = "dryrun",
                   test_to: str = "") -> dict:
    """寄送前逐項核對（S4-11、S4-12）：客戶、收件信箱、版本、核准、效期、總額、附件與寄信模式。
    回傳 {"項目": [{"檢查","內容","結果"}], "可寄送": bool, "寄送方式": str}；只要一項未通過就不可寄送。"""
    q = get_quote(conn, tenant_id, quote_id)
    case = get_case(conn, tenant_id, q["case_id"])
    tenant = get_tenant(conn, tenant_id)
    probs = sendable_problems(conn, tenant_id, quote_id)
    latest = conn.execute("SELECT MAX(version) FROM quotes WHERE case_id=?", (q["case_id"],)).fetchone()[0]
    until = quote_valid_until(cfg, tenant["industry"], q)
    appr = conn.execute("SELECT role, approver, decision FROM approvals WHERE quote_id=? ORDER BY id", (quote_id,)).fetchall()
    roles = json.loads(q["required_roles"])
    ok_roles = {a["role"] for a in appr if a["decision"] in PASSED}
    items = json.loads(q["items"] or "[]")
    how = {"dryrun": "不會寄出：只存 .eml 預覽", "test": f"只寄到測試信箱 {test_to or '（未設定）'}，不會寄給客戶",
           "live": f"正式寄給客戶 {case['contact_email'] or '（無信箱）'}"}.get(mail_mode, mail_mode)
    rows = [
        ("客戶", f"{case['company_name']}（{case['case_no']}）", case["stage"] != "未成交"),
        ("收件信箱", case["contact_email"] or "未登記", bool(case["contact_email"])),
        ("報價版本", f"v{q['version']}（最新 v{latest}）", q["version"] == latest),
        ("核准", "、".join(f"{a['role']} {a['approver']} {a['decision']}" for a in appr) or "尚無",
         q["status"] == "已核准" and set(roles) <= ok_roles),
        ("效期", f"至 {until}" + ("（已過期）" if until < as_of else f"（剩 {(until - as_of).days} 天）"), until >= as_of),
        ("總額", f"未稅 NT$ {int(q['price_ex_tax']):,}｜含稅 NT$ {int(q['total_incl_tax']):,}", int(q["total_incl_tax"]) > 0),
        ("附件", f"報價單 PDF（{len(items)} 個品項）", bool(items)),
        ("寄信模式", how, mail_mode in ("dryrun", "test", "live")),
    ]
    out = [{"檢查": k, "內容": v, "結果": "✓" if ok else "✗"} for k, v, ok in rows]
    extra = [p for p in probs if not any(w in p for w in ("不是已核准", "不是最新版本", "缺少", "沒有登記信箱", "未成交"))]
    for p in extra:
        out.append({"檢查": "其他", "內容": p, "結果": "✗"})
    return {"項目": out, "可寄送": all(r["結果"] == "✓" for r in out) and not probs, "寄送方式": how,
            "真實寄出": mail_mode == "live"}


def quote_valid_until(cfg: Config, industry: str, quote) -> date:
    return quote_expiry(date.fromisoformat(quote["quote_date"]), cfg.industries[industry].quote_valid_days)


def conditions(conn, quote_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM quote_conditions WHERE quote_id=? ORDER BY id", (quote_id,))]


def open_conditions(conn, quote_id: int) -> list[dict]:
    return [c for c in conditions(conn, quote_id) if not c["done_at"]]


def complete_condition(conn, tenant_id: int, cond_id: int, actor: str, note: str) -> None:
    """負責業務或報價建立人回報條件已完成（附說明）；全部完成後才可寄送。"""
    c = conn.execute("SELECT * FROM quote_conditions WHERE id=?", (cond_id,)).fetchone()
    if c is None:
        raise CaseError("找不到這個條件")
    q = get_quote(conn, tenant_id, c["quote_id"])
    case = get_case(conn, tenant_id, q["case_id"])
    if actor not in (q["created_by"], case["owner"]):
        raise CaseError("只有報價建立人或負責業務可以回報條件完成")
    if not note.strip():
        raise CaseError("請說明條件如何完成")
    conn.execute("UPDATE quote_conditions SET done_by=?, done_at=datetime('now'), done_note=? WHERE id=?",
                 (actor, note.strip()[:300], cond_id))
    log_event(conn, tenant_id, q["case_id"], "核准條件完成", actor, version=q["version"], condition=c["text"])
    conn.commit()


def status_trail(conn, tenant_id: int, case_id: int) -> list[dict]:
    """報價狀態異動紀錄（M4-02、G4-08）：每一版的建立、簽核、寄出與客戶回應，附操作者、時間、狀態與理由，
    用來釐清「待加簽」與「已核准」等狀態在何時、由誰改變。新到舊。"""
    get_case(conn, tenant_id, case_id)
    out = []
    for e in conn.execute("SELECT kind, actor, detail, at FROM events WHERE case_id=? AND (kind LIKE '報價%'"
                          " OR kind IN ('建立報價版本','客戶回應報價')) ORDER BY id DESC", (case_id,)):
        try:
            d = json.loads(e["detail"] or "{}")
        except ValueError:
            d = {}
        out.append({"時間": _tz(e["at"]), "版本": f"v{d['version']}" if d.get("version") is not None else "",
                    "動作": e["kind"], "操作者": e["actor"], "關卡": d.get("role") or "",
                    "異動後狀態": d.get("status") or {"建立報價版本": "待送核", "報價已寄出": "已寄出"}.get(e["kind"], ""),
                    "理由": d.get("note") or d.get("decision") or ""})
    return out


def approval_history(conn, tenant_id: int, case_id: int) -> list[dict]:
    """同案所有版本的簽核紀錄（新到舊）：誰、哪一版、什麼決定、理由、時間。"""
    get_case(conn, tenant_id, case_id)
    return [{**dict(r), "時間": _tz(r["時間"])} for r in conn.execute(
        "SELECT q.version AS 版本, a.role AS 關卡, a.approver AS 簽核人, a.decision AS 決定, COALESCE(a.note,'') AS 理由,"
        " a.at AS 時間 FROM approvals a JOIN quotes q ON q.id=a.quote_id WHERE q.case_id=? ORDER BY a.id DESC",
        (case_id,))]


def _tz(at) -> str:
    """資料庫存 UTC；簽核、退回與狀態紀錄一律換成公司時區並標明（G7-04）。"""
    from .admin_ops import local_time
    return local_time(str(at or ""), seconds=True)
