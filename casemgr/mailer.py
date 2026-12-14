"""寄信與寄送佇列。

模式（環境變數 MAIL_MODE）：
- dryrun（預設）：不連 SMTP，把信存成 .eml 到 MAIL_OUTBOX_DIR 供預覽。狀態記為「未寄出（預覽）」，
  不算寄出：報價不會變成已寄出、補件信不會開始算追問期限；之後設定好信箱仍可正式寄出。
- test：經 SMTP 實際投遞，但收件與副本一律改寄到 MAIL_TEST_TO 許可測試地址，原收件人寫在信件標頭。
- live：寄給真正的登記窗口。試辦期間不要使用。

寄送節制（只管 test／live，dryrun 預覽隨時可產生）：
- MAIL_WORK_HOURS：上班時間，例如 09:00-18:00；非工作日或時段外不寄，記為「延後寄送」。空白＝不限。
- MAIL_DAILY_LIMIT：每家公司每天最多實際投遞幾封（已寄出＋寄送中＋結果不明）；達上限記為「延後寄送」。0＝不限。
- MAIL_TZ：判斷上班時間與「今天」的時區，預設 Asia/Taipei。
延後寄送的信沒有送出，之後重按寄出（或隔天排程重跑）即可再寄。

寄送以「租戶｜案件｜類型｜版本」為唯一鍵：已寄出不重寄；結果不明時停下來等人工核對，避免盲目重寄。
"""
from __future__ import annotations

import hashlib
import os
import smtplib
import uuid
import socket
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Iterable, Optional
from zoneinfo import ZoneInfo

from .cases import CaseError, log_event


@dataclass(frozen=True)
class MailSettings:
    mode: str = "dryrun"
    host: str = ""
    port: int = 587
    user: str = ""
    password: str = ""
    sender: str = ""
    test_to: str = ""
    outbox_dir: str = "data/outbox"
    use_ssl: bool = False
    work_hours: str = ""       # "09:00-18:00"；空白＝不限
    daily_limit: int = 0       # 0＝不限
    per_person_limit: int = 20  # 每位員工每天寄給客戶的信（報價、補件、跟進信）；0＝不限
    tz: str = "Asia/Taipei"

    @classmethod
    def from_env(cls) -> "MailSettings":
        e = os.environ
        return cls(mode=e.get("MAIL_MODE", "dryrun"), host=e.get("SMTP_HOST", ""),
                   port=int(e.get("SMTP_PORT", "587")), user=e.get("SMTP_USER", ""),
                   password=e.get("SMTP_PASSWORD", ""), sender=e.get("MAIL_FROM", ""),
                   test_to=e.get("MAIL_TEST_TO", ""), outbox_dir=e.get("MAIL_OUTBOX_DIR", "data/outbox"),
                   use_ssl=e.get("SMTP_SSL", "") == "1", work_hours=e.get("MAIL_WORK_HOURS", "").strip(),
                   daily_limit=int(e.get("MAIL_DAILY_LIMIT", "0") or 0),
                   per_person_limit=int(e.get("MAIL_DAILY_LIMIT_PER_PERSON", "20") or 0), tz=e.get("MAIL_TZ", "Asia/Taipei"))

    def check(self) -> None:
        if self.mode not in ("dryrun", "test", "live"):
            raise CaseError(f"MAIL_MODE 不合法：{self.mode}")
        if self.mode == "test" and not self.test_to:
            raise CaseError("測試模式需設定 MAIL_TEST_TO（許可測試地址）")
        if self.mode in ("test", "live") and not self.host:
            raise CaseError("請設定 SMTP_HOST")
        if self.mode in ("test", "live") and not self.sender:
            raise CaseError("請設定 MAIL_FROM（寄件人地址）")
        if self.work_hours:
            self.hours()
        if self.daily_limit < 0:
            raise CaseError("MAIL_DAILY_LIMIT 不可小於 0")

    def hours(self) -> Optional[tuple[time, time]]:
        if not self.work_hours:
            return None
        try:
            a, b = (time.fromisoformat(x.strip()) for x in self.work_hours.split("-"))
        except ValueError:
            raise CaseError(f"MAIL_WORK_HOURS 格式應為 09:00-18:00：{self.work_hours}") from None
        if a >= b:
            raise CaseError("MAIL_WORK_HOURS 開始時間要早於結束時間")
        return a, b


@dataclass
class Attachment:
    filename: str
    content: bytes
    mime: str = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


PREVIEW = "未寄出（預覽）"
DEFERRED = "延後寄送"
COUNTED = ("已寄出", "寄送中", "結果不明")


def _local_now(settings: MailSettings, now: Optional[datetime]) -> datetime:
    tz = ZoneInfo(settings.tz)
    if now is None:
        return datetime.now(tz)
    return now.replace(tzinfo=tz) if now.tzinfo is None else now.astimezone(tz)


def sent_today(conn, settings: MailSettings, tenant_id: int, now: Optional[datetime] = None) -> int:
    """今天（依 MAIL_TZ）這家公司已實際投遞的封數。outbox.at 存的是 UTC。"""
    local = _local_now(settings, now)
    start = datetime.combine(local.date(), time(0), local.tzinfo).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    fmt = "%Y-%m-%d %H:%M:%S"
    q = f"SELECT COUNT(*) FROM outbox WHERE tenant_id=? AND status IN ({','.join('?' * len(COUNTED))}) AND at>=? AND at<?"
    return conn.execute(q, (tenant_id, *COUNTED, start.strftime(fmt), end.strftime(fmt))).fetchone()[0]


CUSTOMER_TYPES = ("報價", "補件", "跟進信")


def _today_utc_range(settings: MailSettings, now: Optional[datetime]) -> tuple[str, str]:
    local = _local_now(settings, now)
    start = datetime.combine(local.date(), time(0), local.tzinfo).astimezone(timezone.utc)
    fmt = "%Y-%m-%d %H:%M:%S"
    return start.strftime(fmt), (start + timedelta(days=1)).strftime(fmt)


def sent_today_by(conn, settings: MailSettings, tenant_id: int, actor: str, now: Optional[datetime] = None) -> int:
    """今天這位員工寄給客戶（報價、補件、跟進信）的實際投遞封數。"""
    a, b = _today_utc_range(settings, now)
    q = (f"SELECT COUNT(*) FROM outbox WHERE tenant_id=? AND actor=? AND send_type IN ({','.join('?' * len(CUSTOMER_TYPES))})"
         f" AND status IN ({','.join('?' * len(COUNTED))}) AND at>=? AND at<?")
    return conn.execute(q, (tenant_id, actor, *CUSTOMER_TYPES, *COUNTED, a, b)).fetchone()[0]


def defer_reason(conn, settings: MailSettings, tenant_id: int, now: Optional[datetime] = None,
                 holidays: Iterable[date] = (), actor: str = "", send_type: str = "") -> Optional[str]:
    """現在不該實際投遞的原因；可以寄回傳 None。dryrun 一律可以。"""
    if settings.mode == "dryrun":
        return None
    local = _local_now(settings, now)
    hours = settings.hours()
    if hours:
        if local.weekday() >= 5 or local.date() in set(holidays or ()):
            return f"非工作日（{local:%Y-%m-%d}），上班日再寄"
        if not (hours[0] <= local.time() < hours[1]):
            return f"非上班時間（{settings.work_hours}，現在 {local:%H:%M}）"
    if settings.daily_limit and sent_today(conn, settings, tenant_id, now) >= settings.daily_limit:
        return f"已達每日寄送上限 {settings.daily_limit} 封"
    if (settings.per_person_limit and actor and send_type in CUSTOMER_TYPES
            and sent_today_by(conn, settings, tenant_id, actor, now) >= settings.per_person_limit):
        return f"你今天寄給客戶的信已達上限 {settings.per_person_limit} 封"
    return None


class SendUncertain(Exception):
    """已送出請求但不知道對方是否收到。"""


def _deliver(settings: MailSettings, msg: EmailMessage, recipients: list[str], key: str) -> None:
    if settings.mode == "dryrun":
        d = Path(settings.outbox_dir)
        d.mkdir(parents=True, exist_ok=True)
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in key)
        (d / f"{datetime.now():%Y%m%d-%H%M%S}-{safe}.eml").write_bytes(bytes(msg))
        return
    cls = smtplib.SMTP_SSL if settings.use_ssl else smtplib.SMTP
    try:
        with cls(settings.host, settings.port, timeout=30) as s:
            if not settings.use_ssl:
                s.starttls()
            if settings.user:
                s.login(settings.user, settings.password)
            s.send_message(msg, to_addrs=recipients)
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPAuthenticationError,
            smtplib.SMTPConnectError, ConnectionRefusedError, socket.gaierror):
        raise  # 明確失敗：信沒有送出
    except (smtplib.SMTPServerDisconnected, socket.timeout, TimeoutError, smtplib.SMTPDataError) as exc:
        raise SendUncertain(str(exc)) from exc


def send_mail(conn, settings: MailSettings, *, tenant_id: int, case_id: Optional[int], send_type: str,
              doc_version: str, to: list[str], cc: list[str], subject: str, body: str, actor: str,
              attachment: Optional[Attachment] = None,
              precheck: Optional[Callable[[], list[str]]] = None, now: Optional[datetime] = None,
              holidays: Iterable[date] = ()) -> dict:
    """回傳 {"status": 已寄出／已寄過／失敗／結果不明／未寄出（預覽）／延後寄送, ...}。"""
    settings.check()
    if not to or not all(to):
        raise CaseError("沒有收件地址，不可寄信")
    key = f"{tenant_id}|{case_id or '-'}|{send_type}|{doc_version}"
    prev = conn.execute("SELECT * FROM outbox WHERE dedup_key=?", (key,)).fetchone()
    if prev is not None:
        if prev["status"] == "已寄出":
            return {"status": "已寄過", "outbox_id": prev["id"], "note": "同一版本已寄出，不重寄"}
        if prev["status"] in ("寄送中", "結果不明"):
            raise CaseError("上次寄送結果不明，請先人工確認對方是否收到，再到寄送紀錄標記結果")
    # 寄送前重新查核（核准、收件人、附件等）
    if precheck:
        problems = precheck()
        if problems:
            raise CaseError("寄送前檢查未通過：" + "；".join(problems))

    msg = EmailMessage()
    msg["From"] = settings.sender or "（未設定寄件人）"
    msg["Subject"] = f"[測試] {subject}" if settings.mode == "test" else subject
    delivered = to + cc
    if settings.mode == "test":
        msg["To"] = settings.test_to
        msg["X-Original-To"] = ", ".join(to)
        if cc:
            msg["X-Original-Cc"] = ", ".join(cc)
        delivered = [settings.test_to]
    else:
        msg["To"] = ", ".join(to)
        if cc:
            msg["Cc"] = ", ".join(cc)
    msg.set_content(body)
    if attachment:
        maintype, subtype = attachment.mime.split("/", 1)
        msg.add_attachment(attachment.content, maintype=maintype, subtype=subtype, filename=attachment.filename)

    fields = (tenant_id, case_id, key, send_type, doc_version, ", ".join(to), ", ".join(cc) or None,
              ", ".join(delivered), subject, attachment.sha256 if attachment else None, actor)
    reason = defer_reason(conn, settings, tenant_id, now, holidays, actor, send_type)
    start_status = DEFERRED if reason else "寄送中"
    if prev is None:
        cur = conn.execute(
            "INSERT INTO outbox (tenant_id, case_id, dedup_key, send_type, doc_version, to_addr, cc_addr,"
            " delivered_to, subject, attachment_sha256, actor, status, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            fields + (start_status, reason))
        oid = cur.lastrowid
    else:  # 上次明確失敗、只是預覽或延後，可重寄
        oid = prev["id"]
        conn.execute("UPDATE outbox SET to_addr=?, cc_addr=?, delivered_to=?, subject=?, attachment_sha256=?,"
                     " actor=?, status=?, error=?, at=datetime('now') WHERE id=?",
                     (fields[5], fields[6], fields[7], subject, fields[9], actor, start_status, reason, oid))
    conn.commit()
    if reason:
        log_event(conn, tenant_id, case_id, f"寄送{send_type}", actor, status=DEFERRED, version=doc_version,
                  mode=settings.mode, error=reason)
        conn.commit()
        return {"status": DEFERRED, "outbox_id": oid, "error": reason, "delivered_to": []}

    try:
        _deliver(settings, msg, delivered, key)
        status, err = (PREVIEW, None) if settings.mode == "dryrun" else ("已寄出", None)
    except SendUncertain as exc:
        status, err = "結果不明", str(exc)
    except Exception as exc:  # noqa: BLE001
        status, err = "失敗", f"{type(exc).__name__}: {exc}"
    conn.execute("UPDATE outbox SET status=?, error=? WHERE id=?", (status, err, oid))
    log_event(conn, tenant_id, case_id, f"寄送{send_type}", actor, status=status, version=doc_version,
              delivered_to=delivered, mode=settings.mode, error=err)
    conn.commit()
    return {"status": status, "outbox_id": oid, "error": err, "delivered_to": delivered}


def mark_outbox_result(conn, tenant_id: int, outbox_id: int, delivered: bool, actor: str, note: str) -> None:
    """人工核對「結果不明」的寄送：確認已收到標為已寄出，否則標為失敗以便重試。"""
    row = conn.execute("SELECT * FROM outbox WHERE id=? AND tenant_id=?", (outbox_id, tenant_id)).fetchone()
    if row is None or row["status"] not in ("結果不明", "寄送中"):
        raise CaseError("只有結果不明的寄送需要人工核對")
    status = "已寄出" if delivered else "失敗"
    conn.execute("UPDATE outbox SET status=?, error=COALESCE(error,'') || ? WHERE id=?",
                 (status, f"｜人工核對：{note}", outbox_id))
    log_event(conn, tenant_id, row["case_id"], "人工核對寄送結果", actor, outbox_id=outbox_id, status=status, note=note)
    conn.commit()


TRIAL_PER_MINUTE = 2
TRIAL_PER_DAY = 10


def trial_send(conn, settings: MailSettings, *, tenant_id: int, case_id: Optional[int], kind: str, to: list[str],
               cc: list[str], subject: str, body: str, actor: str, attachment: Optional[Attachment] = None,
               now: Optional[datetime] = None) -> dict:
    """試寄：一律改寄測試信箱（dryrun 時只存預覽），不受上班時間與每日上限限制，也不推進任何狀態。
    每人每分鐘最多 2 封、24 小時內最多 10 封。"""
    from dataclasses import replace
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(tzinfo=None)
    fmt = "%Y-%m-%d %H:%M:%S"

    def count(delta):
        return conn.execute("SELECT COUNT(*) FROM outbox WHERE tenant_id=? AND actor=? AND send_type LIKE '試寄%'"
                            " AND at>=?", (tenant_id, actor, (now_utc - delta).strftime(fmt))).fetchone()[0]
    if count(timedelta(minutes=1)) >= TRIAL_PER_MINUTE:
        raise CaseError("試寄太頻繁，請 1 分鐘後再試")
    if count(timedelta(hours=24)) >= TRIAL_PER_DAY:
        raise CaseError(f"24 小時內最多試寄 {TRIAL_PER_DAY} 封")
    mode = "dryrun" if settings.mode == "dryrun" else "test"
    if mode == "test" and not settings.test_to:
        raise CaseError("請先設定 MAIL_TEST_TO（測試信箱）才能試寄")
    s = replace(settings, mode=mode, work_hours="", daily_limit=0, per_person_limit=0)
    return send_mail(conn, s, tenant_id=tenant_id, case_id=case_id, send_type="試寄" + kind,
                     doc_version=f"trial-{uuid.uuid4().hex[:12]}", to=to, cc=cc, subject="[試寄] " + subject,
                     body=body, actor=actor, attachment=attachment, now=now)
