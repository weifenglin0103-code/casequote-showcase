"""主管審查補強：防拆單、核准指紋與防竄改、成本表效期、收款風險、變更單、AI 關鍵條款、遮蔽、會計匯出、案件存取。"""
import json
import sqlite3
from datetime import date

import pytest

from casemgr import cases as C
from casemgr import controls as CT
from casemgr.ai_extract import mask, vet
from casemgr.db import connect
from casemgr.pricing import calculate_quote
from casemgr.quotes import approve_quote, save_quote_version, sendable_problems
from tests.test_approval_turns import CFG, T

D = date(2026, 10, 9)


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    CT.mark_cost_reviewed(c, T(c, "nixi"), "主管B", D)
    return c


def make_case(conn, company, rename=None):
    tid = T(conn, "nixi")
    r = C.find_or_create_case(conn, tid, company, f"a@{company.encode().hex()[:8]}.example", date(2026, 10, 1), "x")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    for f, v in {"contact": "王小姐", "start_date": "2026-11-01", "budget": 75000, "event_date": "2026-11-07",
                 "attendees": 150, "venue": "台北", "service_items": ["舞台"]}.items():
        C.confirm_field(conn, CFG, tid, r.case_id, f, v, "業務B")
    C.advance_stage(conn, CFG, tid, r.case_id, "提案", "業務B")
    if rename:          # 同一客戶的另一個案件（例如不同窗口來詢價）
        conn.execute("UPDATE cases SET company_name=? WHERE id=?", (rename, r.case_id))
    return tid, r.case_id


def quote(conn, tid, cid, cost=50550, on=D):
    q = calculate_quote([("stage", "舞台搭設", cost)], "0.12", "0.30", "0.18")
    return save_quote_version(conn, CFG, tid, cid, q, on, "業務B")


def reasons(conn, qid):
    return [r["規則"] for r in json.loads(conn.execute("SELECT approval_reasons FROM quotes WHERE id=?",
                                                     (qid,)).fetchone()[0])]


def approve_all(conn, tid, qid):
    st = approve_quote(conn, tid, qid, "主管B", note="同意")
    if st == "待加簽":
        st = approve_quote(conn, tid, qid, "總經理B", note="同意")
    return st


def test_split_quotes_escalate_to_gm(conn):
    tid, c1 = make_case(conn, "拆單客戶股份有限公司")
    q1 = quote(conn, tid, c1, cost=900000)                      # 單張未達 200 萬
    assert "總經理" not in json.loads(conn.execute("SELECT required_roles FROM quotes WHERE id=?", (q1,)).fetchone()[0])
    _, c2 = make_case(conn, "拆單第二案", rename="拆單客戶")                          # 名稱寫法不同仍視為同客戶
    q2 = quote(conn, tid, c2, cost=900000)
    assert "疑似拆單" in reasons(conn, q2)
    assert "總經理" in json.loads(conn.execute("SELECT required_roles FROM quotes WHERE id=?", (q2,)).fetchone()[0])


def test_approved_quote_locked_and_tamper_detected(conn):
    tid, cid = make_case(conn, "鎖定客戶")
    qid = quote(conn, tid, cid)
    assert approve_all(conn, tid, qid) == "已核准"
    assert conn.execute("SELECT approved_hash FROM quotes WHERE id=?", (qid,)).fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="不可修改"):
        conn.execute("UPDATE quotes SET price_ex_tax=1 WHERE id=?", (qid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE approvals SET decision='退回' WHERE quote_id=?", (qid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM approvals WHERE quote_id=?", (qid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM events")
    # 繞過觸發器直接改資料庫（例如還原被動過的檔案）：寄送前比對指紋仍會擋下
    conn.execute("DROP TRIGGER trg_quote_locked")
    conn.execute("UPDATE quotes SET price_ex_tax=price_ex_tax-1 WHERE id=?", (qid,))
    assert any("核准時不一致" in p for p in sendable_problems(conn, tid, qid))
    from casemgr.documents import customer_quote_data
    with pytest.raises(C.CaseError, match="不一致"):
        customer_quote_data(conn, CFG, tid, qid)


def test_doc_carries_approval_ref(conn):
    tid, cid = make_case(conn, "文件客戶")
    qid = quote(conn, tid, cid)
    approve_all(conn, tid, qid)
    from casemgr.documents import customer_quote_data
    ref = customer_quote_data(conn, CFG, tid, qid)["approval_ref"]
    assert ref.startswith("v1-") and len(ref) == 11


def test_cost_table_expired_escalates(conn):
    tid, cid = make_case(conn, "成本客戶")
    qid = quote(conn, tid, cid, on=date(2027, 6, 1))
    assert "成本表逾期" in reasons(conn, qid)


def test_overdue_and_credit_limit_escalate(conn):
    tid, cid = make_case(conn, "欠款客戶")
    conn.execute("INSERT INTO billing (tenant_id, case_id, kind, amount, due_on, created_by) VALUES (?,?,?,?,?,?)",
                 (tid, cid, "尾款", 100000, "2026-07-01", "x"))
    CT.set_policy(conn, tid, {"credit_limits": {"欠款客戶": 120000}}, "總經理B")
    _, c2 = make_case(conn, "欠款第二案", rename="欠款客戶")
    qid = quote(conn, tid, c2)
    rs = reasons(conn, qid)
    assert "逾期未收" in rs and "超過信用額度" in rs
    assert CT.dunning(conn, tid, D)[0]["階段"] == "主管介入"


def test_change_order_flow_creates_billing(conn):
    tid, cid = make_case(conn, "追加客戶")
    qid = quote(conn, tid, cid)
    with pytest.raises(C.CaseError, match="還沒有寄出"):
        CT.create_change_order(conn, CFG, tid, cid, "業務B", "加場", "客戶要求", 8, 20000, "12/15 來信")
    approve_all(conn, tid, qid)
    conn.execute("UPDATE quotes SET status='已寄出', sent_on='2026-10-10' WHERE id=?", (qid,))
    with pytest.raises(C.CaseError, match="依據"):
        CT.create_change_order(conn, CFG, tid, cid, "業務B", "加場", "客戶要求", 8, 20000, "")
    co = CT.create_change_order(conn, CFG, tid, cid, "業務B", "加場", "客戶要求", 8, 20000, "12/15 來信")
    with pytest.raises(C.CaseError):
        CT.decide_change_order(conn, tid, co, "業務B", True, "", D)          # 不可自己核准
    st = CT.decide_change_order(conn, tid, co, "主管B", True, "", D)
    if st == "待總經理核准":
        st = CT.decide_change_order(conn, tid, co, "總經理B", True, "", D)
    assert st == "已核准"
    assert conn.execute("SELECT amount FROM billing WHERE case_id=? AND kind='追加'", (cid,)).fetchone()[0] == 21000


def test_ai_negation_dropped_and_key_terms_need_single_confirm():
    from casemgr.config import FieldDef
    f = FieldDef(code="maint", label="含維護", type="bool", required=False)
    ok, dropped = vet([f], [{"field": "maint", "value_json": "true", "quote": "報價不含維護費用"}], "報價不含維護費用")
    assert not ok and "否定詞" in dropped[0]
    assert CT.is_key_term("保固期") and not CT.is_key_term("參加人數")


def test_mask_personal_data_keeps_amounts():
    t = mask("統編：12345678 A123456789 0912-345-678 4111-1111-1111-1111 預算 1500000 a@b.com")
    assert "12345678" not in t and "A123456789" not in t and "4111" not in t and "a@b.com" not in t
    assert "1500000" in t


def test_accounting_csv(conn):
    tid, cid = make_case(conn, "會計客戶")
    conn.execute("INSERT INTO billing (tenant_id, case_id, kind, amount, due_on, invoice_no, created_by)"
                 " VALUES (?,?,?,?,?,?,?)", (tid, cid, "訂金", 105000, "2026-10-20", "AB12345678", "x"))
    rows = CT.accounting_rows(conn, CFG, tid, date(2026, 10, 1), date(2026, 10, 31))
    assert rows[0]["未稅金額"] == 100000 and rows[0]["稅額"] == 5000
    assert CT.accounting_csv(rows).decode("utf-8-sig").startswith("客戶名稱,")


def test_sales_cannot_open_others_case(conn):
    tid, cid = make_case(conn, "別人客戶")
    case = C.get_case(conn, tid, cid)
    with pytest.raises(C.CaseError, match="無權"):
        CT.assert_case_access(conn, tid, case, {"name": "業務X", "role": "業務"})
    CT.assert_case_access(conn, tid, case, {"name": "業務B", "role": "業務"})
    CT.assert_case_access(conn, tid, case, {"name": "主管B", "role": "業務主管"})
