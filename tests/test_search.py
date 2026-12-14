from datetime import date

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import cases as C
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.search import search_cases

CFG = load_config(FIX)


@pytest.fixture
def ctx():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid, other = [r["id"] for r in c.execute("SELECT id FROM tenants ORDER BY id LIMIT 2")]
    a = C.find_or_create_case(c, tid, "青禾基金會", "a@qinghe.example", date(2026, 10, 1), "x").case_id
    b = C.find_or_create_case(c, tid, "暖丘寵物用品有限公司", "pet@nuanqiu.example", date(2026, 10, 2), "x").case_id
    C.find_or_create_case(c, other, "青禾基金會", "z@qinghe.example", date(2026, 10, 1), "x")
    c.execute("UPDATE cases SET owner='業務B' WHERE id=?", (a,))
    c.commit()
    return c, tid, a, b


def test_by_company_email_owner_and_case_no(ctx):
    c, tid, a, b = ctx
    assert [r["id"] for r in search_cases(c, tid, "青禾")] == [a]
    assert [r["id"] for r in search_cases(c, tid, "nuanqiu")] == [b]
    assert search_cases(c, tid, "業務B")[0]["matched"] == ["負責業務"]
    no = c.execute("SELECT case_no FROM cases WHERE id=?", (b,)).fetchone()[0]
    assert search_cases(c, tid, no)[0]["id"] == b


def test_only_own_tenant_and_short_query(ctx):
    c, tid, a, b = ctx
    assert len(search_cases(c, tid, "qinghe")) == 1
    assert search_cases(c, tid, "青") == [] and search_cases(c, tid, "  ") == []


def test_contact_from_confirmed_requirement(ctx):
    c, tid, a, b = ctx
    C.confirm_field(c, CFG, tid, a, "contact", "王小姐", "業務B")
    assert [r["id"] for r in search_cases(c, tid, "王小姐")] == [a]


def test_sales_only_find_own_cases(ctx):
    c, tid, a, b = ctx
    assert [r["id"] for r in search_cases(c, tid, "qinghe", owner="業務B")] == [a]
    assert search_cases(c, tid, "nuanqiu", owner="業務B") == []


def test_reassign_owner_moves_visibility(ctx):
    c, tid, a, b = ctx
    names = [r[0] for r in c.execute("SELECT name FROM staff WHERE tenant_id=? AND active=1 AND role='業務'", (tid,))]
    new = next(n for n in names if n != "業務B")
    gm = c.execute("SELECT name FROM staff WHERE tenant_id=? AND role='總經理'", (tid,)).fetchone()
    if gm:
        with pytest.raises(C.CaseError, match="不能派給總經理"):
            C.reassign_owner(c, tid, a, gm[0], "主管", "x")
    mgr = c.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務主管'", (tid,)).fetchone()
    if mgr:
        with pytest.raises(C.CaseError, match="不能派給業務主管"):
            C.reassign_owner(c, tid, a, mgr[0], "主管", "x")
    with pytest.raises(C.CaseError, match="理由"):
        C.reassign_owner(c, tid, a, new, "主管", " ")
    with pytest.raises(C.CaseError, match="在職"):
        C.reassign_owner(c, tid, a, "路人甲", "主管", "x")
    assert C.reassign_owner(c, tid, a, new, "主管", "休假代理") == "業務B"
    assert search_cases(c, tid, "qinghe", owner="業務B") == []
    assert [r["id"] for r in search_cases(c, tid, "qinghe", owner=new)] == [a]
    ev = c.execute("SELECT detail FROM events WHERE kind='改派負責人'").fetchone()[0]
    assert "休假代理" in ev and "業務B" in ev
