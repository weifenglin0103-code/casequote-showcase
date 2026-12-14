"""其他管理者同步到 Supabase 的 casemgr_admins 資料表（建表語法：docs/supabase_admins.sql）。

和員工帳號的 casemgr_credentials 一樣：新增、設定密碼、撤銷後立即寫上去；App 啟動時從 Supabase 還原。
資料表不存在或沒設定 Supabase 時不影響使用，只靠資料庫備份。只傳雜湊與狀態，不傳明碼。
"""
from __future__ import annotations

from typing import Callable, Optional

from .cred_store import SupabaseStore

TABLE = "casemgr_admins"
_FIELDS = ("email", "name", "password_hash", "setup_hash", "setup_expires_at", "created_by", "created_at",
           "revoked_at")


def from_secrets(secret: Callable[[str], Optional[str]]) -> Optional[SupabaseStore]:
    url, key = secret("SUPABASE_URL"), secret("SUPABASE_SERVICE_ROLE_KEY")
    return SupabaseStore(url, key, table=TABLE, conflict="email") if url and key else None


def _row(r) -> dict:
    return {**{f: r[f] for f in _FIELDS}, "active": bool(r["active"])}


def push(conn, store, email: str) -> None:
    if store is None:
        return
    r = conn.execute("SELECT * FROM admins WHERE email=?", (email,)).fetchone()
    if r is not None:
        store.upsert([_row(r)])


def pull(conn, store, rows: Optional[list] = None) -> int:
    """Supabase → SQLite（以 Supabase 為準）。回傳還原筆數。"""
    n = 0
    for row in (store.fetch_all() if rows is None else rows):
        if not row.get("email") or not row.get("name"):
            continue
        conn.execute("INSERT INTO admins (email, name, password_hash, setup_hash, setup_expires_at, active, created_by,"
                     " created_at, revoked_at) VALUES (?,?,?,?,?,?,?,COALESCE(?, datetime('now')),?)"
                     " ON CONFLICT(email) DO UPDATE SET name=excluded.name, password_hash=excluded.password_hash,"
                     " setup_hash=excluded.setup_hash, setup_expires_at=excluded.setup_expires_at,"
                     " active=excluded.active, revoked_at=excluded.revoked_at",
                     (row["email"], row["name"], row.get("password_hash"), row.get("setup_hash"),
                      row.get("setup_expires_at"), int(bool(row.get("active", True))), row.get("created_by") or "?",
                      row.get("created_at"), row.get("revoked_at")))
        n += 1
    conn.commit()
    return n


def sync_on_start(conn, store) -> tuple[int, int]:
    """啟動時：先還原 Supabase 上的管理者，再把只在本機（資料庫備份還原來的）的補上去。"""
    remote = store.fetch_all()
    pulled = pull(conn, store, remote)
    have = {r.get("email") for r in remote}
    missing = [_row(r) for r in conn.execute("SELECT * FROM admins") if r["email"] not in have]
    store.upsert(missing)
    return pulled, len(missing)
