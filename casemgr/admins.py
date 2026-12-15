"""多位系統管理者。

- 主管理者：密碼雜湊放 Secrets 的 CASEMGR_ADMIN_PASSWORD_HASH，登入時帳號欄留空或填 admin。只有主管理者能新增、撤銷其他管理者。
- 其他管理者：主管理者輸入姓名與信箱後產生一次性設定碼（7 天內有效），本人到 /admin 用「首次設定密碼」設定自己的密碼。
- 撤銷後立即不能登入；紀錄保留。登入失敗鎖定沿用員工的規則（每個帳號分開計）。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from . import auth as A
from .cases import CaseError
from .invites import INVITE_DAYS, _INVITE_ITER, _norm_code, new_code

PRIMARY = "admin"
BAD_LOGIN = "管理者帳號或密碼不正確"
BAD_SETUP = "信箱或設定碼不正確，或設定碼已過期"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _email(v: str) -> str:
    return (v or "").strip().lower()


def login(conn, account: str, password: str, primary_hash: Optional[str]) -> dict:
    """回傳 {"name", "primary"}；失敗丟 CaseError。"""
    acc = _email(account)
    if acc in ("", PRIMARY):
        if not primary_hash:
            raise CaseError("尚未設定主管理者密碼（CASEMGR_ADMIN_PASSWORD_HASH）")
        if A.verify_admin(conn, password, primary_hash):
            return {"name": A.ADMIN_NAME, "primary": True}
        raise CaseError(BAD_LOGIN)
    key = "#admin:" + acc
    if A.recent_failures(conn, key) >= A.MAX_FAILS:
        raise CaseError(A.LOCKED_OUT)
    row = conn.execute("SELECT * FROM admins WHERE email=? AND active=1", (acc,)).fetchone()
    ok = bool(row and row["password_hash"] and A.verify_password(password, row["password_hash"]))
    if row is None:
        A.hash_password(password or "x")      # 花費相近時間，不洩漏帳號是否存在
    A._record_attempt(conn, key, ok)
    conn.commit()
    if not ok:
        raise CaseError(BAD_LOGIN)
    from .admin_ops import scope_for_email
    scope, code = scope_for_email(conn, row["email"])
    return {"name": f"管理者 {row['name']}", "primary": False, "id": row["id"], "scope": scope, "tenant_code": code}


def still_active(conn, session: dict) -> bool:
    """撤銷後，已登入的分頁下次操作就失效。"""
    if session.get("primary"):
        return True
    r = conn.execute("SELECT active FROM admins WHERE id=?", (session.get("id"),)).fetchone()
    return bool(r and r["active"])


def _require_primary(actor: dict) -> None:
    if not actor.get("primary"):
        raise CaseError("只有主管理者可以新增或撤銷管理者")


def create(conn, name: str, email: str, actor: dict) -> tuple[str, str]:
    """新增（或重新啟用、重發設定碼給）管理者，回傳（設定碼, 到期時間）。設定碼只出現這一次。"""
    _require_primary(actor)
    name, email = (name or "").strip(), _email(email)
    if not name or "@" not in email or email == PRIMARY:
        raise CaseError("請填寫姓名與有效的信箱")
    code = new_code()
    expires = (_now() + timedelta(days=INVITE_DAYS)).isoformat(timespec="seconds")
    h = A.hash_password(_norm_code(code), iterations=_INVITE_ITER)
    conn.execute("INSERT INTO admins (email, name, setup_hash, setup_expires_at, created_by) VALUES (?,?,?,?,?)"
                 " ON CONFLICT(email) DO UPDATE SET name=excluded.name, setup_hash=excluded.setup_hash,"
                 " setup_expires_at=excluded.setup_expires_at, active=1, revoked_at=NULL",
                 (email, name, h, expires, actor["name"]))
    conn.commit()
    return code, expires


def revoke(conn, admin_id: int, actor: dict) -> None:
    _require_primary(actor)
    conn.execute("UPDATE admins SET active=0, revoked_at=datetime('now'), password_hash=NULL, setup_hash=NULL,"
                 " setup_expires_at=NULL WHERE id=?", (admin_id,))
    conn.commit()


def setup_password(conn, email: str, code: str, new_password: str) -> None:
    acc = _email(email)
    key = "#admin-setup:" + acc
    if A.recent_failures(conn, key) >= A.MAX_FAILS:
        raise CaseError(A.LOCKED_OUT)
    row = conn.execute("SELECT * FROM admins WHERE email=? AND active=1", (acc,)).fetchone()
    ok = bool(row and row["setup_hash"] and row["setup_expires_at"]
              and datetime.fromisoformat(row["setup_expires_at"]) > _now()
              and A.verify_password(_norm_code(code), row["setup_hash"]))
    if not ok:
        A._record_attempt(conn, key, False)
        conn.commit()
        raise CaseError(BAD_SETUP)
    A.check_new_password(acc, new_password)
    conn.execute("UPDATE admins SET password_hash=?, setup_hash=NULL, setup_expires_at=NULL WHERE id=?",
                 (A.hash_password(new_password), row["id"]))
    A._record_attempt(conn, key, True)
    conn.commit()


def listing(conn) -> list[dict]:
    from .admin_ops import scope_for_email
    return [{"id": r["id"], "姓名": r["name"], "信箱": r["email"],
             "權限": "／".join(x for x in scope_for_email(conn, r["email"]) if x),
             "狀態": "已撤銷" if not r["active"] else ("已設定密碼" if r["password_hash"] else "待設定密碼"),
             "新增者": r["created_by"], "新增時間": r["created_at"][:16], "撤銷時間": (r["revoked_at"] or "")[:16]}
            for r in conn.execute("SELECT * FROM admins ORDER BY active DESC, id")]
