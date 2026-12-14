"""帳號憑證的持久儲存（Supabase）。

Streamlit Community Cloud 的 SQLite 在 App 重啟後會清空，所以帳號名稱、密碼雜湊、帳號狀態與邀請碼雜湊
另外存一份到 Supabase 的 casemgr_credentials 資料表；App 啟動時再寫回 SQLite。案件資料仍只在 SQLite。

設定（Streamlit Secrets 或環境變數，兩個都有才啟用；沒設定時一切照舊只用 SQLite）：
  SUPABASE_URL = "https://<project>.supabase.co"
  SUPABASE_SERVICE_ROLE_KEY = "<secret key（sb_secret_…）或舊版 service_role key>"   # 只放 Secrets，不要進 repo

資料表請在 Supabase SQL Editor 執行 docs/supabase_credentials.sql 建立（已開 RLS、不建 policy，只有 service role 能讀寫）。
只傳雜湊與狀態，不傳明碼。
"""
from __future__ import annotations

import sqlite3
from typing import Callable, Optional

TABLE = "casemgr_credentials"
_FIELDS = ("username", "password_hash", "account_status", "invite_hash", "invite_expires_at")


def _key(tenant_code: str, name: str) -> str:
    return f"{tenant_code}.{name}"


class SupabaseStore:
    def __init__(self, url: str, key: str, session=None, table: str = TABLE, conflict: str = "staff_key"):
        import requests  # streamlit 的相依套件已包含 requests
        self.base = url.rstrip("/") + f"/rest/v1/{table}"
        self.conflict = conflict
        self.s = session or requests.Session()
        self.s.headers.update({"apikey": key, "Content-Type": "application/json"})
        if key.startswith("eyJ"):   # 舊版 JWT 格式的 service_role 金鑰需要 Bearer；新版 sb_secret_ 金鑰只放 apikey
            self.s.headers["Authorization"] = f"Bearer {key}"

    def fetch_all(self) -> list[dict]:
        r = self.s.get(self.base, params={"select": "*"}, timeout=10)
        r.raise_for_status()
        return r.json()

    def upsert(self, rows: list[dict]) -> None:
        if not rows:
            return
        r = self.s.post(self.base, params={"on_conflict": self.conflict}, json=rows, timeout=10,
                        headers={"Prefer": "resolution=merge-duplicates,return=minimal"})
        r.raise_for_status()


def from_secrets(secret: Callable[[str], Optional[str]]) -> Optional[SupabaseStore]:
    url, key = secret("SUPABASE_URL"), secret("SUPABASE_SERVICE_ROLE_KEY")
    return SupabaseStore(url, key) if url and key else None


def pull(conn: sqlite3.Connection, store, rows: Optional[list] = None) -> int:
    """Supabase → SQLite：依「公司代碼.姓名」寫回人員的帳號欄位。回傳套用筆數。"""
    n = 0
    for row in (store.fetch_all() if rows is None else rows):
        code, _, name = str(row.get("staff_key", "")).partition(".")
        if not name:
            continue
        try:
            n += conn.execute(
                "UPDATE staff SET username=?, password_hash=?, account_status=?, invite_hash=?, invite_expires_at=?"
                " WHERE name=? AND tenant_id=(SELECT id FROM tenants WHERE code=?)",
                tuple(row.get(f) for f in _FIELDS) + (name, code)).rowcount
        except sqlite3.IntegrityError:
            continue      # 帳號名稱和別人重複：略過這筆，不讓整個啟動失敗
    conn.commit()
    return n


def push(conn: sqlite3.Connection, store, staff_id: int) -> None:
    """SQLite → Supabase：帳號欄位有變動（發碼、設定密碼、開通、停用）後呼叫。"""
    if store is None:
        return
    r = conn.execute("SELECT s.*, t.code FROM staff s JOIN tenants t ON t.id=s.tenant_id WHERE s.id=?",
                     (staff_id,)).fetchone()
    if r is None:
        return
    store.upsert([_row(r)])


def _row(r) -> dict:
    return {"staff_key": _key(r["code"], r["name"]), "tenant_code": r["code"], "staff_name": r["name"],
            "email": r["email"], **{f: r[f] for f in _FIELDS}}


def push_missing(conn: sqlite3.Connection, store, remote_keys: Optional[set] = None) -> int:
    """把本機有密碼、但 Supabase 還沒有的帳號寫上去（例如寫在 Secrets 的展示帳號）。
    已經在 Supabase 的不覆蓋，以 Supabase 為準。回傳寫入筆數。"""
    if store is None:
        return 0
    if remote_keys is None:
        remote_keys = {r.get("staff_key") for r in store.fetch_all()}
    rows = [_row(r) for r in conn.execute(
        "SELECT s.*, t.code FROM staff s JOIN tenants t ON t.id=s.tenant_id WHERE s.password_hash IS NOT NULL")]
    rows = [r for r in rows if r["staff_key"] not in remote_keys]
    store.upsert(rows)
    return len(rows)


def sync_on_start(conn: sqlite3.Connection, store) -> tuple[int, int]:
    """啟動時：先從 Supabase 還原，再把 Supabase 沒有的帳號補上去。回傳（還原筆數, 補上筆數）。"""
    remote = store.fetch_all()
    pulled = pull(conn, store, remote)
    pushed = push_missing(conn, store, {r.get("staff_key") for r in remote})
    return pulled, pushed
