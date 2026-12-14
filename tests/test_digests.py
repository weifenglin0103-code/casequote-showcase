"""資料摘要確認與分級：只有負責業務能寫與確認；主管只看已確認的摘要。"""
from datetime import date

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import cases as C
from casemgr import digests as DG
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)


@pytest.fixture
def ctx():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    cid = C.find_or_create_case(c, tid, "甲公司", "a@jia.example", date(2026, 10, 1), "業務A").case_id
    c.execute("UPDATE cases SET owner='業務A' WHERE id=?", (cid,))
    c.commit()
    return c, tid, cid


def test_only_owner_writes(ctx):
    c, tid, cid = ctx
    with pytest.raises(C.CaseError, match="負責業務"):
        DG.add_digest(c, tid, cid, "主管A", "標題", "內容")
    did = DG.add_digest(c, tid, cid, "業務A", "來信摘要", "客戶要 150 人活動", ["預算約 7 萬"])
    with pytest.raises(C.CaseError, match="負責業務"):
        DG.update_digest(c, tid, did, "主管A", "confirm")


def test_manager_sees_only_confirmed(ctx):
    c, tid, cid = ctx
    did = DG.add_digest(c, tid, cid, "業務A", "來信摘要", "客戶要 150 人活動", ["預算約 7 萬"])
    [d] = DG.list_digests(c, tid, cid, "主管A")
    assert d["hidden"] and d["summary"] is None and d["excerpts"] == []
    assert DG.update_digest(c, tid, did, "業務A", "confirm") == DG.CONFIRMED
    [d] = DG.list_digests(c, tid, cid, "主管A")
    assert d["summary"] == "客戶要 150 人活動" and d["excerpts"] == ["預算約 7 萬"] and d["confirmed_by"] == "業務A"


def test_edit_after_confirm_goes_back_to_draft(ctx):
    c, tid, cid = ctx
    did = DG.add_digest(c, tid, cid, "業務A", "t", "原本")
    DG.update_digest(c, tid, did, "業務A", "confirm")
    assert DG.update_digest(c, tid, did, "業務A", "save", "原本", []) == DG.CONFIRMED   # 沒改就維持
    assert DG.update_digest(c, tid, did, "業務A", "save", "改過", []) == DG.DRAFT
    assert DG.list_digests(c, tid, cid, "主管A")[0].get("hidden")
    assert DG.pending_count(c, tid, "業務A") == 1


def test_limits_and_validation(ctx):
    c, tid, cid = ctx
    did = DG.add_digest(c, tid, cid, "業務A", "t")
    with pytest.raises(C.CaseError, match="不能空白"):
        DG.update_digest(c, tid, did, "業務A", "confirm")
    with pytest.raises(C.CaseError, match="最多 6 句"):
        DG.update_digest(c, tid, did, "業務A", "save", "x", [str(i) for i in range(7)])
    with pytest.raises(C.CaseError, match="1500"):
        DG.add_digest(c, tid, cid, "業務A", "t", "字" * 1501)
    with pytest.raises(C.CaseError, match="標題"):
        DG.add_digest(c, tid, cid, "業務A", " ")
    assert DG.update_digest(c, tid, did, "業務A", "delete") == "已刪除"
    assert DG.list_digests(c, tid, cid, "業務A") == []


def test_other_tenant_cannot_touch(ctx):
    c, tid, cid = ctx
    did = DG.add_digest(c, tid, cid, "業務A", "t", "x")
    other = c.execute("SELECT id FROM tenants WHERE id<>?", (tid,)).fetchone()["id"]
    with pytest.raises(C.CaseError):
        DG.update_digest(c, other, did, "業務A", "confirm")


def test_source_must_belong_to_case(ctx):
    c, tid, cid = ctx
    with pytest.raises(C.CaseError, match="不屬於本案"):
        DG.add_digest(c, tid, cid, "業務A", "t", source_id=999)


def test_stale_draft_becomes_todo_and_reminder(ctx):
    from datetime import date
    from casemgr.reminders import due_items
    from casemgr.report import todo_items
    c, tid, cid = ctx
    DG.add_digest(c, tid, cid, "業務A", "來信摘要", "x")
    c.execute("UPDATE case_digests SET updated_at='2026-10-10 03:00:00'")
    c.commit()
    t = [x for x in todo_items(c, CFG, tid, date(2026, 10, 12)) if x["事件"] == "摘要待確認"]
    assert t and t[0]["狀態"] == "今天到期" and t[0]["責任人"] == "業務A"
    t = [x for x in due_items(c, CFG, tid, date(2026, 10, 14)) if x["事件"] == "摘要待確認"]
    assert t and t[0]["狀態"] == "已逾期"
    c.execute("UPDATE case_digests SET status='已確認'")
    assert not [x for x in todo_items(c, CFG, tid, date(2026, 10, 14)) if x["事件"] == "摘要待確認"]
