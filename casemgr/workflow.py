"""寄送流程：報價單與補件信。寄送成功才推進狀態。"""
from __future__ import annotations

from datetime import date

from .cases import CaseError, get_case, get_tenant, log_event, record_followup, render_followup_letter
from .config import Config
from .documents import build_quote_pdf, customer_quote_data
from .mailer import Attachment, MailSettings, mark_outbox_result, send_mail, trial_send
from .quotes import get_quote, sendable_problems


def _owner_email(conn, tenant_id: int, owner: str | None) -> list[str]:
    if not owner:
        return []
    row = conn.execute("SELECT email FROM staff WHERE tenant_id=? AND name=? AND active=1",
                       (tenant_id, owner)).fetchone()
    return [row["email"]] if row and row["email"] else []


def _mark_quote_sent(conn, tenant_id: int, quote, sent_on: date, actor: str, mode: str = "live") -> None:
    """測試模式寄到測試信箱時，流程可以往下測，但標記 sent_mode='test'，正式寄送待辦仍保留（S6-03）。"""
    conn.execute("UPDATE quotes SET status='已寄出', sent_on=?, sent_mode=? WHERE id=?",
                 (sent_on.isoformat(), mode, quote["id"]))
    log_event(conn, tenant_id, quote["case_id"], "報價已寄出", actor, version=quote["version"], sent_on=sent_on, mode=mode)
    conn.commit()


def send_quote(conn, cfg: Config, settings: MailSettings, tenant_id: int, quote_id: int, sent_on: date,
               actor: str) -> dict:
    q = get_quote(conn, tenant_id, quote_id)
    case = get_case(conn, tenant_id, q["case_id"])
    tenant = get_tenant(conn, tenant_id)
    data = customer_quote_data(conn, cfg, tenant_id, quote_id)
    att = Attachment(f"{data['quote_no']}.pdf", build_quote_pdf(data), "application/pdf")

    def precheck():
        problems = sendable_problems(conn, tenant_id, quote_id)
        # 附件內容必須與寄送當下的已核准版本一致
        if customer_quote_data(conn, cfg, tenant_id, quote_id) != data:
            problems.append("報價內容在產生附件後有異動")
        return problems

    body = _quote_body(case, tenant, data)
    r = send_mail(conn, settings, tenant_id=tenant_id, case_id=case["id"], send_type="報價",
                  doc_version=f"v{q['version']}", to=[case["contact_email"] or ""],
                  cc=_owner_email(conn, tenant_id, case["owner"]), subject=f"[{data['quote_no']}] 報價單",
                  body=body, actor=actor, attachment=att, precheck=precheck,
                  holidays=cfg.common.holidays or ())
    if r["status"] == "已寄出":       # 測試模式寄出的只到測試信箱：標記 test，正式寄送待辦保留（S6-03）
        _mark_quote_sent(conn, tenant_id, q, sent_on, actor, mode="test" if settings.mode == "test" else "live")
    return r


def send_followup(conn, cfg: Config, settings: MailSettings, tenant_id: int, case_id: int, sent_on: date,
                  actor: str) -> dict:
    letter = render_followup_letter(conn, cfg, tenant_id, case_id)
    if letter["phone_todo"]:
        raise CaseError("沒有登記信箱，不可寄信，請改走電話待辦")
    if not letter["items"] and not letter["confirms"]:
        raise CaseError("沒有待補或待客戶確認的資料，不需寄補件信")
    case = get_case(conn, tenant_id, case_id)
    r = send_mail(conn, settings, tenant_id=tenant_id, case_id=case_id, send_type="補件",
                  doc_version=sent_on.isoformat(), to=[letter["to"]],
                  cc=_owner_email(conn, tenant_id, case["owner"]), subject=letter["subject"],
                  body=letter["body"], actor=actor, holidays=cfg.common.holidays or ())
    if r["status"] == "已寄出":
        r["due_on"] = record_followup(conn, cfg, tenant_id, case_id, sent_on, actor)
    return r


def send_ai_followup(conn, cfg: Config, settings: MailSettings, tenant_id: int, case_id: int, subject: str,
                     body: str, sent_on: date, actor: str) -> dict:
    """寄出業務確認過的 AI 跟進信（只有負責業務）。同一份內容不會重複寄；寄出後開始算追問期限。"""
    import hashlib
    case = get_case(conn, tenant_id, case_id)
    if (case["owner"] or "").strip() != (actor or "").strip():
        raise CaseError("只有案件負責業務可以寄跟進信")
    subject, body = (subject or "").strip(), (body or "").strip()
    if not subject or len(body) < 10:
        raise CaseError("請填寫主旨與內文")
    if not case["contact_email"]:
        raise CaseError("沒有登記信箱，不可寄信，請改走電話待辦")
    version = hashlib.sha256((subject + "\n" + body).encode()).hexdigest()[:12]
    r = send_mail(conn, settings, tenant_id=tenant_id, case_id=case_id, send_type="跟進信", doc_version=version,
                  to=[case["contact_email"]], cc=_owner_email(conn, tenant_id, case["owner"]), subject=subject,
                  body=body, actor=actor, holidays=cfg.common.holidays or ())
    if r["status"] == "已寄出":
        r["due_on"] = record_followup(conn, cfg, tenant_id, case_id, sent_on, actor)
    return r


def resolve_uncertain(conn, cfg: Config, tenant_id: int, outbox_id: int, delivered: bool, sent_on: date,
                      actor: str, note: str) -> None:
    row = conn.execute("SELECT * FROM outbox WHERE id=? AND tenant_id=?", (outbox_id, tenant_id)).fetchone()
    mark_outbox_result(conn, tenant_id, outbox_id, delivered, actor, note)
    if not delivered or row is None:
        return
    if row["send_type"] == "報價":
        q = conn.execute("SELECT * FROM quotes WHERE case_id=? AND version=?",
                         (row["case_id"], int(row["doc_version"].lstrip("v")))).fetchone()
        if q is not None:
            _mark_quote_sent(conn, tenant_id, q, sent_on, actor)
    elif row["send_type"] == "補件":
        record_followup(conn, cfg, tenant_id, row["case_id"], date.fromisoformat(row["doc_version"]), actor)
    elif row["send_type"] == "跟進信":
        record_followup(conn, cfg, tenant_id, row["case_id"], sent_on, actor)


# ---------- 試寄（一律改寄測試信箱，不推進任何狀態） ----------

def _quote_body(case, tenant, data) -> str:
    return (f"{case['company_name']} 您好：\n\n附件為本次報價單（{data['quote_no']}），"
            f"含稅總價 {data['total_incl_tax']:,} 元，報價有效至 {data['valid_until']}。\n"
            f"如有任何問題歡迎直接回覆本信。\n\n{tenant['name']} 業務團隊")


def trial_quote(conn, cfg: Config, settings: MailSettings, tenant_id: int, quote_id: int, actor: str) -> dict:
    q = get_quote(conn, tenant_id, quote_id)
    case = get_case(conn, tenant_id, q["case_id"])
    data = customer_quote_data(conn, cfg, tenant_id, quote_id)
    att = Attachment(f"{data['quote_no']}.pdf", build_quote_pdf(data), "application/pdf")
    return trial_send(conn, settings, tenant_id=tenant_id, case_id=case["id"], kind="報價",
                      to=[case["contact_email"] or "（未登記）"], cc=_owner_email(conn, tenant_id, case["owner"]),
                      subject=f"[{data['quote_no']}] 報價單", body=_quote_body(case, get_tenant(conn, tenant_id), data),
                      actor=actor, attachment=att)


def trial_followup_letter(conn, cfg: Config, settings: MailSettings, tenant_id: int, case_id: int, actor: str) -> dict:
    letter = render_followup_letter(conn, cfg, tenant_id, case_id)
    if not letter["items"] and not letter["confirms"]:
        raise CaseError("沒有待補或待客戶確認的資料，不需寄補件信")
    case = get_case(conn, tenant_id, case_id)
    return trial_send(conn, settings, tenant_id=tenant_id, case_id=case_id, kind="補件",
                      to=[letter["to"] or "（未登記）"], cc=_owner_email(conn, tenant_id, case["owner"]),
                      subject=letter["subject"], body=letter["body"], actor=actor)


def trial_text(conn, settings: MailSettings, tenant_id: int, case_id, kind: str, subject: str, body: str,
               actor: str, to: list[str], attachment=None) -> dict:
    if not (subject or "").strip() or not (body or "").strip():
        raise CaseError("請填寫主旨與內文")
    return trial_send(conn, settings, tenant_id=tenant_id, case_id=case_id, kind=kind, to=to or ["（未登記）"],
                      cc=[], subject=subject.strip(), body=body.strip(), actor=actor, attachment=attachment)
