"""聯絡紀錄：每次聯絡後在同一個畫面記錄結果並排定下一步。

- 管道：電話、LINE、郵件、面談、視訊；結果決定後續提醒：
  「客戶已回覆」會結束補件催覆與報價追蹤；「未接聽」「約定再聯絡」通常會排下次跟進。
- 同一份表單只會存一次（token 唯一），重新整理或重送不會重複新增。
- 排下次跟進時，沿用案件的下次跟進日，待辦與行事曆指向同一件事；舊的下次跟進被新約定取代。
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Optional

from .cases import CaseError, get_case, log_event

CHANNELS = ("電話", "LINE", "郵件", "面談", "視訊")
RESULTS = ("已聯絡上", "未接聽", "約定再聯絡", "客戶已回覆", "客戶暫無意願", "已成交意向")
INTENTS = ("高", "中", "低", "未表態")


def new_token() -> str:
    return uuid.uuid4().hex


def log_contact(conn, tenant_id: int, case_id: int, actor: str, channel: str, summary: str, result: str,
                intent: str = "未表態", contacted_at: Optional[datetime] = None, token: Optional[str] = None,
                next_on: Optional[date] = None, next_note: str = "", today: Optional[date] = None) -> Optional[int]:
    """存一筆聯絡紀錄；同 token 已存過就回傳 None（不重複新增）。"""
    case = get_case(conn, tenant_id, case_id)
    if channel not in CHANNELS:
        raise CaseError("請選擇聯絡管道")
    if result not in RESULTS:
        raise CaseError("請選擇聯絡結果")
    summary = (summary or "").strip()
    if not summary:
        raise CaseError("請填寫溝通摘要")
    token = token or new_token()
    if conn.execute("SELECT 1 FROM contact_logs WHERE token=?", (token,)).fetchone():
        return None
    when = (contacted_at or datetime.now()).strftime("%Y-%m-%d %H:%M")
    if next_on is not None and today is not None and next_on < today:
        raise CaseError("下次跟進日不能早於今天")
    cur = conn.execute(
        "INSERT INTO contact_logs (tenant_id, case_id, channel, summary, intent, result, contacted_at, actor, token,"
        " next_on) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (tenant_id, case_id, channel, summary[:2000], intent, result, when, actor, token,
         next_on.isoformat() if next_on else None))
    if result == "客戶已回覆":            # 收到回覆：停止補件催覆、報價追蹤
        conn.execute("UPDATE followups SET resolved_on=? WHERE case_id=? AND resolved_on IS NULL",
                     (when[:10], case_id))
        conn.execute("UPDATE quotes SET replied_on=? WHERE case_id=? AND status='已寄出' AND replied_on IS NULL",
                     (when[:10], case_id))
    if next_on is not None:               # 新約定取代舊的下次跟進，只會出現一次
        conn.execute("UPDATE cases SET next_followup_on=?, next_followup_note=? WHERE id=?",
                     (next_on.isoformat(), (next_note or f"{channel}跟進：{summary[:30]}")[:200], case_id))
    elif case["next_followup_on"] and today is not None and case["next_followup_on"] <= today.isoformat():
        # 已到期的跟進完成了、又沒有排新的：清掉舊提醒
        conn.execute("UPDATE cases SET next_followup_on=NULL, next_followup_note=NULL WHERE id=?", (case_id,))
    conn.execute("DELETE FROM todo_snoozes WHERE case_id=?", (case_id,))   # 處理過了，稍後提醒失效
    log_event(conn, tenant_id, case_id, "聯絡紀錄", actor, channel=channel, result=result, intent=intent,
              next_on=next_on.isoformat() if next_on else None)
    conn.commit()
    return cur.lastrowid


def list_for(conn, tenant_id: int, case_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM contact_logs WHERE tenant_id=? AND case_id=? ORDER BY contacted_at DESC, id DESC",
        (tenant_id, case_id))]


def last_contact(conn, case_id: int) -> Optional[str]:
    r = conn.execute("SELECT MAX(contacted_at) FROM contact_logs WHERE case_id=?", (case_id,)).fetchone()[0]
    return r[:10] if r else None


def snooze(conn, tenant_id: int, case_id: int, event: str, until: date, actor: str) -> None:
    """稍後提醒：這件事在 until 之前不出現在待辦。"""
    get_case(conn, tenant_id, case_id)
    conn.execute("INSERT INTO todo_snoozes (case_id, event, until, actor) VALUES (?,?,?,?)"
                 " ON CONFLICT(case_id, event) DO UPDATE SET until=excluded.until, actor=excluded.actor",
                 (case_id, event, until.isoformat(), actor))
    log_event(conn, tenant_id, case_id, "稍後提醒", actor, event=event, until=until.isoformat())
    conn.commit()


def snoozed(conn, tenant_id: int, as_of: date) -> set[tuple[int, str]]:
    return {(r["case_id"], r["event"]) for r in conn.execute(
        "SELECT s.case_id, s.event FROM todo_snoozes s JOIN cases c ON c.id=s.case_id"
        " WHERE c.tenant_id=? AND s.until > ?", (tenant_id, as_of.isoformat()))}
