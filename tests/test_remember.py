from datetime import date, datetime, timedelta

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import auth as A
from casemgr import cases as C
from casemgr import remember as R
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)
PW = "correct-horse-9"


def setup():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    t = c.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    A.register(c, t, "業務A", "sales.a", PW, open_registration=True)
    sid = c.execute("SELECT id FROM staff WHERE name='業務A'").fetchone()["id"]
    A.approve_account(c, sid, "sales.a")
    return c, sid


def test_resume_valid_token_only():
    c, sid = setup()
    tok = R.issue(c, sid)
    u = R.resume(c, tok)
    assert u["name"] == "業務A" and A.current_user(c, u) is not None
    assert R.resume(c, tok + "x") is None and R.resume(c, None) is None and R.resume(c, "a" * 500) is None
    assert tok not in str([tuple(r) for r in c.execute("SELECT * FROM login_sessions")])   # 只存雜湊


def test_expiry_logout_password_change_and_disable():
    c, sid = setup()
    tok = R.issue(c, sid)
    assert R.resume(c, tok, now=R._now() + timedelta(days=R.DAYS + 1)) is None
    assert R.resume(c, tok) is None                        # 過期的已刪除
    tok = R.issue(c, sid)
    R.revoke(c, tok)
    assert R.resume(c, tok) is None
    tok = R.issue(c, sid)
    c.execute("UPDATE staff SET password_hash=? WHERE id=?", (A.hash_password("another-pass-9"), sid))
    assert R.resume(c, tok) is None                        # 改密碼後失效
    tok = R.issue(c, sid)
    c.execute("UPDATE staff SET active=0 WHERE id=?", (sid,))
    assert R.resume(c, tok) is None                        # 離職後失效
    c.execute("UPDATE staff SET active=1 WHERE id=?", (sid,))
    t1, t2 = R.issue(c, sid), R.issue(c, sid)
    assert R.revoke_all(c, sid) == 2 and R.resume(c, t1) is None
