"""寄送節制：上班時間、工作日、每日上限；延後的信不算寄出，之後可再寄。"""
from datetime import date, datetime

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import cases as C
from casemgr import mailer as M
from casemgr import reminders as R
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)
WED_10 = datetime(2026, 10, 14, 10, 0)   # 週三 10:00（台北）
WED_20 = datetime(2026, 10, 14, 20, 0)
SAT_10 = datetime(2026, 10, 17, 10, 0)


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(M, "_deliver", lambda s, msg, rcpt, key: out.append(key))
    return out


def tid(conn):
    return conn.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]


def settings(**kw):
    base = dict(mode="test", host="smtp.example", sender="me@example.com", test_to="t@example.com")
    return M.MailSettings(**{**base, **kw})


def send(conn, s, ver, now):
    return M.send_mail(conn, s, tenant_id=tid(conn), case_id=None, send_type="測試", doc_version=ver,
                       to=["a@example.com"], cc=[], subject="主旨", body="內容", actor="測試", now=now)


def test_outside_hours_deferred_then_sent_later(conn, sent):
    s = settings(work_hours="09:00-18:00")
    r = send(conn, s, "v1", WED_20)
    assert r["status"] == M.DEFERRED and "非上班時間" in r["error"] and sent == []
    r = send(conn, s, "v1", datetime(2026, 10, 15, 9, 0))        # 隔天上班再按一次
    assert r["status"] == "已寄出" and len(sent) == 1
    assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1


def test_weekend_and_holiday_deferred(conn, sent):
    s = settings(work_hours="09:00-18:00")
    assert "非工作日" in send(conn, s, "v1", SAT_10)["error"]
    r = M.send_mail(conn, s, tenant_id=tid(conn), case_id=None, send_type="測試", doc_version="v2",
                    to=["a@example.com"], cc=[], subject="s", body="b", actor="x", now=WED_10,
                    holidays=[date(2026, 10, 14)])
    assert r["status"] == M.DEFERRED and sent == []


def test_daily_limit_counts_only_today(conn, sent):
    s = settings(daily_limit=2)
    # outbox.at 是寫入當下的 UTC 時間，所以這裡用真實「現在」
    assert [send(conn, s, f"v{i}", None)["status"] for i in range(3)] == ["已寄出", "已寄出", M.DEFERRED]
    assert "每日寄送上限" in conn.execute("SELECT error FROM outbox WHERE doc_version='v2'").fetchone()[0]
    assert M.sent_today(conn, s, tid(conn)) == 2
    assert M.sent_today(conn, s, tid(conn), datetime(2020, 1, 1, 10)) == 0   # 別天不算


def test_dryrun_ignores_throttle(conn, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    s = M.MailSettings(mode="dryrun", work_hours="09:00-18:00", daily_limit=1)
    assert send(conn, s, "v1", SAT_10)["status"] == M.PREVIEW


def test_bad_hours_rejected():
    with pytest.raises(C.CaseError):
        settings(work_hours="18:00-09:00").check()
    with pytest.raises(C.CaseError):
        settings(work_hours="9點到6點").check()


def test_deferred_reminder_is_retried(conn, sent):
    t = tid(conn)
    cid = C.find_or_create_case(conn, t, "甲公司", "a@jia.example", date(2026, 10, 1), "業務A").case_id
    conn.execute("UPDATE cases SET owner='業務A' WHERE id=?", (cid,))
    conn.commit()
    C.record_followup(conn, CFG, t, cid, date(2026, 10, 2), "業務A")
    s = settings(work_hours="09:00-18:00")
    first = R.send_daily(conn, CFG, s, t, date(2026, 10, 14), now=WED_20)
    assert {x["status"] for x in first["results"]} == {M.DEFERRED}
    assert R.due_items(conn, CFG, t, date(2026, 10, 15))          # 沒送到，隔天仍要提醒
    again = R.send_daily(conn, CFG, s, t, date(2026, 10, 15), now=datetime(2026, 10, 15, 9, 30))
    assert {x["status"] for x in again["results"]} == {"已寄出"}


def test_per_person_limit_only_customer_mail(conn, sent):
    s = settings(per_person_limit=2)
    def go(ver, typ="報價", actor="業務A"):
        return M.send_mail(conn, s, tenant_id=tid(conn), case_id=None, send_type=typ, doc_version=ver,
                           to=["a@example.com"], cc=[], subject="s", body="b", actor=actor)
    assert [go(f"v{i}")["status"] for i in range(3)] == ["已寄出", "已寄出", M.DEFERRED]
    assert "你今天寄給客戶的信已達上限" in conn.execute("SELECT error FROM outbox WHERE doc_version='v2'").fetchone()[0]
    assert go("w1", typ="週報")["status"] == "已寄出"          # 內部信不算
    assert go("x1", actor="業務B")["status"] == "已寄出"       # 別人不受影響


def test_trial_send_rate_limit_and_redirect(conn, sent):
    s = settings(work_hours="09:00-18:00", daily_limit=1)
    def trial(i):
        return M.trial_send(conn, s, tenant_id=tid(conn), case_id=None, kind="報價", to=["client@x.example"], cc=[],
                            subject=f"主旨{i}", body="內容", actor="業務A", now=WED_20)
    r = trial(1)
    assert r["status"] == "已寄出" and len(sent) == 1                   # 下班時間、上限都不擋試寄
    assert conn.execute("SELECT send_type, subject FROM outbox").fetchone()[:] == ("試寄報價", "[試寄] 主旨1")
    trial(2)
    with pytest.raises(C.CaseError, match="太頻繁"):
        trial(3)


def test_ai_quota(conn, monkeypatch):
    from casemgr import ai_quota as AQ
    monkeypatch.setenv("AI_HOURLY_LIMIT", "2")
    AQ.take(conn, tid(conn), "業務A", "x")
    AQ.take(conn, tid(conn), "業務A", "x")
    with pytest.raises(C.CaseError, match="每小時最多使用 2 次"):
        AQ.take(conn, tid(conn), "業務A", "x")
    AQ.take(conn, tid(conn), "業務B", "x")
