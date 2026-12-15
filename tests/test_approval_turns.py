"""不可自我核准、同時簽核保護、待我簽核清單。"""
from datetime import date
from pathlib import Path

import pytest

from casemgr import cases as C
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.pricing import calculate_quote
from casemgr.quotes import approve_quote, pending_for, save_quote_version

FIX = Path(__file__).resolve().parent / "fixtures" / "config"  # 測試專用設定
CFG = load_config(FIX)


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def T(conn, code):
    return conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]


def quote(conn, company="青禾基金會", by="業務B", manual=None):
    tid = T(conn, "nixi")
    r = C.find_or_create_case(conn, tid, company, f"a@{len(company)}{company.encode().hex()[:6]}.example",
                              date(2026, 10, 1), "x")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    for f, v in {"contact": "王小姐", "start_date": "2026-11-01", "budget": 75000, "event_date": "2026-11-07",
                 "attendees": 150, "venue": "台北", "service_items": ["舞台"]}.items():
        C.confirm_field(conn, CFG, tid, r.case_id, f, v, "業務B")
    C.advance_stage(conn, CFG, tid, r.case_id, "提案", "業務B")
    q = calculate_quote([("stage", "舞台搭設", 50550)], "0.12", "0.30", "0.18", manual_price_ex_tax=manual)
    return tid, save_quote_version(conn, CFG, tid, r.case_id, q, date(2026, 10, 9), by)


# ---------- 核准補強 ----------

def test_cannot_approve_own_quote(conn):
    tid, qid = quote(conn, by="主管B")
    with pytest.raises(C.CaseError, match="自己"):
        approve_quote(conn, tid, qid, "主管B", note="例外核准：測試意見")
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0


def test_stale_status_does_not_double_approve(conn):
    tid, qid = quote(conn)
    approve_quote(conn, tid, qid, "主管B", note="例外核准：測試意見")
    with pytest.raises(C.CaseError):
        approve_quote(conn, tid, qid, "主管B", note="例外核准：測試意見")       # 已核准，不可再簽
    assert conn.execute("SELECT COUNT(*) FROM approvals WHERE quote_id=?", (qid,)).fetchone()[0] == 1


def test_pending_for_lists_by_role_and_excludes_own(conn):
    tid, q1 = quote(conn, company="甲公司")
    _, q2 = quote(conn, company="乙公司", manual=65000)     # 低毛利，需總經理加簽
    _, q3 = quote(conn, company="丙公司", by="主管B")       # 主管自己建立
    assert {p["id"] for p in pending_for(conn, tid, "主管B")} == {q1, q2}
    assert [p["id"] for p in pending_for(conn, tid, "總經理B")] == [q3]   # 主管自建，第一關由總經理核准
    approve_quote(conn, tid, q2, "主管B", note="例外核准：測試意見")
    assert [p["id"] for p in pending_for(conn, tid, "總經理B")] == [q2, q3]
    assert pending_for(conn, tid, "業務B") == []
    assert pending_for(conn, tid, "不存在的人") == []
    assert pending_for(conn, T(conn, "muqi"), "主管C") == []


def test_manager_created_quote_is_signed_off_by_gm_from_pending_list(conn):
    tid, qid = quote(conn, by="主管B", manual=65000)         # 主管自建且需加簽
    for _ in range(2):                                       # 兩關都應出現在總經理的待簽清單
        assert [p["id"] for p in pending_for(conn, tid, "總經理B")] == [qid]
        assert pending_for(conn, tid, "主管B") == []
        status = approve_quote(conn, tid, qid, "總經理B", note="例外核准：測試意見")
    assert status == "已核准"
    assert pending_for(conn, tid, "總經理B") == []
