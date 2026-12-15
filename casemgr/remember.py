"""登入憑證：每個分頁各自登入；「保持登入」只讓同一台裝置的新分頁可以一鍵選擇繼續。

- 分頁憑證存在瀏覽器的 sessionStorage（每個分頁各一份），重新整理或伺服器重連後自動恢復同一個身分，
  不會被其他分頁登入的帳號取代。
- 保持登入的憑證存在 cookie（整台瀏覽器共用）；新分頁不會自動套用，只顯示「以某某身分繼續」讓使用者確認。

- 登入成功發一組隨機憑證存在瀏覽器 cookie；資料庫只存它的 SHA-256。
- 每次回來都重新查核：憑證未過期、帳號在職且已開通、密碼沒改過（改密碼、重設、停用、離職都會讓舊憑證失效）。
- 登出只刪這台裝置的憑證；改密碼或停用帳號時刪掉該帳號所有裝置的憑證。
- 系統管理者不提供保持登入。
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from .auth import ACTIVE, _session_user

COOKIE = "cq_session"
DAYS = 7
_FMT = "%Y-%m-%d %H:%M:%S"


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _stamp(password_hash: Optional[str]) -> str:
    return hashlib.sha256((password_hash or "").encode()).hexdigest()[:16]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def issue(conn, staff_id: int, days: int = DAYS, now: Optional[datetime] = None) -> str:
    now = now or _now()
    row = conn.execute("SELECT password_hash FROM staff WHERE id=?", (staff_id,)).fetchone()
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM login_sessions WHERE expires_at < ?", (now.strftime(_FMT),))
    conn.execute("INSERT INTO login_sessions (token_hash, staff_id, stamp, expires_at) VALUES (?,?,?,?)",
                 (_h(token), staff_id, _stamp(row["password_hash"] if row else ""),
                  (now + timedelta(days=days)).strftime(_FMT)))
    conn.commit()
    return token


def resume(conn, token: Optional[str], now: Optional[datetime] = None) -> Optional[dict]:
    """有效就回傳登入身分（同 auth.authenticate 的格式），否則 None 並刪掉無效憑證。"""
    if not isinstance(token, str) or not token or len(token) > 200:
        return None
    now = now or _now()
    s = conn.execute("SELECT * FROM login_sessions WHERE token_hash=?", (_h(token),)).fetchone()
    if s is None:
        return None
    staff = conn.execute("SELECT * FROM staff WHERE id=? AND active=1 AND account_status=?",
                         (s["staff_id"], ACTIVE)).fetchone()
    if s["expires_at"] < now.strftime(_FMT) or staff is None or _stamp(staff["password_hash"]) != s["stamp"]:
        conn.execute("DELETE FROM login_sessions WHERE token_hash=?", (_h(token),))
        conn.commit()
        return None
    conn.execute("UPDATE login_sessions SET last_seen=? WHERE token_hash=?", (now.strftime(_FMT), _h(token)))
    conn.commit()
    return _session_user(staff)


def check(conn, token: Optional[str], staff_id: int, now: Optional[datetime] = None) -> bool:
    """唯讀核對：分頁憑證仍有效且屬於同一個帳號（不更新最後使用時間，避免每次換頁都寫資料庫）。"""
    if not isinstance(token, str) or not token:
        return False
    now = now or _now()
    s = conn.execute("SELECT * FROM login_sessions WHERE token_hash=?", (_h(token),)).fetchone()
    if s is None or s["staff_id"] != staff_id or s["expires_at"] < now.strftime(_FMT):
        return False
    staff = conn.execute("SELECT password_hash FROM staff WHERE id=? AND active=1 AND account_status=?",
                         (staff_id, ACTIVE)).fetchone()
    return staff is not None and _stamp(staff["password_hash"]) == s["stamp"]


def revoke(conn, token: Optional[str]) -> None:
    if isinstance(token, str) and token:
        conn.execute("DELETE FROM login_sessions WHERE token_hash=?", (_h(token),))
        conn.commit()


def revoke_all(conn, staff_id: int) -> int:
    n = conn.execute("DELETE FROM login_sessions WHERE staff_id=?", (staff_id,)).rowcount
    conn.commit()
    return n
