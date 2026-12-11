"""資料庫快照備份到 Supabase Storage 與重啟後還原（以假的 Storage 測試）。"""
from datetime import date

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import cases as C
from casemgr import db_sync as S
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)


class FakeStorage:
    def __init__(self):
        self.files = {}

    def download(self, name):
        return self.files.get(name)

    def upload(self, name, data):
        self.files[name] = data


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_upload_only_after_change_and_debounce_then_restore(tmp_path):
    store, clock = FakeStorage(), Clock()
    db = tmp_path / "a.db"
    conn = connect(db)
    C.seed_tenants(conn, CFG)
    sync = S.Syncer(store, clock=clock, today=lambda: date(2026, 12, 10))
    assert not sync.maybe_upload(conn)                 # 第一次只記基準
    t = conn.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    C.find_or_create_case(conn, t, "甲公司", "a@jia.example", date(2026, 10, 1), "業務A")
    clock.t = 30
    assert sync.maybe_upload(conn)
    assert set(store.files) == {"latest.db", "daily/2026-12-10.db"}
    C.find_or_create_case(conn, t, "乙公司", "b@yi.example", date(2026, 10, 1), "業務A")
    clock.t = 35
    assert not sync.maybe_upload(conn)                 # 間隔太短，先不傳
    clock.t = 60
    assert sync.maybe_upload(conn)
    conn.close()

    fresh = tmp_path / "restored" / "a.db"             # 模擬雲端重啟：檔案不存在
    assert S.restore_if_missing(str(fresh), store)
    again = connect(fresh)
    assert again.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 2
    assert not S.restore_if_missing(str(fresh), store)  # 已有檔案就不覆蓋


def test_restore_skips_when_no_backup_or_not_sqlite(tmp_path):
    store = FakeStorage()
    assert not S.restore_if_missing(str(tmp_path / "x.db"), store)
    store.files["latest.db"] = b"not a database"
    try:
        S.restore_if_missing(str(tmp_path / "x.db"), store)
        assert False, "應拒絕非 SQLite 檔"
    except ValueError:
        pass
    assert not (tmp_path / "x.db").exists()


def test_ensure_schema_upgrades_old_connection(tmp_path):
    """模擬雲端更新程式碼但沿用舊連線：舊資料庫缺新資料表時，取用連線就會補上。"""
    import sqlite3
    from casemgr.db import connect, ensure_schema
    p = tmp_path / "old.db"
    conn = connect(p)
    conn.execute("DROP TABLE case_digests")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    assert ensure_schema(conn) is True
    conn.execute("SELECT COUNT(*) FROM case_digests")
    assert ensure_schema(conn) is False
    assert "extractor" in {r[1] for r in conn.execute("PRAGMA table_info(candidates)")}
