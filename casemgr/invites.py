"""邀請碼開通與信箱登入（與 Apps Script 版相同的流程）。

1. 管理者替任何人、總經理替自己公司的業務主管與業務、業務主管替自己公司的業務，的在職人員產生一次性邀請碼，畫面只顯示一次，7 天內有效。
   資料庫只存邀請碼的雜湊與到期時間。
2. 員工在登入頁按「首次登入／重設密碼」，輸入公司信箱、邀請碼與新密碼，自己設定密碼；用過即失效。
3. 之後用公司信箱（或舊的帳號名稱）加密碼登入。
重設密碼也是同一流程：重新產生邀請碼即可。錯誤訊息一律相同，並沿用登入的連續失敗鎖定。
"""
from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Optional

from . import auth as A
from .cases import CaseError, log_event

INVITE_DAYS = 7
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 去掉 0/O、1/I 等易混字
BAD_INVITE = "信箱或邀請碼不正確，或邀請碼已過期／已使用。"
_INVITE_ITER = 120_000                              # 邀請碼一次性且 7 天到期，雜湊次數可低於密碼


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _norm_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def new_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
    return "-".join(raw[i:i + 4] for i in range(0, 12, 4))


# 誰可以替誰發碼：只往下開通，不能替同級或上級發碼（上級由管理後台開通）
SUBORDINATES = {"總經理": ("業務主管", "業務"), "業務主管": ("業務",)}


def can_issue(issuer: dict, target: sqlite3.Row) -> bool:
    """管理者可替任何人發碼；總經理替自己公司的業務主管與業務發碼；業務主管只替自己公司的業務發碼。"""
    if issuer.get("admin"):
        return True
    return (issuer.get("tenant_id") == target["tenant_id"]
            and target["role"] in SUBORDINATES.get(issuer.get("role"), ()))


def issue_invite(conn: sqlite3.Connection, staff_id: int, issuer: dict) -> tuple[str, str]:
    """產生邀請碼，回傳（明碼, 到期時間 ISO）。明碼只在這裡出現一次。"""
    row = conn.execute("SELECT * FROM staff WHERE id=?", (staff_id,)).fetchone()
    if row is None or not row["active"]:
        raise CaseError("此人員不在名單或已離職，不能發邀請碼")
    if not can_issue(issuer, row):
        raise CaseError("只能替自己公司、職等在你之下的人員產生邀請碼；同級或上級請由管理者開通")
    if not row["email"]:
        raise CaseError("此人員在名單上沒有信箱，請先補上信箱")
    code = new_code()
    expires = (_now() + timedelta(days=INVITE_DAYS)).isoformat(timespec="seconds")
    conn.execute("UPDATE staff SET invite_hash=?, invite_expires_at=? WHERE id=?",
                 (A.hash_password(_norm_code(code), iterations=_INVITE_ITER), expires, staff_id))
    log_event(conn, row["tenant_id"], None, "產生邀請碼", issuer.get("name") or A.ADMIN_NAME, staff=row["name"])
    conn.commit()
    return code, expires


def revoke_account(conn: sqlite3.Connection, staff_id: int, issuer: dict) -> None:
    """總經理（或管理者）停用下屬帳號：清掉帳號、密碼與未使用的邀請碼，所有裝置的記住登入一併失效。
    要再登入須重新發邀請碼。業務主管不能停用帳號。"""
    row = conn.execute("SELECT * FROM staff WHERE id=?", (staff_id,)).fetchone()
    if row is None:
        raise CaseError("找不到此人員")
    if not (issuer.get("admin") or issuer.get("role") == "總經理" and can_issue(issuer, row)):
        raise CaseError("只有總經理能停用自己公司下屬的帳號；總經理帳號請由管理者停用")
    if not row["account_status"]:
        raise CaseError("此人員目前沒有帳號")
    A.remove_account(conn, staff_id, issuer.get("name") or A.ADMIN_NAME)


def _free_username(conn: sqlite3.Connection, email: str, staff_id: int) -> str:
    local = A.normalize_username(email.split("@", 1)[0])
    base = "".join(ch for ch in local if ch.isascii() and (ch.isalnum() or ch in "_.-"))[:28]
    if len(base) < 3:
        base = (base + "user")[:28]
    name, n = base, 1
    while conn.execute("SELECT 1 FROM staff WHERE username=? AND id<>?", (name, staff_id)).fetchone():
        n += 1
        name = f"{base}{n}"
    return name


def redeem_invite(conn: sqlite3.Connection, email: str, code: str, new_password: str) -> dict:
    """用邀請碼設定（或重設）密碼。成功回傳登入身分。"""
    email_n = _norm_email(email)
    key = "invite:" + email_n
    if not email_n or not code or not new_password:
        raise CaseError("請輸入信箱、邀請碼與新密碼")
    if A.recent_failures(conn, key) >= A.MAX_FAILS:
        raise CaseError(A.LOCKED_OUT)
    row = conn.execute("SELECT * FROM staff WHERE lower(email)=? AND active=1", (email_n,)).fetchone()
    ok = bool(row and row["invite_hash"] and row["invite_expires_at"]
              and datetime.fromisoformat(row["invite_expires_at"]) > _now()
              and A.verify_password(_norm_code(code), row["invite_hash"]))
    if row is None:
        A.hash_password(_norm_code(code), iterations=_INVITE_ITER)   # 花費相近時間，不洩漏信箱是否存在
    if not ok:
        A._record_attempt(conn, key, False)
        conn.commit()
        raise CaseError(BAD_INVITE)
    username = row["username"] or _free_username(conn, email_n, row["id"])
    A.check_new_password(username, new_password)
    if row["account_status"] != A.ACTIVE:        # 重設密碼不佔新席次；首次開通要檢查席次（A5-04）
        from .platform_policy import check_seat
        check_seat(conn, row["tenant_id"])
    conn.execute("UPDATE staff SET username=?, password_hash=?, account_status=?, invite_hash=NULL,"
                 " invite_expires_at=NULL WHERE id=?",
                 (username, A.hash_password(new_password), A.ACTIVE, row["id"]))
    A._record_attempt(conn, key, True)
    log_event(conn, row["tenant_id"], None, "邀請碼設定密碼", row["name"])
    conn.commit()
    return A._session_user(conn.execute("SELECT * FROM staff WHERE id=?", (row["id"],)).fetchone())


def login_name(conn: sqlite3.Connection, identifier: str) -> str:
    """登入欄可填公司信箱或帳號名稱：信箱轉成對應的帳號名稱，查無則原樣交給 authenticate（回同一句錯誤）。"""
    ident = (identifier or "").strip()
    if "@" not in ident:
        return ident
    row = conn.execute("SELECT username FROM staff WHERE lower(email)=? AND active=1 AND username IS NOT NULL",
                       (_norm_email(ident),)).fetchone()
    return row["username"] if row else ident


def staff_overview(conn: sqlite3.Connection, tenant_id: Optional[int] = None) -> list[dict]:
    """發碼畫面用：人員、信箱、帳號狀態、邀請碼是否有效。"""
    sql = ("SELECT s.*, t.code AS tenant_code, t.name AS tenant_name FROM staff s JOIN tenants t ON t.id=s.tenant_id"
           " WHERE s.active=1")
    args: list = []
    if tenant_id is not None:
        sql += " AND s.tenant_id=?"
        args.append(tenant_id)
    out = []
    for r in conn.execute(sql + " ORDER BY t.id, s.role DESC, s.name", args):
        invite = ""
        if r["invite_hash"] and r["invite_expires_at"]:
            invite = "有效至 " + r["invite_expires_at"][:16].replace("T", " ") + " UTC" \
                if datetime.fromisoformat(r["invite_expires_at"]) > _now() else "已過期"
        out.append({"id": r["id"], "公司": r["tenant_name"], "姓名": r["name"], "職等": r["role"], "信箱": r["email"] or "",
                    "帳號狀態": r["account_status"] or "未開通", "邀請碼": invite})
    return out
