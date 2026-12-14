"""主管督導、站內提醒、下次跟進日與畫面設定（寄信模式、收信信箱）。"""
from datetime import date

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import app_settings as AS
from casemgr import cases as C
from casemgr import supervision as SV
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.report import todo_items

CFG = load_config(FIX)
TODAY = date(2026, 10, 14)


@pytest.fixture
def ctx():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants ORDER BY id LIMIT 1").fetchone()[0]
    a = C.find_or_create_case(c, tid, "青禾基金會", "a@qinghe.example", date(2026, 10, 1), "x").case_id
    c.execute("UPDATE cases SET owner='業務B' WHERE id=?", (a,))
    c.commit()
    return c, tid, a


def test_flag_needs_manager_and_reason(ctx):
    c, tid, a = ctx
    with pytest.raises(C.CaseError, match="業務主管或總經理"):
        SV.set_flag(c, tid, a, True, "x", "業務B", "業務")
    with pytest.raises(C.CaseError, match="原因"):
        SV.set_flag(c, tid, a, True, " ", "主管A", "業務主管")
    SV.set_flag(c, tid, a, True, "預算砍半", "主管A", "業務主管")
    assert SV.flags(c, tid)[a]["reason"] == "預算砍半"
    SV.set_flag(c, tid, a, False, "", "主管A", "總經理")
    assert SV.flags(c, tid) == {}


def test_reminder_flow(ctx):
    c, tid, a = ctx
    with pytest.raises(C.CaseError, match="280"):
        SV.send_reminder(c, tid, a, "字" * 281, "主管A", "業務主管")
    rid = SV.send_reminder(c, tid, a, "週五前電話確認預算", "主管A", "業務主管")
    assert [r["id"] for r in SV.open_reminders(c, tid, "業務B")] == [rid]
    assert SV.open_reminders(c, tid, "業務C") == []
    with pytest.raises(C.CaseError, match="只有收到提醒"):
        SV.acknowledge(c, tid, rid, "主管A")
    SV.acknowledge(c, tid, rid, "業務B")
    assert SV.open_reminders(c, tid, "業務B") == []
    from casemgr.dashboards import notifications
    assert not any(n["label"] == "主管提醒" for n in notifications(c, CFG, tid, {"role": "業務", "name": "業務B"}, TODAY))


def test_next_followup_owner_only_and_todo(ctx):
    c, tid, a = ctx
    with pytest.raises(C.CaseError, match="負責業務"):
        SV.set_next_followup(c, tid, a, TODAY, "x", "業務C", TODAY)
    with pytest.raises(C.CaseError, match="早於今天"):
        SV.set_next_followup(c, tid, a, date(2026, 10, 13), "x", "業務B", TODAY)
    SV.set_next_followup(c, tid, a, date(2026, 10, 16), "電話確認預算", "業務B", TODAY)
    [t] = [t for t in todo_items(c, CFG, tid, TODAY) if t["事件"] == "下次跟進"]
    assert t["狀態"] == "已排定" and t["期限"] == "2026-10-16" and t["原因"] == "電話確認預算"
    [t] = [t for t in todo_items(c, CFG, tid, date(2026, 10, 17)) if t["事件"] == "下次跟進"]
    assert t["狀態"] == "已逾期"
    SV.set_next_followup(c, tid, a, None, "", "業務B", TODAY)
    assert not [t for t in todo_items(c, CFG, tid, TODAY) if t["事件"] == "下次跟進"]


def test_mail_mode_setting(ctx, monkeypatch):
    c, tid, a = ctx
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.setenv("MAIL_MODE", "dryrun")
    assert AS.mail_settings(c).mode == "dryrun"
    with pytest.raises(C.CaseError, match="SMTP_HOST|MAIL_TEST_TO"):
        AS.set_mail_mode(c, "test", "管理者")
    monkeypatch.setenv("SMTP_HOST", "smtp.example")
    monkeypatch.setenv("MAIL_TEST_TO", "t@example.com")
    monkeypatch.setenv("MAIL_FROM", "f@example.com")
    AS.set_mail_mode(c, "test", "管理者")
    assert AS.mail_settings(c).mode == "test"


def test_mailbox_settings(ctx):
    c, tid, a = ctx
    secret = {"user": "box@example.com", "app_password": "abcd efgh", "folder": "INBOX", "days": 7}
    assert AS.mailbox_for(c, tid, None)[0] is None
    box, _ = AS.mailbox_for(c, tid, secret)
    assert box.folder == "INBOX" and box.app_password == "abcdefgh"
    AS.set_mailbox(c, tid, True, "Leads", 3, 30, "管理者")
    box, _ = AS.mailbox_for(c, tid, secret)
    assert (box.folder, box.days) == ("Leads", 3) and AS.auto_fetch_minutes(c, tid, None) == "30"
    AS.set_mailbox(c, tid, False, "Leads", 3, 0, "管理者")
    assert AS.mailbox_for(c, tid, secret) == (None, "已在管理後台關閉收信")
    with pytest.raises(C.CaseError, match="15～1440"):
        AS.set_mailbox(c, tid, True, "x", 3, 5, "管理者")


def test_sales_sees_and_assigns_only_own_imports(ctx):
    from casemgr.ingest import assign_source, unassigned_sources
    c, tid, a = ctx      # a：業務B 負責
    s1, _ = C.register_source(c, tid, None, "業務筆記", TODAY, "甲公司想詢價", ref="n1.txt", imported_by="業務B")
    s2, _ = C.register_source(c, tid, None, "業務筆記", TODAY, "乙公司想詢價", ref="n2.txt", imported_by="業務C")
    assert [r["id"] for r in unassigned_sources(c, tid, "業務B")] == [s1]
    assert {r["id"] for r in unassigned_sources(c, tid)} == {s1, s2}
    with pytest.raises(C.CaseError, match="自己匯入"):
        assign_source(c, tid, s2, "業務B", case_id=a, as_sales=True)
    b = C.find_or_create_case(c, tid, "暖丘寵物", "pet@nuanqiu.example", TODAY, "x").case_id
    c.execute("UPDATE cases SET owner='業務C' WHERE id=?", (b,))
    with pytest.raises(C.CaseError, match="自己負責"):
        assign_source(c, tid, s1, "業務B", case_id=b, as_sales=True)
    cid = assign_source(c, tid, s1, "業務B", company="新客戶甲", as_sales=True)
    assert C.get_case(c, tid, cid)["owner"] == "業務B"
    with pytest.raises(C.CaseError, match="其他業務"):
        s3, _ = C.register_source(c, tid, None, "業務筆記", TODAY, "暖丘又來信", ref="n3.txt", imported_by="業務B")
        assign_source(c, tid, s3, "業務B", company="暖丘寵物", contact_email="pet@nuanqiu.example", as_sales=True)
    assert C.get_case(c, tid, b)["owner"] == "業務C"
    assign_source(c, tid, s2, "主管A", case_id=a)     # 主管不受限
