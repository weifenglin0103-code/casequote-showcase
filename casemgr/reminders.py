"""每日到期提醒：把「待辦與期限」的到期與逾期項目寄給負責業務，並寄一份彙總給業務主管。

規則（與 Apps Script 版一致）：
- 週末與 common.json 假日不寄。
- 今天到期：當天提醒一次。
- 逾期：第一次逾期提醒一次，之後每 7 天重寄一次，避免每天轟炸。
- 每位業務每天最多一封；彙總寄給業務主管（沒有業務主管時寄總經理）。
- 寄信一律走 mailer.send_mail，遵守 MAIL_MODE（dryrun 只存預覽、test 改寄測試信箱、live 正式寄出），
  並以「租戶|提醒|收件人|日期」去重，同一天重跑不重寄。
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from typing import Optional

from .cases import log_event
from .config import Config
from .dashboards import DUE_TODAY, OVERDUE
from .mailer import DEFERRED, MailSettings, send_mail
from .report import todo_items

REPEAT_DAYS = 7
EVENT_KIND = "到期提醒"


def is_workday(day: date, cfg: Config) -> bool:
    return day.weekday() < 5 and day not in set(cfg.common.holidays or [])


def _item_key(t: dict) -> str:
    return f"{t['案號']}|{t['事件']}|{t['期限']}"


def _last_reminded(conn, tenant_id: int) -> dict[str, str]:
    last = {}
    for r in conn.execute("SELECT detail, at FROM events WHERE tenant_id=? AND kind=? ORDER BY id", (tenant_id, EVENT_KIND)):
        try:
            d = json.loads(r["detail"] or "{}")
        except ValueError:
            continue
        for k in d.get("items", []):
            last[k] = d.get("day") or str(r["at"])[:10]
    return last


def due_items(conn, cfg: Config, tenant_id: int, today: date) -> list[dict]:
    """今天該提醒的項目（已套用重寄規則）。"""
    last = _last_reminded(conn, tenant_id)
    out = []
    for t in todo_items(conn, cfg, tenant_id, today):
        if t["狀態"] not in OVERDUE | DUE_TODAY:
            continue
        prev = last.get(_item_key(t))
        if prev is None:
            out.append(t)
        elif t["狀態"] in OVERDUE and (today - date.fromisoformat(prev[:10])).days >= REPEAT_DAYS:
            out.append({**t, "重寄": True})
    return out


def _staff_email(conn, tenant_id: int, name: str) -> Optional[str]:
    r = conn.execute("SELECT email FROM staff WHERE tenant_id=? AND name=? AND active=1", (tenant_id, name)).fetchone()
    return r["email"] if r and r["email"] else None


def _managers(conn, tenant_id: int) -> list[str]:
    for role in ("業務主管", "總經理"):
        emails = [r["email"] for r in conn.execute(
            "SELECT email FROM staff WHERE tenant_id=? AND role=? AND active=1 AND email IS NOT NULL", (tenant_id, role))]
        if emails:
            return emails
    return []


def _line(t: dict) -> str:
    tag = "（逾期提醒，每 7 天重寄）" if t.get("重寄") else ""
    return f"・{t['案號']} {t['客戶']}｜{t['事件']}｜{t['狀態']} {t['期限']}{tag}\n  原因：{t['原因']}\n  下一步：{t['下一步']}"


def _reached(r: dict) -> bool:
    """延後或失敗的信沒有送到，不算已提醒，下次排程會再寄。"""
    return r["status"] not in (DEFERRED, "失敗")


def send_daily(conn, cfg: Config, settings: MailSettings, tenant_id: int, today: date, actor: str = "排程",
               now=None) -> dict:
    """寄出今天的提醒；回傳 {"skipped": 原因} 或 {"owners": n, "items": n, "results": [...]}。"""
    if not is_workday(today, cfg):
        return {"skipped": "非工作日"}
    items = due_items(conn, cfg, tenant_id, today)
    from .dashboards import pending_confirmations
    pend = pending_confirmations(conn, cfg, tenant_id, today)
    if not items and not pend:
        return {"owners": 0, "items": 0, "results": []}
    tenant = conn.execute("SELECT name FROM tenants WHERE id=?", (tenant_id,)).fetchone()["name"]
    by_owner = defaultdict(list)
    for t in items:
        by_owner[t["責任人"]].append(t)
    results, sent_keys, missing = [], [], []
    for owner, rows in by_owner.items():
        email = _staff_email(conn, tenant_id, owner)
        if not email:
            missing.append(owner)
            continue
        body = f"{owner} 您好：\n\n今天（{today}）有 {len(rows)} 件案件需要跟進：\n\n" + "\n".join(_line(t) for t in rows)
        r = send_mail(conn, settings, tenant_id=tenant_id, case_id=None, send_type="到期提醒",
                      doc_version=f"{today}|{email}", to=[email], cc=[], subject=f"{tenant} 今日到期提醒：{len(rows)} 件",
                      body=body, actor=actor, now=now, holidays=cfg.common.holidays or ())
        results.append({"to": owner, **r})
        if _reached(r):
            sent_keys += [_item_key(t) for t in rows]
    managers = _managers(conn, tenant_id)
    if managers:
        parts = [f"■ {o}：{len(rows)} 件" + ("（名冊查無信箱，未個別通知）" if o in missing else "") + "\n" +
                 "\n".join(_line(t) for t in rows) for o, rows in by_owner.items()]
        body = f"主管您好：\n\n{tenant} 今天（{today}）共有 {len(items)} 件需要跟進" + (
            "，依負責人整理如下：\n\n" + "\n\n".join(parts) if items else "。")
        if pend:
            body += "\n\n【待業務確認的需求欄位】\n" + "\n".join(
                f"■ {p['負責業務']}：{p['案件數']} 件、待確認 {p['待確認欄位']} 欄、必填缺漏 {p['必填缺漏']} 欄、"
                f"最久擱置 {p['最久擱置（天）']} 天（{p['案件']}）" for p in pend)
        r = send_mail(conn, settings, tenant_id=tenant_id, case_id=None, send_type="到期提醒彙總",
                      doc_version=str(today), to=managers, cc=[],
                      subject=f"{tenant} 到期提醒彙總：{len(items)} 件" + (f"、待確認 {len(pend)} 位業務" if pend else ""),
                      body=body, actor=actor, now=now, holidays=cfg.common.holidays or ())
        results.append({"to": "主管彙總", **r})
        if _reached(r):
            sent_keys += [_item_key(t) for o in missing for t in by_owner[o]]
    if sent_keys:
        log_event(conn, tenant_id, None, EVENT_KIND, actor, day=today.isoformat(), items=sorted(set(sent_keys)))
        conn.commit()
    return {"owners": len(by_owner), "items": len(items), "results": results}
