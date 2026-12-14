"""邀請碼開通、信箱登入、權限與 Supabase 同步。"""
from datetime import datetime, timedelta, timezone

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import auth as A
from casemgr import cases as C
from casemgr import cred_store as S
from casemgr import invites as I
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)
ADMIN = {"admin": True, "name": "系統管理者"}


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def staff(conn, name):
    return conn.execute("SELECT * FROM staff WHERE name=?", (name,)).fetchone()


def test_invite_then_login_with_email(conn):
    s = staff(conn, "業務A")
    code, _ = I.issue_invite(conn, s["id"], ADMIN)
    user = I.redeem_invite(conn, s["email"].upper(), code.lower().replace("-", ""), "my-new-pass-1")
    assert user["name"] == "業務A"
    assert A.authenticate(conn, I.login_name(conn, s["email"]), "my-new-pass-1")["name"] == "業務A"
    with pytest.raises(C.CaseError):                    # 用過即失效
        I.redeem_invite(conn, s["email"], code, "another-pass-2")


def test_wrong_or_expired_code_same_message_and_lockout(conn):
    s = staff(conn, "業務A")
    code, _ = I.issue_invite(conn, s["id"], ADMIN)
    with pytest.raises(C.CaseError, match="邀請碼不正確"):
        I.redeem_invite(conn, "nobody@x.example", code, "my-new-pass-1")
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
    conn.execute("UPDATE staff SET invite_expires_at=? WHERE id=?", (past, s["id"]))
    with pytest.raises(C.CaseError, match="邀請碼不正確"):
        I.redeem_invite(conn, s["email"], code, "my-new-pass-1")
    for _ in range(A.MAX_FAILS):
        with pytest.raises(C.CaseError):
            I.redeem_invite(conn, s["email"], "AAAA-BBBB-CCCC", "my-new-pass-1")
    with pytest.raises(C.CaseError, match="連續輸錯"):
        I.redeem_invite(conn, s["email"], "AAAA-BBBB-CCCC", "my-new-pass-1")


def test_manager_only_own_company(conn):
    mgr = staff(conn, "主管A")
    me = {"role": "業務主管", "tenant_id": mgr["tenant_id"], "name": "主管A"}
    I.issue_invite(conn, staff(conn, "業務A")["id"], me)
    with pytest.raises(C.CaseError, match="自己公司"):
        I.issue_invite(conn, staff(conn, "業務B")["id"], me)
    with pytest.raises(C.CaseError):
        I.issue_invite(conn, staff(conn, "業務A")["id"], {"role": "業務", "tenant_id": mgr["tenant_id"]})


class FakeStore:
    def __init__(self):
        self.rows = {}

    def fetch_all(self):
        return list(self.rows.values())

    def upsert(self, rows):
        for r in rows:
            self.rows[r["staff_key"]] = r


def test_supabase_push_and_restore_after_reset(conn):
    store = FakeStore()
    s = staff(conn, "業務A")
    code, _ = I.issue_invite(conn, s["id"], ADMIN)
    I.redeem_invite(conn, s["email"], code, "my-new-pass-1")
    S.push(conn, store, s["id"])
    assert "password_hash" in next(iter(store.rows.values())) and "my-new-pass-1" not in str(store.rows)
    fresh = connect(":memory:")                       # 模擬雲端重啟：SQLite 清空
    C.seed_tenants(fresh, CFG)
    assert S.pull(fresh, store) == 1
    assert A.authenticate(fresh, I.login_name(fresh, s["email"]), "my-new-pass-1")["name"] == "業務A"


def test_push_missing_does_not_overwrite_remote(conn):
    store = FakeStore()
    a, b = staff(conn, "業務A"), staff(conn, "業務B")
    conn.execute("UPDATE staff SET password_hash='local-a' WHERE id=?", (a["id"],))
    conn.execute("UPDATE staff SET password_hash='local-b' WHERE id=?", (b["id"],))
    conn.commit()
    key_b = next(k for k in [S._key(r["code"], r["name"]) for r in conn.execute(
        "SELECT s.name, t.code FROM staff s JOIN tenants t ON t.id=s.tenant_id WHERE s.id=?", (b["id"],))])
    store.rows[key_b] = {"staff_key": key_b, "password_hash": "remote-b", "username": None,
                         "account_status": "啟用", "invite_hash": None, "invite_expires_at": None}
    pulled, pushed = S.sync_on_start(conn, store)
    assert pulled == 1 and pushed >= 1
    assert store.rows[key_b]["password_hash"] == "remote-b"                     # Supabase 的不覆蓋
    assert conn.execute("SELECT password_hash FROM staff WHERE id=?", (b["id"],)).fetchone()[0] == "remote-b"
    assert any(r["password_hash"] == "local-a" for r in store.rows.values())   # 本機才有的補上去
    assert S.push_missing(conn, store) == 0


def test_issue_only_downward():
    class R(dict):
        def __getitem__(self, k):
            return dict.__getitem__(self, k)
    t = lambda role, tid=1: R(role=role, tenant_id=tid)
    mgr = {"role": "業務主管", "tenant_id": 1}
    gm = {"role": "總經理", "tenant_id": 1}
    assert I.can_issue(mgr, t("業務"))
    assert not I.can_issue(mgr, t("總經理")) and not I.can_issue(mgr, t("業務主管"))
    assert I.can_issue(gm, t("業務主管")) and I.can_issue(gm, t("業務"))
    assert not I.can_issue(gm, t("總經理")) and not I.can_issue(gm, t("業務", 2))
    assert I.can_issue({"admin": True}, t("總經理"))


def test_gm_revokes_subordinates_only(conn):
    s = staff(conn, "業務A")
    code, _ = I.issue_invite(conn, s["id"], ADMIN)
    I.redeem_invite(conn, s["email"], code, "my-new-pass-1")
    mgr = {"role": "業務主管", "tenant_id": s["tenant_id"], "name": "主管A"}
    with pytest.raises(C.CaseError, match="只有總經理"):
        I.revoke_account(conn, s["id"], mgr)
    with pytest.raises(C.CaseError, match="只有總經理"):
        I.revoke_account(conn, s["id"], {"role": "總經理", "tenant_id": s["tenant_id"] + 99, "name": "x"})
    I.revoke_account(conn, s["id"], {"role": "總經理", "tenant_id": s["tenant_id"], "name": "總經理X"})
    row = conn.execute("SELECT * FROM staff WHERE id=?", (s["id"],)).fetchone()
    assert row["password_hash"] is None and row["account_status"] is None and row["invite_hash"] is None
    with pytest.raises(C.CaseError, match="沒有帳號"):
        I.revoke_account(conn, s["id"], ADMIN)
