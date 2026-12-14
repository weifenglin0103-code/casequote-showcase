"""主管督導與業務自排跟進（對應 Apps Script 版的「案件督導與提醒」「下次跟進日」）。

- 業務主管、總經理可把案件標為高風險（必填原因），或發站內提醒給負責業務（最多 280 字）。
- 提醒只有收件的負責業務能按「已讀」；改派後舊提醒仍留給原收件人，新的提醒才會給新負責人。
- 下次跟進日由負責業務自己排，不能早於基準日；排了就出現在待辦、通知與行事曆。
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from .cases import CaseError, get_case, log_event

MANAGER_ROLES = ("業務主管", "總經理")
MAX_REMINDER = 280


def _require_manager(role: str) -> None:
    if role not in MANAGER_ROLES:
        raise CaseError("只有業務主管或總經理可以督導案件")


def set_flag(conn, tenant_id: int, case_id: int, high_risk: bool, reason: str, actor: str, role: str) -> None:
    _require_manager(role)
    get_case(conn, tenant_id, case_id)
    reason = (reason or "").strip()
    if high_risk and not reason:
        raise CaseError("請填寫標記原因")
    conn.execute("INSERT INTO case_flags (case_id, tenant_id, high_risk, reason, flagged_by, flagged_at)"
                 " VALUES (?,?,?,?,?,datetime('now')) ON CONFLICT(case_id) DO UPDATE SET high_risk=excluded.high_risk,"
                 " reason=excluded.reason, flagged_by=excluded.flagged_by, flagged_at=excluded.flagged_at",
                 (case_id, tenant_id, int(high_risk), reason if high_risk else None, actor))
    log_event(conn, tenant_id, case_id, "督導標記", actor, high_risk=bool(high_risk), reason=reason)
    conn.commit()


def flags(conn, tenant_id: int) -> dict[int, dict]:
    """{case_id: {"reason", "flagged_by", "flagged_at"}}，只含目前標為高風險的案件。"""
    return {r["case_id"]: dict(r) for r in conn.execute(
        "SELECT * FROM case_flags WHERE tenant_id=? AND high_risk=1", (tenant_id,))}


def send_reminder(conn, tenant_id: int, case_id: int, message: str, actor: str, role: str) -> int:
    _require_manager(role)
    case = get_case(conn, tenant_id, case_id)
    message = (message or "").strip()
    if not message:
        raise CaseError("請填寫提醒內容")
    if len(message) > MAX_REMINDER:
        raise CaseError(f"提醒內容最多 {MAX_REMINDER} 字（目前 {len(message)} 字）")
    if not case["owner"]:
        raise CaseError("這個案件還沒有負責業務，請先改派")
    cur = conn.execute("INSERT INTO case_reminders (tenant_id, case_id, recipient, message, sent_by) VALUES (?,?,?,?,?)",
                       (tenant_id, case_id, case["owner"], message, actor))
    log_event(conn, tenant_id, case_id, "主管提醒", actor, to=case["owner"], reminder_id=cur.lastrowid)
    conn.commit()
    return cur.lastrowid


def open_reminders(conn, tenant_id: int, recipient: Optional[str] = None) -> list[dict]:
    """未讀的提醒；recipient=None 為全公司（主管檢視）。"""
    sql = ("SELECT r.*, c.case_no, c.company_name FROM case_reminders r JOIN cases c ON c.id=r.case_id"
           " WHERE r.tenant_id=? AND r.ack_at IS NULL")
    args: list = [tenant_id]
    if recipient is not None:
        sql += " AND r.recipient=?"
        args.append(recipient)
    return [dict(r) for r in conn.execute(sql + " ORDER BY r.id DESC", args)]


def case_reminders(conn, tenant_id: int, case_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM case_reminders WHERE tenant_id=? AND case_id=? ORDER BY id DESC", (tenant_id, case_id))]


def acknowledge(conn, tenant_id: int, reminder_id: int, actor: str) -> None:
    r = conn.execute("SELECT * FROM case_reminders WHERE id=? AND tenant_id=?", (reminder_id, tenant_id)).fetchone()
    if r is None or r["recipient"] != actor:
        raise CaseError("只有收到提醒的業務可以標記已讀")
    if r["ack_at"]:
        return
    conn.execute("UPDATE case_reminders SET ack_at=datetime('now') WHERE id=?", (reminder_id,))
    log_event(conn, tenant_id, r["case_id"], "主管提醒已讀", actor, reminder_id=reminder_id)
    conn.commit()


def set_next_followup(conn, tenant_id: int, case_id: int, day: Optional[date], note: str, actor: str,
                      today: date) -> None:
    """負責業務排（或清除，day=None）下次跟進日。"""
    case = get_case(conn, tenant_id, case_id)
    if case["owner"] != actor:
        raise CaseError("只有負責業務可以排下次跟進")
    if day is not None and day < today:
        raise CaseError("下次跟進日不能早於今天")
    note = (note or "").strip()[:200]
    conn.execute("UPDATE cases SET next_followup_on=?, next_followup_note=? WHERE id=?",
                 (day.isoformat() if day else None, note or None, case_id))
    log_event(conn, tenant_id, case_id, "下次跟進", actor, on=day.isoformat() if day else None, note=note)
    conn.commit()
