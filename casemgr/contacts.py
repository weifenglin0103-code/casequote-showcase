"""聯絡紀錄：每次聯絡後在同一個畫面記錄結果並排定下一步。

- 管道：電話、LINE、郵件、面談、視訊；結果決定後續提醒：
  「客戶已回覆」會結束補件催覆與報價追蹤；「未接聽」「約定再聯絡」通常會排下次跟進。
- 同一份表單只會存一次（token 唯一），重新整理或重送不會重複新增。
- 排下次跟進時，沿用案件的下次跟進日，待辦與行事曆指向同一件事；舊的下次跟進被新約定取代。
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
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
    if contacted_at is not None and contacted_at > datetime.now() + timedelta(days=1):   # 伺服器 UTC 與台灣時間差，容許一天
        raise CaseError("聯絡時間不能晚於現在；補登過去的聯絡請選實際聯絡的日期與時間")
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


BACKFILL_DAYS = 1     # 記錄時間晚於實際聯絡 1 天以上視為補登（S4-15）


def is_backfill(contacted_at: str, created_at: str) -> bool:
    try:
        return (date.fromisoformat(created_at[:10]) - date.fromisoformat(contacted_at[:10])).days >= BACKFILL_DAYS
    except (TypeError, ValueError):
        return False


def last_contact_info(conn, case_id: int) -> Optional[dict]:
    """最後聯絡（S4-09、M4-01）：取實際互動時間最晚的一筆——聯絡紀錄、已寄出的信、客戶來信、通話逐字稿或業務筆記；
    附來源、記錄人與記錄時間，畫面點開可回到原紀錄。各頁（表頭、看板、主管進度）都用這一個。"""
    cands = []
    for r in conn.execute("SELECT id, contacted_at, created_at, actor, channel, summary, result FROM contact_logs"
                          " WHERE case_id=?", (case_id,)):
        cands.append({"時間": r["contacted_at"][:16], "來源": f"聯絡紀錄（{r['channel']}）", "記錄人": r["actor"],
                      "記錄時間": (r["created_at"] or "")[:16], "內容": f"{r['result']}：{r['summary'][:40]}",
                      "補登": is_backfill(r["contacted_at"], r["created_at"] or ""), "ref": ("contact", r["id"])})
    for r in conn.execute("SELECT id, at, actor, send_type, doc_version FROM outbox WHERE case_id=? AND status='已寄出'",
                          (case_id,)):
        cands.append({"時間": r["at"][:16], "來源": "寄出郵件", "記錄人": r["actor"], "記錄時間": r["at"][:16],
                      "內容": f"{r['send_type']} {r['doc_version']}", "補登": False, "ref": ("outbox", r["id"])})
    for r in conn.execute("SELECT id, received_on, created_at, kind, ref, imported_by FROM sources WHERE case_id=?"
                          " AND duplicate_of IS NULL AND kind IN ('客戶來信','錄音逐字稿','業務筆記')", (case_id,)):
        cands.append({"時間": r["received_on"][:16], "來源": r["kind"], "記錄人": r["imported_by"] or "",
                      "記錄時間": (r["created_at"] or "")[:16], "內容": r["ref"] or "",
                      "補登": is_backfill(r["received_on"], r["created_at"] or ""), "ref": ("source", r["id"])})
    if not cands:
        return None
    return max(cands, key=lambda c: c["時間"])


def last_contact(conn, case_id: int) -> Optional[str]:
    info = last_contact_info(conn, case_id)
    return info["時間"][:10] if info else None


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


# ---------- 排程衝突、聯絡前摘要、溝通時間軸（S3-09、S3-10、S3-11） ----------
def schedule_conflicts(conn, cfg, tenant_id: int, case_id: int, actor: str, on: date) -> list[str]:
    """排下次跟進前的提醒：負責人休假、晚於報價到期、同客戶另一案同日聯絡、已排同一天。"""
    out = []
    c = get_case(conn, tenant_id, case_id)
    away = conn.execute("SELECT from_on, to_on, delegate FROM staff_away WHERE tenant_id=? AND name=? AND from_on<=? AND to_on>=?",
                        (tenant_id, actor, on.isoformat(), on.isoformat())).fetchone()
    if away:
        out.append(f"你在 {away['from_on']}～{away['to_on']} 休假（代理人 {away['delegate']}），建議改期或交給代理人")
    q = conn.execute("SELECT * FROM quotes WHERE case_id=? AND status='已寄出' ORDER BY version DESC LIMIT 1", (case_id,)).fetchone()
    if q is not None:
        from .quotes import quote_valid_until
        ind = conn.execute("SELECT industry FROM tenants WHERE id=?", (tenant_id,)).fetchone()["industry"]
        until = quote_valid_until(cfg, ind, q)
        if on > until:
            out.append(f"報價 v{q['version']} 在 {until} 到期，跟進日晚於到期日，建議提前")
    same = conn.execute("SELECT case_no FROM cases WHERE tenant_id=? AND company_name=? AND id!=? AND next_followup_on=?",
                        (tenant_id, c["company_name"], case_id, on.isoformat())).fetchall()
    if same:
        out.append("同一客戶的 " + "、".join(r["case_no"] for r in same) + " 也排在這天，可合併一次聯絡")
    if c["next_followup_on"] == on.isoformat():
        out.append("這個案件已經排在同一天，儲存會覆蓋原本的跟進說明")
    if "pref_time" in c.keys() and c["pref_time"]:
        out.append(f"客戶偏好時段：{c['pref_time']}（管道 {c['pref_channel'] or '未指定'}）")
    return out


def precall(conn, cfg, tenant_id: int, case_id: int) -> dict:
    """聯絡前摘要：上次約定、待補預算、本次應詢問事項。"""
    from .cases import needs_breakdown
    c = get_case(conn, tenant_id, case_id)
    last = conn.execute("SELECT contacted_at, summary, result FROM contact_logs WHERE case_id=?"
                        " ORDER BY contacted_at DESC LIMIT 1", (case_id,)).fetchone()
    nb = needs_breakdown(conn, cfg, tenant_id, case_id)
    ask = list(nb["缺漏"])[:5] + [f"確認衝突：{x}" for x in list(nb["衝突"])[:2]]
    budget_missing = any("預算" in x for x in nb["缺漏"])
    return {"上次聯絡": f"{last['contacted_at'][:16]}｜{last['result']}｜{last['summary'][:60]}" if last else "尚無聯絡紀錄",
            "上次約定": (f"{c['next_followup_on']} {c['next_followup_note'] or ''}".strip() if c["next_followup_on"]
                     else "未約定"),
            "待補預算": ("是（" + (c["budget_status"] or "未標記原因") + "）") if budget_missing else "否",
            "本次應詢問": ask, "偏好": f"{c['pref_channel'] or '—'}／{c['pref_time'] or '—'}"}


def timeline(conn, case_id: int) -> list[dict]:
    """電話、郵件、附件與回報依事件時間排序，可追溯記錄人。"""
    rows = [{"時間": r["contacted_at"][:16], "類型": r["channel"] + ("（補登）" if is_backfill(r["contacted_at"], r["created_at"] or "") else ""),
             "內容": f"{r['result']}：{r['summary']}", "記錄人": r["actor"], "記錄時間": (r["created_at"] or "")[:16]}
            for r in conn.execute("SELECT * FROM contact_logs WHERE case_id=?", (case_id,))]
    rows += [{"時間": (r["at"] or "")[:16], "類型": "寄信", "內容": f"{r['send_type']} v{r['doc_version']} → {r['to_addr']}（{r['status']}）",
              "記錄人": r["actor"]} for r in conn.execute("SELECT * FROM outbox WHERE case_id=?", (case_id,))]
    rows += [{"時間": (r["uploaded_at"] if "uploaded_at" in r.keys() else "")[:16], "類型": "附件", "內容": r["name"],
              "記錄人": r["uploaded_by"]} for r in conn.execute("SELECT * FROM case_attachments WHERE case_id=? AND deleted_at IS NULL", (case_id,))]
    rows += [{"時間": r["at"][:16], "類型": f"交辦{r['action']}", "內容": f"{r['title']}：{r['note'] or ''}", "記錄人": r["actor"]}
             for r in conn.execute("SELECT l.*, a.title FROM assignment_log l JOIN assignments a ON a.id=l.assignment_id"
                                   " WHERE a.case_id=?", (case_id,))]
    return sorted(rows, key=lambda r: r["時間"], reverse=True)
