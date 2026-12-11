"""從公司信箱自動收信建案（Gmail IMAP＋應用程式密碼，不需另裝套件）。

- 每家試用公司一個信箱，設定放 Streamlit Secrets 的 [mailboxes.<公司代碼>]：
  user、app_password、folder（預設 INBOX）、days（第一次往回收幾天，預設 7）。
- 只讀取（BODY.PEEK），不會把信標成已讀、也不刪信。
- 每封信交給既有的 ingest_file：雜信隔離、轉寄去重、可疑內容標示、規則式歸案都沿用；重複收到也只計一次。
- 記住上次收到的 UID（events 的「自動收信」紀錄），下次只收新的；單次最多 MAX_PER_RUN 封，避免畫面卡住。
"""
from __future__ import annotations

import imaplib
import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Optional

from .cases import log_event
from .config import Config
from .ingest import ingest_file

EVENT_KIND = "自動收信"
MAX_PER_RUN = 50


@dataclass(frozen=True)
class Mailbox:
    user: str
    app_password: str
    folder: str = "INBOX"
    days: int = 7
    host: str = "imap.gmail.com"

    @classmethod
    def from_secret(cls, value) -> Optional["Mailbox"]:
        if not value or not value.get("user") or not value.get("app_password"):
            return None
        return cls(str(value["user"]), str(value["app_password"]).replace(" ", ""),
                   str(value.get("folder") or "INBOX"), int(value.get("days") or 7),
                   str(value.get("host") or "imap.gmail.com"))


def last_uid(conn, tenant_id: int, mailbox: Mailbox) -> tuple[int, int]:
    """回傳（UIDVALIDITY, 上次 UID）；沒收過回傳 (0, 0)。"""
    for r in conn.execute("SELECT detail FROM events WHERE tenant_id=? AND kind=? ORDER BY id DESC",
                          (tenant_id, EVENT_KIND)):
        d = json.loads(r["detail"] or "{}")
        if d.get("mailbox") == f"{mailbox.user}/{mailbox.folder}" and d.get("last_uid"):
            return int(d.get("uidvalidity") or 0), int(d["last_uid"])
    return 0, 0


def _connect(mailbox: Mailbox) -> imaplib.IMAP4_SSL:
    imap = imaplib.IMAP4_SSL(mailbox.host, timeout=30)
    imap.login(mailbox.user, mailbox.app_password)
    return imap


def fetch_new(conn, cfg: Config, tenant_id: int, mailbox: Mailbox, actor: str = "自動收信",
              today: Optional[date] = None, connect: Callable[[Mailbox], object] = _connect) -> dict:
    """收新信並匯入。回傳 {"收到", "結果": [...], "錯誤"}。"""
    today = today or date.today()
    out = {"收到": 0, "結果": [], "錯誤": ""}
    try:
        imap = connect(mailbox)
    except (imaplib.IMAP4.error, OSError) as e:
        out["錯誤"] = f"無法登入信箱：{type(e).__name__}（請檢查帳號與應用程式密碼）"
        return out
    try:
        typ, _ = imap.select(f'"{mailbox.folder}"', readonly=True)
        if typ != "OK":
            out["錯誤"] = f"找不到信件匣：{mailbox.folder}"
            return out
        typ, data = imap.response("UIDVALIDITY")
        validity = int((data or [b"0"])[0] or 0) if typ == "OK" and data and data[0] else 0
        prev_validity, prev_uid = last_uid(conn, tenant_id, mailbox)
        if prev_uid and prev_validity == validity:
            typ, data = imap.uid("SEARCH", None, f"UID {prev_uid + 1}:*")
        else:   # 第一次收，或信箱重建過：往回收 days 天
            since = (today - timedelta(days=mailbox.days)).strftime("%d-%b-%Y")
            typ, data = imap.uid("SEARCH", None, f"SINCE {since}")
        uids = sorted(int(x) for x in (data[0] or b"").split() if int(x) > prev_uid or prev_validity != validity)
        uids = uids[:MAX_PER_RUN]
        top = prev_uid if prev_validity == validity else 0
        for uid in uids:
            typ, msg = imap.uid("FETCH", str(uid), "(BODY.PEEK[])")
            raw = next((part[1] for part in msg or [] if isinstance(part, tuple)), None)
            if typ != "OK" or raw is None:
                continue
            r = ingest_file(conn, cfg, tenant_id, f"信箱-{uid}.eml", raw, actor, base_date=today)
            out["結果"].append(r)
            top = max(top, uid)
        out["收到"] = len(out["結果"])
        log_event(conn, tenant_id, None, EVENT_KIND, actor, mailbox=f"{mailbox.user}/{mailbox.folder}",
                  uidvalidity=validity, last_uid=top, count=out["收到"], more=len(uids) == MAX_PER_RUN)
        conn.commit()
    except (imaplib.IMAP4.error, OSError) as e:
        out["錯誤"] = f"收信中斷：{type(e).__name__}，已收到的信已保存，下次會從中斷處繼續"
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    return out


def mask_address(user: str) -> str:
    """畫面顯示用：a****@gmail.com。"""
    return re.sub(r"^(.)[^@]*", r"\1****", user)
