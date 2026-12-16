"""雙重驗證（TOTP）與客戶個資（查詢匯出、去識別化、保存期限）。"""
import json
import sqlite3
from datetime import date

import pytest

from casemgr import auth as A
from casemgr import cases as C
from casemgr import privacy as P
from casemgr import totp as T
from casemgr.db import connect
from tests.test_approval_turns import CFG, T as TEN

NOW = 1_800_000_000.0


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def staff(conn, name):
    r = conn.execute("SELECT * FROM staff WHERE name=?", (name,)).fetchone()
    conn.execute("UPDATE staff SET username=?, password_hash=?, account_status='啟用' WHERE id=?",
                 (f"u{r['id']:03d}", A.hash_password("Pa55word!x", iterations=1000), r["id"]))
    return {"id": r["id"], "tenant_id": r["tenant_id"], "name": r["name"], "role": r["role"]}


def code(conn, sid, now=NOW, pending=False):
    r = conn.execute("SELECT totp_pending, totp_nonce FROM staff WHERE id=?", (sid,)).fetchone()
    return T.code_at(T._secret(sid, r["totp_pending"] if pending else r["totp_nonce"]), int(now // 30))


def test_rfc6238_vector():
    assert T.code_at(b"12345678901234567890", 59 // 30) == "287082"   # RFC 6238 附錄 B（SHA1，取後 6 碼）


def test_enroll_login_and_replay_blocked(conn):
    me = staff(conn, "業務B")
    T.begin(conn, me["id"])
    with pytest.raises(C.CaseError):
        T.confirm(conn, me["id"], "000000", NOW)
    codes = T.confirm(conn, me["id"], code(conn, me["id"], pending=True), NOW)
    assert len(codes) == 8 and T.enabled(conn, me["id"])
    assert conn.execute("SELECT totp_recovery FROM staff WHERE id=?", (me["id"],)).fetchone()[0].count(codes[0]) == 0
    c2 = code(conn, me["id"], NOW + 30)
    assert T.verify(conn, me["id"], c2, NOW + 30) == "totp"
    with pytest.raises(C.CaseError):
        T.verify(conn, me["id"], c2, NOW + 30)                         # 同一組不能再用
    assert T.verify(conn, me["id"], codes[0], NOW + 60) == "recovery"
    with pytest.raises(C.CaseError):
        T.verify(conn, me["id"], codes[0], NOW + 60)                   # 備用碼只能用一次
    assert T.recovery_left(conn, me["id"]) == 7


def test_enable_revokes_other_sessions(conn):
    from casemgr import remember as R
    me = staff(conn, "業務B")
    here, other = R.issue(conn, me["id"]), R.issue(conn, me["id"])
    T.begin(conn, me["id"])
    T.confirm(conn, me["id"], code(conn, me["id"], pending=True), NOW, keep_token=here)
    assert R.resume(conn, here) and not R.resume(conn, other)          # 舊裝置的保持登入不能繞過雙重驗證


def test_lockout_after_failures(conn):
    me = staff(conn, "業務B")
    T.begin(conn, me["id"]); T.confirm(conn, me["id"], code(conn, me["id"], pending=True), NOW)
    for _ in range(A.MAX_FAILS):
        with pytest.raises(C.CaseError):
            T.verify(conn, me["id"], "123456", NOW + 300)
    with pytest.raises(C.CaseError, match="次數過多"):
        T.verify(conn, me["id"], code(conn, me["id"], NOW + 330), NOW + 330)


def test_db_leak_does_not_reveal_secret(conn, monkeypatch):
    me = staff(conn, "業務B")
    T.begin(conn, me["id"]); T.confirm(conn, me["id"], code(conn, me["id"], pending=True), NOW)
    good = code(conn, me["id"], NOW + 30)
    monkeypatch.setenv("CASEMGR_TOTP_KEY", "another-server-key")      # 只拿到資料庫、沒有伺服器金鑰
    assert code(conn, me["id"], NOW + 30) != good


def test_policy_reset_and_disable(conn):
    tid = TEN(conn, "nixi")
    sales, mgr, gm = staff(conn, "業務B"), staff(conn, "主管B"), staff(conn, "總經理B")
    T.set_policy(conn, tid, ["業務主管", "總經理"], gm["name"])
    assert T.required(conn, mgr) and not T.required(conn, sales)
    T.begin(conn, mgr["id"]); T.confirm(conn, mgr["id"], code(conn, mgr["id"], pending=True), NOW)
    with pytest.raises(C.CaseError, match="必須啟用"):
        T.disable(conn, mgr["id"], code(conn, mgr["id"], NOW + 30), NOW + 30)
    with pytest.raises(C.CaseError):
        T.reset(conn, tid, mgr["id"], sales)                           # 業務不能重設
    with pytest.raises(C.CaseError):
        T.reset(conn, tid, mgr["id"], mgr)                             # 不能重設自己
    T.reset(conn, tid, mgr["id"], gm)
    assert not T.enabled(conn, mgr["id"])
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='重設雙重驗證'").fetchone()[0] == 1


def make_case(conn):
    tid = TEN(conn, "nixi")
    r = C.find_or_create_case(conn, tid, "王小美工作室", "mei@wang-studio.example", date(2026, 10, 1), "業務B")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    conn.execute("INSERT INTO sources (tenant_id, case_id, kind, received_on, fingerprint, body, sender) VALUES (?,?,?,?,?,?,?)",
                 (tid, r.case_id, "客戶來信", "2026-10-01", "fp1", "我是王小美 0912-345-678 想辦活動", "mei@wang-studio.example"))
    C.confirm_field(conn, CFG, tid, r.case_id, "contact", "王小美", "業務B")
    C.log_event(conn, tid, r.case_id, "測試事件", "業務B", note="窗口王小美 mei@wang-studio.example")
    conn.commit()
    return tid, r.case_id


def test_search_export_erase(conn):
    tid, cid = make_case(conn)
    gm, sales = staff(conn, "總經理B"), staff(conn, "業務B")
    assert [h["id"] for h in P.search(conn, tid, "wang-studio")] == [cid]
    blob = json.loads(P.export(conn, CFG, tid, [cid], "總經理B"))
    assert blob["案件"][0]["登記信箱"] == "mei@wang-studio.example"
    with pytest.raises(C.CaseError):
        P.erase(conn, CFG, tid, [cid], sales, "客戶要求刪除")            # 只有總經理
    with pytest.raises(C.CaseError, match="依據"):
        P.erase(conn, CFG, tid, [cid], gm, "")
    P.erase(conn, CFG, tid, [cid], gm, "2026-10-14 客戶來信要求刪除", rename_company=True, today=date(2026, 10, 14))
    dump = "\n".join(str(tuple(r)) for t in ("cases", "sources", "candidates", "requirements", "events", "outbox")
                     for r in conn.execute(f"SELECT * FROM {t}"))
    for leaked in ("王小美", "wang-studio", "0912-345-678"):
        assert leaked not in dump, leaked
    c = C.get_case(conn, tid, cid)
    assert c["pii_erased_at"] == "2026-10-14" and c["contact_email"] is None
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='個資去識別化'").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):                       # 平常仍不能改紀錄內文
        conn.execute("UPDATE events SET detail='x'")


def test_retention_list_skips_signed(conn):
    tid, cid = make_case(conn)
    assert P.expired(conn, tid, date(2026, 10, 14)) == []
    assert [d["id"] for d in P.expired(conn, tid, date(2030, 1, 1))] == [cid]
    conn.execute("UPDATE cases SET stage='簽約' WHERE id=?", (cid,))
    assert P.expired(conn, tid, date(2030, 1, 1)) == []
