"""多位管理者、每月匯入額度、歷史匯入原檔封存。"""
from datetime import date

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import admins as AD
from casemgr import auth as A
from casemgr import cases as C
from casemgr import history_archive as HA
from casemgr import quota as Q
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.db_sync import LocalStore
from casemgr.ingest import ingest_file

CFG = load_config(FIX)
PRIMARY = {"name": A.ADMIN_NAME, "primary": True}


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def test_primary_login_and_managed_admin_flow(conn):
    h = A.hash_password("Primary-pass-123", iterations=1000)
    assert AD.login(conn, "", "Primary-pass-123", h)["primary"]
    with pytest.raises(C.CaseError):
        AD.login(conn, "admin", "wrong", h)
    with pytest.raises(C.CaseError, match="主管理者"):
        AD.create(conn, "小王", "wang@example.com", {"name": "x", "primary": False})
    code, _ = AD.create(conn, "小王", "Wang@Example.com", PRIMARY)
    with pytest.raises(C.CaseError):
        AD.login(conn, "wang@example.com", "anything", h)          # 還沒設定密碼
    with pytest.raises(C.CaseError, match="設定碼"):
        AD.setup_password(conn, "wang@example.com", "AAAA-BBBB-CCCC", "Second-pass-456")
    AD.setup_password(conn, "wang@example.com", code.lower(), "Second-pass-456")
    who = AD.login(conn, "wang@example.com", "Second-pass-456", h)
    assert who["name"] == "管理者 小王" and not who["primary"] and AD.still_active(conn, who)
    with pytest.raises(C.CaseError, match="設定碼"):
        AD.setup_password(conn, "wang@example.com", code, "Third-pass-789")   # 設定碼只能用一次
    AD.revoke(conn, who["id"], PRIMARY)
    assert not AD.still_active(conn, who)
    with pytest.raises(C.CaseError):
        AD.login(conn, "wang@example.com", "Second-pass-456", h)
    assert AD.listing(conn)[0]["狀態"] == "已撤銷"



def test_monthly_quota_blocks_imports(conn):
    tid = conn.execute("SELECT id FROM tenants ORDER BY id LIMIT 1").fetchone()[0]
    Q.set_limit(conn, tid, 2, "管理者")
    today = date.today()
    r = [ingest_file(conn, CFG, tid, f"n{i}.txt", f"內容 {i}".encode(), "業務B", text_date=today) for i in range(3)]
    assert Q.used(conn, tid) == 2 and Q.remaining(conn, tid) == 0
    assert "額度" in r[2]["結果"] and r[2]["來源ID"] is None
    C.register_source(conn, tid, None, "業務筆記", today, "手動登錄不算", ref="m")   # 沒有 imported_by
    assert Q.used(conn, tid) == 2
    with pytest.raises(C.CaseError, match="0～100000"):
        Q.set_limit(conn, tid, -1, "x")


def test_history_archive_dedup(conn, tmp_path):
    tid = conn.execute("SELECT id FROM tenants ORDER BY id LIMIT 1").fetchone()[0]
    store = LocalStore(tmp_path / "s")
    assert HA.archive(conn, store, tid, "追蹤表.xlsx", b"xlsx-bytes", {"rows": 3, "quotes": 2}, "主管A")
    assert not HA.archive(conn, store, tid, "追蹤表(1).xlsx", b"xlsx-bytes", {}, "主管A")
    [a] = HA.listing(conn, tid)
    assert a["filename"] == "追蹤表.xlsx" and "3 列" in a["summary"]
    assert HA.read(conn, store, tid, a["id"]) == b"xlsx-bytes"
    assert HA.read(conn, store, tid + 99, a["id"]) is None      # 其他公司讀不到


class FakeStore:
    def __init__(self, rows=None):
        self.rows = {r["email"]: r for r in rows or []}

    def fetch_all(self):
        return list(self.rows.values())

    def upsert(self, rows):
        for r in rows:
            self.rows[r["email"]] = dict(r)


def test_admins_sync_to_supabase(conn):
    from casemgr import admin_store as S
    store = FakeStore()
    AD.create(conn, "小王", "wang@example.com", PRIMARY)
    S.push(conn, store, "wang@example.com")
    assert store.rows["wang@example.com"]["active"] is True and store.rows["wang@example.com"]["setup_hash"]
    fresh = connect(":memory:")                    # App 重啟：資料庫是空的
    assert S.sync_on_start(fresh, store) == (1, 0)
    assert fresh.execute("SELECT name FROM admins").fetchone()["name"] == "小王"
    AD.revoke(fresh, fresh.execute("SELECT id FROM admins").fetchone()["id"], PRIMARY)
    S.push(fresh, store, "wang@example.com")
    assert store.rows["wang@example.com"]["active"] is False
    other = connect(":memory:")
    other.execute("INSERT INTO admins (email, name, created_by) VALUES ('li@example.com','小李','x')")
    other.commit()
    assert S.sync_on_start(other, store) == (1, 1)     # 本機才有的補上 Supabase
    assert "li@example.com" in store.rows
