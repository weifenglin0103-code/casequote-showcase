"""每日到期提醒：工作日才寄、逾期每 7 天重寄、同日重跑不重寄、主管收彙總。"""
from datetime import date

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import cases as C
from casemgr import reminders as R
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.mailer import MailSettings

CFG = load_config(FIX)


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


@pytest.fixture
def mail(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)          # dryrun 預覽檔寫在暫存資料夾
    return MailSettings(mode="dryrun")


def setup_overdue(conn):
    t = conn.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    cid = C.find_or_create_case(conn, t, "甲公司", "a@jia.example", date(2026, 10, 1), "業務A").case_id
    conn.execute("UPDATE cases SET owner='業務A' WHERE id=?", (cid,))
    conn.commit()
    C.record_followup(conn, CFG, t, cid, date(2026, 10, 2), "業務A")
    return t


def test_weekend_skipped(conn, mail):
    t = setup_overdue(conn)
    assert R.send_daily(conn, CFG, mail, t, date(2026, 10, 17)) == {"skipped": "非工作日"}   # 週六


def test_overdue_first_then_weekly_and_manager_summary(conn, mail):
    t = setup_overdue(conn)
    first = R.send_daily(conn, CFG, mail, t, date(2026, 10, 14))
    assert first["items"] == 1
    assert {x["to"] for x in first["results"]} == {"業務A", "主管彙總"}
    assert R.send_daily(conn, CFG, mail, t, date(2026, 10, 15))["items"] == 0       # 隔天不重寄
    again = R.send_daily(conn, CFG, mail, t, date(2026, 10, 21))                     # 滿 7 天重寄
    assert again["items"] == 1 and R.due_items(conn, CFG, t, date(2026, 10, 22)) == []


def test_same_day_rerun_not_resent(conn, mail):
    t = setup_overdue(conn)
    R.send_daily(conn, CFG, mail, t, date(2026, 10, 14))
    n = conn.execute("SELECT COUNT(*) FROM outbox WHERE send_type LIKE '到期提醒%'").fetchone()[0]
    R.send_daily(conn, CFG, mail, t, date(2026, 10, 14))
    assert conn.execute("SELECT COUNT(*) FROM outbox WHERE send_type LIKE '到期提醒%'").fetchone()[0] == n
