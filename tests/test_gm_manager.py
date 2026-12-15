"""總經理與業務主管試用報告（2026.12.14）的驗收情境。"""
from datetime import date, timedelta
from pathlib import Path

import pytest

from casemgr import approval_policy as AP
from casemgr import assignments as AS
from casemgr import auth as A
from casemgr import cases as C
from casemgr import management as M
from casemgr import remember as R
from casemgr import team as TM
from casemgr import todos as T
from casemgr import weekly as W
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.pricing import calculate_quote
from casemgr.quotes import approve_quote, complete_condition, pending_role, save_quote_version, sendable_problems
from casemgr.report import todo_items

CFG = load_config(Path(__file__).resolve().parent / "fixtures" / "config")
TODAY = date(2026, 10, 14)
MGR = {"name": "主管B", "role": "業務主管"}
GM = {"name": "總經理B", "role": "總經理"}


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]
    c.execute("INSERT INTO staff (tenant_id, name, role) VALUES (?, '業務C', '業務')", (tid,))
    c.execute("UPDATE staff SET account_status=?", (A.ACTIVE,))
    c.commit()
    return c


def tid_of(conn):
    return conn.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]


def proposal(conn, company="青禾基金會"):
    tid = tid_of(conn)
    r = C.find_or_create_case(conn, tid, company, f"a@{company.encode().hex()[:8]}.example", date(2026, 10, 1), "x")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    for f, v in {"contact": "王小姐", "start_date": "2026-11-01", "budget": 75000, "event_date": "2026-11-07",
                 "attendees": 150, "venue": "台北", "service_items": ["舞台"]}.items():
        C.confirm_field(conn, CFG, tid, r.case_id, f, v, "業務B")
    C.advance_stage(conn, CFG, tid, r.case_id, "提案", "業務B")
    return tid, r.case_id


def quote(conn, tid, cid, cost, price=None, **kw):
    ind = CFG.industries["event"]
    q = calculate_quote([("stage", "舞台搭設", cost)], ind.mgmt_fee_rate, ind.target_margin, ind.min_margin,
                        CFG.common.tax_rate, price)
    return save_quote_version(conn, CFG, tid, cid, q, TODAY, "業務B", **kw)


def qrow(conn, qid):
    return conn.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()


# ---------- P0 登入：每個分頁各自登入 ----------

def test_tab_tokens_are_independent(conn):
    tid = tid_of(conn)
    sid = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM staff WHERE tenant_id=?", (tid,))}
    gm_tab = R.issue(conn, sid["總經理B"])
    sales_tab = R.issue(conn, sid["業務B"])          # 另一個分頁登入業務
    assert R.check(conn, gm_tab, sid["總經理B"])     # 總經理的分頁仍是總經理
    assert not R.check(conn, gm_tab, sid["業務B"])
    assert R.check(conn, sales_tab, sid["業務B"])
    R.revoke(conn, sales_tab)                        # 業務分頁登出，不影響總經理分頁
    assert R.check(conn, gm_tab, sid["總經理B"]) and not R.check(conn, sales_tab, sid["業務B"])
    conn.execute("UPDATE staff SET password_hash='changed' WHERE id=?", (sid["總經理B"],))
    assert not R.check(conn, gm_tab, sid["總經理B"])  # 改密碼後失效，要求重新登入


# ---------- P0 核准：一般、超額、低毛利、自行核准、核准後改價 ----------

def test_general_quote_needs_manager_only(conn):
    tid, cid = proposal(conn)
    qid = quote(conn, tid, cid, 50000)
    assert pending_role(conn, qrow(conn, qid)) == "業務主管"
    assert approve_quote(conn, tid, qid, "主管B") == "已核准"


def test_policy_amount_discount_special_terms(conn):
    tid, cid = proposal(conn)
    AP.set_policy(conn, tid, {"gm_amount_ex_tax": 60000, "max_discount_pct": 5}, "總經理B")
    qid = quote(conn, tid, cid, 50000)                       # 建議價已超過 6 萬 → 金額升級
    rules = {r["規則"] for r in AP.quote_reasons(qrow(conn, qid)) if r["層級"] == "總經理"}
    assert "金額" in rules
    assert approve_quote(conn, tid, qid, "主管B") == "待加簽"
    assert approve_quote(conn, tid, qid, "總經理B") == "已核准"
    q2 = quote(conn, tid, cid, 10000, special_terms="保固延長為三年")
    reasons = AP.quote_reasons(qrow(conn, q2))
    assert any(r["規則"] == "特殊條款" for r in reasons)


def test_low_margin_escalates_and_shows_required_price(conn):
    tid, cid = proposal(conn)
    qid = quote(conn, tid, cid, 50000, price=58000)
    q = qrow(conn, qid)
    reasons = AP.quote_reasons(q)
    assert any(r["規則"] == "低毛利" and r["層級"] == "總經理" for r in reasons)
    std = next(r for r in reasons if r["規則"] == "低於標準")
    assert "需報" in std["說明"]
    # 報告示例：成本 94.8 萬、要 25% 毛利 → 至少 126.4 萬
    assert AP.price_for_margin(948000, 0, 25) == 1264000


def test_self_approval_and_version_change(conn):
    tid, cid = proposal(conn)
    qid = quote(conn, tid, cid, 50000)
    with pytest.raises(C.CaseError):
        approve_quote(conn, tid, qid, "業務B")                 # 不可核准自己的報價
    with pytest.raises(C.CaseError):
        approve_quote(conn, tid, qid, "主管B", expected_version=9)   # 畫面上的版本已變，不可送出
    approve_quote(conn, tid, qid, "主管B")
    q2 = quote(conn, tid, cid, 52000)                          # 核准後改價 → 新版要重新審核
    assert qrow(conn, qid)["status"] == "作廢" and qrow(conn, q2)["status"] == "待送核"


def test_conditional_reject_and_escalate(conn):
    tid, cid = proposal(conn)
    qid = quote(conn, tid, cid, 50000)
    with pytest.raises(C.CaseError):
        approve_quote(conn, tid, qid, "主管B", "附條件核准")    # 要列條件
    assert approve_quote(conn, tid, qid, "主管B", "附條件核准", conditions=["客戶書面確認場地"]) == "已核准"
    probs = sendable_problems(conn, tid, qid)
    assert any("條件未完成" in p for p in probs)               # 條件完成前不可寄
    cond = conn.execute("SELECT id FROM quote_conditions WHERE quote_id=?", (qid,)).fetchone()["id"]
    complete_condition(conn, tid, cond, "業務B", "已收到客戶回信")
    assert not any("條件未完成" in p for p in sendable_problems(conn, tid, qid))
    q2 = quote(conn, tid, cid, 51000)
    assert approve_quote(conn, tid, q2, "主管B", "升級總經理", "折扣需總經理決定") == "待加簽"
    assert pending_role(conn, qrow(conn, q2)) == "總經理"
    assert approve_quote(conn, tid, q2, "總經理B", "拒絕", "毛利不足") == "拒絕"
    with pytest.raises(C.CaseError):
        quote(conn, tid, cid, 0, price=10000)                    # 成本未填不能送審


# ---------- 主管：逾期判斷、案件歸屬 ----------

def test_review_case_owner_and_verify_due(conn):
    tid = tid_of(conn)
    r = C.find_or_create_case(conn, tid, "宏霖保經", "a@honglin.example", date(2026, 10, 12), "x")
    conn.execute("UPDATE cases SET owner='業務B', needs_review=1, review_note='筆記由業務B記錄' WHERE id=?", (r.case_id,))
    conn.commit()
    t = next(t for t in T.enrich(todo_items(conn, CFG, tid, TODAY), TODAY)
             if t["case_id"] == r.case_id and t["事件"] == "人工核對")
    assert t["分類"] == "無期限"                                # 未設期限，不算逾期
    assert TM.people(conn, tid, r.case_id)["負責狀態"] == "暫定"
    TM.set_verify_due(conn, tid, r.case_id, TODAY - timedelta(days=1), "主管B", "業務主管")
    t = next(t for t in T.enrich(todo_items(conn, CFG, tid, TODAY), TODAY)
             if t["case_id"] == r.case_id and t["事件"] == "人工核對")
    assert t["分類"] == "逾期"
    TM.confirm_owner(conn, tid, r.case_id, "業務C", "主管B", "業務主管", "確認為新案")
    p = TM.people(conn, tid, r.case_id)
    assert p["負責狀態"] == "正式" and p["正式負責人"] == "業務C" and p["記錄人"] == "業務B"   # 原記錄人可追溯
    h = TM.owner_history(conn, tid, r.case_id)
    assert h[0]["原負責人"] == "業務B" and h[0]["新負責人"] == "業務C"
    with pytest.raises(C.CaseError):
        TM.confirm_owner(conn, tid, r.case_id, "業務C", "業務B", "業務")       # 業務不能分派


def test_batch_assign_handover_and_delegate(conn):
    tid, c1 = proposal(conn, "甲公司")
    _, c2 = proposal(conn, "乙公司")
    with pytest.raises(C.CaseError):
        TM.assign(conn, tid, [c1], "總經理B", "主管B", "業務主管", "x")        # 只能派給業務
    assert TM.handover(conn, tid, "業務B", "業務C", "主管B", "業務主管", "調職") == 2
    assert {r["owner"] for r in conn.execute("SELECT owner FROM cases WHERE id IN (?,?)", (c1, c2))} == {"業務C"}
    conn.execute("UPDATE cases SET next_followup_on=? WHERE id=?", (TODAY.isoformat(), c1))
    conn.commit()
    TM.set_away(conn, tid, "業務C", TODAY, TODAY + timedelta(days=2), "業務B", "主管B", "業務主管")
    from casemgr.dashboards import _todos
    assert any(t["case_id"] == c1 for t in _todos(conn, CFG, tid, TODAY, "業務B"))       # 代理人看得到
    w = {r["業務"]: r for r in TM.workload(conn, CFG, tid, TODAY)}
    assert w["業務C"]["進行中"] == 2 and w["業務C"]["點數"] == 4


# ---------- 交辦與風險：回報、退回、結案、逾期升級 ----------

def test_assignment_cycle_and_escalation(conn):
    tid, cid = proposal(conn)
    aid = AS.create(conn, tid, cid, "交辦", "說明停滯原因", "業務B", TODAY + timedelta(days=1), "主管B", "業務主管",
                    today=TODAY)
    assert any(t["事件"] == "交辦" and t["責任人"] == "業務B" for t in todo_items(conn, CFG, tid, TODAY))
    with pytest.raises(C.CaseError):
        AS.report(conn, tid, aid, "業務C", "x")                      # 只有被交辦的人能回報
    AS.report(conn, tid, aid, "業務B", "客戶預算延後")
    assert any(t["事件"] == "交辦待複核" and t["責任人"] == "主管B" for t in todo_items(conn, CFG, tid, TODAY))
    AS.review(conn, tid, aid, "主管B", "業務主管", False, "請附下次聯絡日")
    assert AS.get(conn, tid, aid)["status"] == "進行中"
    AS.report(conn, tid, aid, "業務B", "10/20 再聯絡")
    AS.review(conn, tid, aid, "主管B", "業務主管", True)
    assert AS.get(conn, tid, aid)["status"] == "已結案" and len(AS.history(conn, aid)) == 5
    rid = AS.create(conn, tid, cid, "風險", "大額報價即將失效", "業務B", TODAY, "主管B", "業務主管", impact=1_500_000,
                    today=TODAY)
    assert not AS.escalated(conn, tid, TODAY)
    assert [a["id"] for a in AS.escalated(conn, tid, TODAY + timedelta(days=1))] == [rid]
    dl = M.decision_list(conn, CFG, tid, {**GM, "tenant_id": tid}, TODAY + timedelta(days=1))
    assert dl[0]["類型"] == "風險逾期升級"                            # 逾期的重大風險排在最前面


# ---------- 經營數字 ----------

def test_overview_zero_vs_missing_and_targets(conn):
    tid, cid = proposal(conn)
    ov = M.overview(conn, CFG, tid, TODAY)
    assert ov["成交件數"] == 0 and "零成交" in ov["零成交說明"] and ov["達成率"] is None
    M.set_target(conn, tid, "2026-10", 1_000_000, "總經理B", "總經理")
    qid = quote(conn, tid, cid, 50000)
    approve_quote(conn, tid, qid, "主管B")
    conn.execute("UPDATE quotes SET status='已寄出', sent_on=? WHERE id=?", (TODAY.isoformat(), qid))
    conn.commit()
    ov = M.overview(conn, CFG, tid, TODAY)
    assert ov["達成率"] == 0 and len(ov["有效報價"]) == 1 and ov["預估成交"]["合計"] > 0
    q2 = quote(conn, tid, cid, 52000)                                  # 新版未寄出：舊版不重複計入
    assert M.effective_quotes(conn, CFG, tid, TODAY) == []
    assert q2


def test_finance_separates_won_recognized_received(conn):
    tid, cid = proposal(conn)
    qid = quote(conn, tid, cid, 50000)
    approve_quote(conn, tid, qid, "主管B")
    conn.execute("UPDATE quotes SET status='已寄出', sent_on=? WHERE id=?", (TODAY.isoformat(), qid))
    conn.commit()
    for st in ("範圍確認", "議價", "簽約"):
        C.advance_stage(conn, CFG, tid, cid, st, "業務B", reason="客戶確認")
    b = M.add_billing(conn, tid, cid, "訂金", 30000, TODAY - timedelta(days=1), "業務B")
    M.add_billing(conn, tid, cid, "尾款", 40000, TODAY + timedelta(days=30), "業務B")
    f = M.finance(conn, tid, TODAY)
    assert f["實收"] == 0 and len(f["逾期應收"]) == 1
    M.update_billing(conn, tid, b, "業務B", accepted_on=TODAY, invoiced_on=TODAY, invoice_no="AB-1",
                     received_on=TODAY, received_amount=30000)
    f = M.finance(conn, tid, TODAY)
    assert (f["已認列營收"], f["實收"], f["應收未收"]) == (30000, 30000, 40000) and not f["逾期應收"]


# ---------- 週報 ----------

def test_weekly_report_versions_exports_and_ai(conn):
    tid, cid = proposal(conn)
    r = W.meeting_report(conn, CFG, tid, TODAY - timedelta(days=6), TODAY)
    titles = [s["title"] for s in r["sections"]]
    for need in ("本期與上期比較", "本月業績與目標", "個人產出", "停滯案件", "退件分析", "未完成交辦", "下週預計成交", "待主管協助"):
        assert need in titles
    assert all(s["type"] in ("事實", "推估", "建議") for s in r["sections"])
    assert W.to_pdf(r)[:4] == b"%PDF" and W.to_excel(r)[:2] == b"PK"
    seen = {}
    r["ai_summary"] = W.ai_summary(r, "k", "m", caller=lambda p: seen.setdefault("p", p) and "本週無成交（待確認）")
    assert "不可表示已核准" in seen["p"]
    vid = W.save_version(conn, tid, r, "主管B")
    assert W.load_version(conn, tid, vid)["ai_summary"] and W.versions(conn, tid)[0]["id"] == vid
    assert len(W.gm_brief(r)["sections"]) == len(W.GM_SECTIONS)
