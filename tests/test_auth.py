"""帳號註冊、開通、登入、鎖定與雲端帳號設定。"""
import sqlite3
from pathlib import Path

import pytest

from casemgr import auth as A
from casemgr import cases as C
from casemgr.config import load_config
from casemgr.db import connect

FIX = Path(__file__).resolve().parent / "fixtures" / "config"  # 測試專用設定
CFG = load_config(FIX)
PW = "correct-horse-9"


@pytest.fixture(autouse=True)
def fast_hash(monkeypatch):
    monkeypatch.setattr(A, "_ITER", 1000)   # 測試用較少次數，正式值另有測試


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def tid(conn, code):
    return conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]


def apply(conn, name="主管B", username="boss.b", password=PW, tenant="nixi"):
    A.register(conn, tid(conn, tenant), name, username, password, open_registration=True)
    return next(a for a in A.list_accounts(conn) if a["username"] == username.strip().lower())


def opened(conn, **kw):
    account = apply(conn, **kw)
    A.approve_account(conn, account["staff_id"], account["username"])
    return account


def failing(conn, username, password):
    with pytest.raises(C.CaseError) as e:
        A.authenticate(conn, username, password)
    return str(e.value)


def test_production_iteration_count():
    assert A.__dict__["_ALGO"] == "pbkdf2_sha256"
    import importlib.util
    spec = importlib.util.find_spec("casemgr.auth")
    assert "_ITER = 600_000" in Path(spec.origin).read_text(encoding="utf-8")


def test_password_hash_roundtrip():
    h = A.hash_password(PW)
    assert PW not in h and A.verify_password(PW, h)
    assert not A.verify_password("wrong-password", h)
    assert not A.verify_password(PW, None) and not A.verify_password(PW, "garbage")
    assert not A.verify_password("x" * (A.MAX_PASSWORD_LEN + 1), h)


def test_register_waits_for_approval(conn):
    account = apply(conn, username="  Boss.B ")
    assert account["status"] == A.PENDING and account["username"] == "boss.b" and account["role"] == "業務主管"
    assert failing(conn, "boss.b", PW) == A.NOT_APPROVED
    assert failing(conn, "boss.b", "wrong-password") == A.BAD_LOGIN      # 密碼錯時不透露申請狀態
    A.approve_account(conn, account["staff_id"], "boss.b")
    user = A.authenticate(conn, "BOSS.B", PW)
    assert user["name"] == "主管B" and user["role"] == "業務主管" and user["tenant_id"] == tid(conn, "nixi")
    assert A.current_user(conn, user)["name"] == "主管B"


@pytest.mark.parametrize("username,password", [
    ("ab", PW), ("有中文", PW), ("has space", PW), ("a" * 33, PW), ("#admin", PW),
    ("boss", "short7c"), ("boss", " " * 10), ("longusername", "LongUserName"), ("boss", "x" * 129),
])
def test_register_rejects_bad_input(conn, username, password):
    with pytest.raises(C.CaseError):
        A.register(conn, tid(conn, "nixi"), "主管B", username, password, open_registration=True)
    assert A.list_accounts(conn) == []


def test_register_only_listed_active_staff_once(conn):
    t = tid(conn, "nixi")
    reg = lambda *a: A.register(conn, *a, open_registration=True)
    assert reg(t, "路人甲", "stranger", PW) == A.REGISTER_ACK            # 名單沒有：不寫入
    assert reg(tid(conn, "muqi"), "主管B", "crossco", PW) == A.REGISTER_ACK   # 別家公司的姓名
    assert A.list_accounts(conn) == []
    apply(conn)
    assert reg(t, "主管B", "second", PW) == A.REGISTER_ACK               # 不能蓋掉別人的申請
    assert reg(t, "業務B", "BOSS.B", PW) == A.REGISTER_ACK               # 帳號不分大小寫、全系統唯一
    assert [a["username"] for a in A.list_accounts(conn)] == ["boss.b"]
    conn.execute("UPDATE staff SET active=0 WHERE name='業務B'")
    assert reg(t, "業務B", "sales.b", PW) == A.REGISTER_ACK
    assert [a["username"] for a in A.list_accounts(conn)] == ["boss.b"]


def _snapshot(conn):
    """所有會被註冊動到的資料：人員帳號欄位與異動紀錄筆數。"""
    return ([tuple(r) for r in conn.execute("SELECT * FROM staff ORDER BY id")],
            conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])


def test_register_three_silent_cases_same_response_and_no_write(conn):
    """名單無此人、此人已有申請、帳號已被使用：回應與成功申請一模一樣，且不寫入任何資料。"""
    t = tid(conn, "nixi")
    ok = A.register(conn, t, "主管B", "boss.b", PW, open_registration=True)
    before = _snapshot(conn)
    cases = [("路人甲", "stranger"), ("主管B", "second"), ("業務B", "boss.b")]
    results = []
    for name, user in cases:
        try:
            results.append(("ok", A.register(conn, t, name, user, PW, open_registration=True)))
        except Exception as e:      # 不論例外型別，都要完全一致
            results.append((type(e).__name__, str(e)))
    assert results == [("ok", ok)] * 3 and ok == A.REGISTER_ACK
    assert _snapshot(conn) == before
    assert not any(w in ok for w in ("名單", "已有", "已被"))


def test_register_closed_by_default_and_writes_nothing(conn):
    t = tid(conn, "nixi")
    before = _snapshot(conn)
    for kw in ({}, {"open_registration": False}, {"open_registration": "open"}, {"open_registration": 1}):
        with pytest.raises(C.CaseError) as e:
            A.register(conn, t, "主管B", "boss.b", PW, **kw)
        assert str(e.value) == A.REGISTRATION_CLOSED
    assert _snapshot(conn) == before and A.list_accounts(conn) == []


@pytest.mark.parametrize("value,expected", [
    (None, False), ("", False), ("closed", False), ("true", False), ("1", False), (True, False), ("opened", False),
    ("open", True), ("OPEN", True), ("  Open \n", True),
])
def test_registration_switch_parsing(value, expected):
    assert A.registration_enabled(value) is expected


def test_registration_switch_reads_env_default_closed(monkeypatch):
    from casemgr import runtime
    monkeypatch.delenv("CASEMGR_REGISTRATION", raising=False)
    monkeypatch.setattr(runtime.st, "secrets", {})        # 沒有 Secrets 檔、也沒設環境變數
    assert runtime.registration_open() is False
    monkeypatch.setenv("CASEMGR_REGISTRATION", " OPEN ")
    assert runtime.registration_open() is True
    monkeypatch.setenv("CASEMGR_REGISTRATION", "yes")
    assert runtime.registration_open() is False


def test_register_user_input_errors_still_reported(conn):
    t = tid(conn, "nixi")
    with pytest.raises(C.CaseError, match="帳號需為"):
        A.register(conn, t, "路人甲", "ab", PW, open_registration=True)    # 不論名單有無，格式錯誤照報
    with pytest.raises(C.CaseError, match="密碼長度"):
        A.register(conn, t, "路人甲", "stranger", "short", open_registration=True)


def test_authenticate_rejects_bad_username_without_side_effects(conn, monkeypatch):
    calls = []
    real = A.hash_password
    monkeypatch.setattr(A, "hash_password", lambda *a, **k: calls.append(1) or real(*a, **k))
    monkeypatch.setattr(A, "verify_password", lambda *a, **k: calls.append(1) or False)
    events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    for bad in ["#admin", "ab", "has space", "a" * 33, "有中文", "boss.b;x", " #ADMIN "]:
        for _ in range(A.MAX_FAILS + 2):
            assert failing(conn, bad, "wrong-password") == A.BAD_LOGIN       # 永遠是通用訊息，不會變成鎖定
    assert calls == []
    assert conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == events


def _count_hash_calls(monkeypatch):
    """監看雜湊計算：hash_password 與 verify_password 被呼叫就計數（仍呼叫原函式）。"""
    calls = []
    real_hash, real_verify = A.hash_password, A.verify_password
    monkeypatch.setattr(A, "hash_password", lambda *a, **k: calls.append("hash") or real_hash(*a, **k))
    monkeypatch.setattr(A, "verify_password", lambda *a, **k: calls.append("verify") or real_verify(*a, **k))
    return calls


@pytest.mark.parametrize("bad", ["boss\nb", "boss\r\nb", "boss\x00b", "bo\x00ss.b", "boss.b\x00"])
def test_username_with_inner_newline_or_nul_rejected(conn, monkeypatch, bad):
    calls = _count_hash_calls(monkeypatch)
    snapshot = _snapshot(conn)
    # 登入：通用訊息，不查庫、不記失敗、不算雜湊
    assert failing(conn, bad, PW) == A.BAD_LOGIN
    assert conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 0
    # 註冊：被格式檢查擋下，不寫入
    with pytest.raises(C.CaseError):
        A.register(conn, tid(conn, "nixi"), "主管B", bad, PW, open_registration=True)
    assert calls == []
    assert _snapshot(conn) == snapshot


def test_overlong_password_same_response_without_hashing(conn, monkeypatch):
    opened(conn)                                            # 帳號 boss.b 存在且已開通
    calls = _count_hash_calls(monkeypatch)
    long_pw = "x" * (A.MAX_PASSWORD_LEN + 1)
    events = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    for _ in range(A.MAX_FAILS + 2):                        # 超過鎖定門檻次數也不會鎖住
        assert failing(conn, "boss.b", long_pw) == A.BAD_LOGIN       # 存在的帳號
        assert failing(conn, "no.such.user", long_pw) == A.BAD_LOGIN  # 不存在的帳號
    assert calls == []                                      # 兩條路徑都沒算雜湊
    assert conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == events
    # 上限剛好的密碼仍走正常流程（會算雜湊並記錄一次失敗）
    assert failing(conn, "boss.b", "y" * A.MAX_PASSWORD_LEN) == A.BAD_LOGIN
    assert calls != []
    assert conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 1


def test_staff_login_form_cannot_lock_admin(conn):
    h = A.hash_password("admin-secret-1")
    for _ in range(A.MAX_FAILS * 3):
        failing(conn, "#admin", "wrong-password")
    assert conn.execute("SELECT COUNT(*) FROM login_attempts WHERE username=?", (A._ADMIN_KEY,)).fetchone()[0] == 0
    assert A.verify_admin(conn, "admin-secret-1", h)


def test_old_login_attempts_are_pruned(conn):
    conn.executemany("INSERT INTO login_attempts (username, ok, at) VALUES (?,?,datetime('now', ?))",
                     [("old.user", 0, "-25 hours"), ("old.user", 0, "-3 days"), ("recent", 0, "-23 hours")])
    failing(conn, "someone", "wrong-password")
    names = sorted(r["username"] for r in conn.execute("SELECT username FROM login_attempts"))
    assert names == ["recent", "someone"]
    conn.execute("INSERT INTO login_attempts (username, ok, at) VALUES ('#admin', 0, datetime('now','-2 days'))")
    A.verify_admin(conn, "x", A.hash_password("admin-secret-1"))
    assert conn.execute("SELECT COUNT(*) FROM login_attempts WHERE at < datetime('now','-24 hours')").fetchone()[0] == 0


def test_approval_checks_the_request_seen_on_screen(conn):
    account = apply(conn)
    A.remove_account(conn, account["staff_id"])
    apply(conn, username="someone.else")                                 # 同一人名下換成另一筆申請
    with pytest.raises(C.CaseError, match="重新整理"):
        A.approve_account(conn, account["staff_id"], "boss.b")
    assert A.list_accounts(conn, A.ACTIVE) == []


def test_cannot_approve_departed_staff(conn):
    account = apply(conn)
    conn.execute("UPDATE staff SET active=0 WHERE id=?", (account["staff_id"],))
    with pytest.raises(C.CaseError, match="名單"):
        A.approve_account(conn, account["staff_id"], "boss.b")


def test_session_ends_when_account_removed_or_staff_leaves(conn):
    account = opened(conn)
    user = A.authenticate(conn, "boss.b", PW)
    conn.execute("UPDATE staff SET active=0 WHERE id=?", (account["staff_id"],))
    assert A.current_user(conn, user) is None
    assert failing(conn, "boss.b", PW) == A.BAD_LOGIN
    conn.execute("UPDATE staff SET active=1 WHERE id=?", (account["staff_id"],))
    A.remove_account(conn, account["staff_id"])
    assert A.current_user(conn, user) is None
    opened(conn)                                                         # 重新註冊同帳號同密碼
    assert A.current_user(conn, user) is None                            # 舊的登入仍然無效


def test_session_role_follows_staff_list(conn):
    account = opened(conn)
    user = A.authenticate(conn, "boss.b", PW)
    conn.execute("UPDATE staff SET role='業務' WHERE id=?", (account["staff_id"],))
    assert A.current_user(conn, user)["role"] == "業務"
    assert A.current_user(conn, None) is None


def test_staff_sync_keeps_accounts(conn):
    opened(conn)
    C.seed_tenants(conn, CFG)
    assert A.authenticate(conn, "boss.b", PW)["name"] == "主管B"


@pytest.mark.parametrize("username", ["boss.b", "no.such.user"])
def test_lockout_after_repeated_failures(conn, username):
    opened(conn)
    for _ in range(A.MAX_FAILS - 1):
        assert failing(conn, username, "wrong-password") == A.BAD_LOGIN
    assert failing(conn, username, "wrong-password") == A.LOCKED_OUT
    assert failing(conn, username, PW) == A.LOCKED_OUT                   # 鎖定期間正確密碼也不放行
    conn.execute("UPDATE login_attempts SET at=datetime('now','-1 hour')")
    if username == "boss.b":
        assert A.authenticate(conn, username, PW)["name"] == "主管B"
    else:
        assert failing(conn, username, PW) == A.BAD_LOGIN


def test_success_resets_failure_count(conn):
    opened(conn)
    for _ in range(2):
        for _ in range(A.MAX_FAILS - 1):
            failing(conn, "boss.b", "wrong-password")
        assert A.authenticate(conn, "boss.b", PW)


def test_events_never_contain_password(conn):
    opened(conn)
    A.authenticate(conn, "boss.b", PW)
    failing(conn, "boss.b", "wrong-password")
    rows = conn.execute("SELECT kind, detail FROM events").fetchall()
    assert {"申請帳號", "開通帳號", "登入成功", "登入失敗"} <= {r["kind"] for r in rows}
    assert all(PW not in (r["detail"] or "") and "pbkdf2" not in (r["detail"] or "") for r in rows)
    assert PW not in str([tuple(r) for r in conn.execute("SELECT * FROM staff")])


def test_admin_password_and_lockout(conn):
    h = A.hash_password("admin-secret-1")
    assert A.verify_admin(conn, "admin-secret-1", h)
    assert not A.verify_admin(conn, "admin-secret-1", None)
    conn.execute("DELETE FROM login_attempts")
    for _ in range(A.MAX_FAILS):
        assert not A.verify_admin(conn, "nope-nope-nope", h)
    with pytest.raises(C.CaseError):
        A.verify_admin(conn, "admin-secret-1", h)


def test_accounts_from_secrets(conn):
    h = A.hash_password(PW)
    n = A.apply_account_hashes(conn, {
        "nixi.主管B": {"username": "Boss.B", "password_hash": h},
        "nixi.業務B": {"username": "sales.b", "password_hash": PW},      # 明碼不接受
        "nixi.總經理B": {"username": "boss.b", "password_hash": h},      # 帳號重複，略過
        "nixi.路人": {"username": "stranger", "password_hash": h},
        "壞格式": "x",
    })
    assert n == 1
    assert A.authenticate(conn, "boss.b", PW)["role"] == "業務主管"
    assert [a["username"] for a in A.list_accounts(conn)] == ["boss.b"]


def test_old_database_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE staff (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, name TEXT NOT NULL,"
                " role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, pin_hash TEXT, UNIQUE (tenant_id, name))")
    old.commit(); old.close()
    for _ in range(2):                                                    # 重複開啟不出錯
        c = connect(path)
        cols = {r[1] for r in c.execute("PRAGMA table_info(staff)")}
        assert {"username", "password_hash", "account_status", "account_requested_at"} <= cols
        c.close()
