from datetime import date, datetime, timedelta

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import autorun as AUTO
from casemgr import cases as C
from casemgr import mail_fetch as MF
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.mailer import MailSettings

CFG = load_config(FIX)
WED = date(2026, 10, 14)


def setup():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    cid = C.find_or_create_case(c, tid, "甲公司", "a@jia.example", date(2026, 10, 1), "業務A").case_id
    c.execute("UPDATE cases SET owner='業務A' WHERE id=?", (cid,))
    c.commit()
    C.record_followup(c, CFG, tid, cid, date(2026, 10, 2), "業務A")
    return c, tid


def test_reminders_off_by_default_and_once_per_day(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    c, tid = setup()
    s = MailSettings(mode="dryrun")
    assert AUTO.run_reminders(c, CFG, s, tid, WED, None) is None
    msg = AUTO.run_reminders(c, CFG, s, tid, WED, "1")
    assert msg and "未寄出（預覽）" in msg
    assert AUTO.run_reminders(c, CFG, s, tid, WED, "1") is None            # 同一天不再跑
    assert AUTO.run_reminders(c, CFG, s, tid, date(2026, 10, 17), "1") is None   # 週六不寄
    n = c.execute("SELECT COUNT(*) FROM events WHERE kind=?", (AUTO.REMINDER_MARK,)).fetchone()[0]
    assert n == 1


def test_fetch_interval_and_failure_backoff():
    c, tid = setup()
    box = MF.Mailbox("s@ly.example", "pw")
    calls = []

    def boom(_):
        calls.append(1)
        raise OSError("down")
    now = datetime.now()
    assert AUTO.run_fetch(c, CFG, tid, None, 30, WED) is None
    assert AUTO.run_fetch(c, CFG, tid, box, 0, WED, connect=boom) is None
    assert "失敗" in AUTO.run_fetch(c, CFG, tid, box, 30, WED, connect=boom)
    assert AUTO.run_fetch(c, CFG, tid, box, 30, WED, connect=boom) is None   # 30 分鐘內不重試
    assert len(calls) == 1
    assert AUTO.fetch_due(c, tid, 30, now + timedelta(minutes=31))
