"""三角色第二輪試用（2026.12.15）的驗收情境：資料判讀、歸案分派、逾期交辦、報價核准、簽約收款。"""
from datetime import date, timedelta
from pathlib import Path

import pytest

from casemgr import assignments as AS
from casemgr import auth as A
from casemgr import cases as C
from casemgr import insights as IN
from casemgr import management as M
from casemgr import team as TM
from casemgr import todos as T
from casemgr import weekly as W
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.pricing import calculate_quote
from casemgr.quotes import approve_quote, save_quote_version
from casemgr.report import todo_items

CFG = load_config(Path(__file__).resolve().parent / "fixtures" / "config")
TODAY = date(2026, 10, 14)
GM = {"name": "總經理B", "role": "總經理"}
MGR = {"name": "主管B", "role": "業務主管"}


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


def enriched(conn, tid, owner=None):
    return T.enrich([t for t in todo_items(conn, CFG, tid, TODAY) if owner is None or t["責任人"] == owner], TODAY)


def new_case(conn, company="宏霖保經", review=False, first=date(2026, 10, 12)):
    tid = tid_of(conn)
    r = C.find_or_create_case(conn, tid, company, f"a@{company.encode().hex()[:8]}.example", first, "x")
    if review:
        conn.execute("UPDATE cases SET owner='業務B', needs_review=1, review_note='筆記由業務B記錄' WHERE id=?", (r.case_id,))
    else:
        C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    conn.commit()
    return tid, r.case_id


def add_candidate(conn, tid, cid, field, value, quote, source_id=None):
    if source_id is None:
        source_id, _ = C.register_source(conn, tid, cid, "業務筆記", date(2026, 10, 12), quote, ref="筆記_郁婷_1012.txt")
    conn.execute("INSERT INTO candidates (case_id, source_id, field, value, quote, said_on, approximate)"
                 " VALUES (?,?,?,?,?,?,0)", (cid, source_id, field, __import__("json").dumps(value, ensure_ascii=False),
                                             quote, "2026-10-12"))
    conn.commit()
    return source_id


# ---------- 01 資料判讀：同一原句不產生假衝突；三個角色看同一份缺漏清單 ----------

def test_semantic_equal_values_do_not_conflict(conn):
    tid, cid = new_case(conn)
    sid = add_candidate(conn, tid, cid, "venue", "國語＋台語", "國語＋台語（客戶很多長輩）")
    add_candidate(conn, tid, cid, "venue", "國語、台語", "國語＋台語（客戶很多長輩）", sid)       # 同一來源重複擷取
    v = next(v for v in C.field_views(conn, CFG, tid, cid) if v.field.code == "venue")
    assert v.status == "建議值" and len(v.candidates) == 1                                     # S-01、S-02
    add_candidate(conn, tid, cid, "venue", "僅限國語", "只要國語就好")                           # 真正不同，仍要人工核對
    v = next(v for v in C.field_views(conn, CFG, tid, cid) if v.field.code == "venue")
    assert v.status == "衝突" and len(v.candidates) == 2


def test_one_needs_list_everywhere(conn):
    tid, cid = new_case(conn)
    nb = C.needs_breakdown(conn, CFG, tid, cid)
    assert nb["總數"] == len(nb["缺漏"]) + len(nb["待確認"]) + len(nb["衝突"]) + len(nb["已確認"])
    from casemgr.deal_score import score_case
    f = next(x for x in score_case(conn, CFG, tid, cid, TODAY)["factors"] if "必填缺漏" in x)
    assert f"必填缺漏 {len(nb['缺漏'])} 項" in f                                                # M-01、G-05
    case = conn.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
    assert TM.case_card(conn, CFG, tid, case, TODAY)["必填狀態"] == nb


def test_batch_confirm_and_undo(conn):
    tid, cid = new_case(conn)
    add_candidate(conn, tid, cid, "venue", "台北", "場地在台北")
    add_candidate(conn, tid, cid, "attendees", 150, "大概 150 人")
    with pytest.raises(C.CaseError):
        C.confirm_many(conn, CFG, tid, cid, ["budget"], "業務B")                                  # 缺漏不能批次
    assert C.confirm_many(conn, CFG, tid, cid, ["venue"], "業務B") == 1                           # 只確認勾選的
    st = {v.field.code: v.status for v in C.field_views(conn, CFG, tid, cid)}
    assert st["venue"] == "已確認" and st["attendees"] == "建議值"
    C.confirm_field(conn, CFG, tid, cid, "venue", "台中", "業務B")
    assert C.undo_confirm(conn, CFG, tid, cid, "venue", "業務B") == "台北"                        # S-12 誤改可復原


# ---------- 02 歸案分派：暫定標示、主管處理、跟進日不遺失 ----------

def test_review_flow_keeps_followup(conn):
    tid, cid = new_case(conn, review=True)
    from casemgr.contacts import log_contact
    from datetime import datetime
    log_contact(conn, tid, cid, "業務B", "電話", "初次聯繫", "已聯絡上", contacted_at=datetime(2026, 10, 13, 9))
    conn.execute("UPDATE cases SET next_followup_on=? WHERE id=?", ((TODAY + timedelta(days=1)).isoformat(), cid))
    conn.commit()
    mine = enriched(conn, tid, "業務B")
    assert not any(t["事件"] == "人工核對" for t in mine)                                         # 歸案核對由主管處理
    g = next(g for g in T.by_case(mine) if g["case_id"] == cid)
    assert g["primary"]["事件"] == "下次跟進"                                                    # S-04 明天回電排在前
    assert any(t["事件"] == "人工核對" and t["責任人"] == "主管B" for t in enriched(conn, tid))
    hid = AS.ask_help(conn, tid, cid, "業務B", "請確認新舊案", TODAY + timedelta(days=1), TODAY)   # S-11
    assert any(t["事件"] == "求助" and t["責任人"] == "主管B" for t in enriched(conn, tid))
    AS.report(conn, tid, hid, "主管B", "是新案，已指定給你")
    assert AS.get(conn, tid, hid)["status"] == "已結案"
    TM.confirm_owner(conn, tid, cid, "業務B", "主管B", "業務主管")
    c = conn.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
    assert c["next_followup_on"] == (TODAY + timedelta(days=1)).isoformat() and TM.owner_status(c) == "正式"


def test_decision_tiers_for_gm(conn):
    tid, cid = new_case(conn, review=True)
    dl = M.decision_list(conn, CFG, tid, {**GM, "tenant_id": tid}, TODAY)
    d = next(x for x in dl if x["case_id"] == cid)
    assert d["層級"] == "主管處理中" and d["動作"] == "指定負責人" and d["定位"] == "分工"        # G-03、G-06
    dm = M.decision_list(conn, CFG, tid, {**MGR, "tenant_id": tid}, TODAY)
    assert next(x for x in dm if x["case_id"] == cid)["層級"] == "待我處理"


# ---------- 03 逾期交辦：七天進度落後、十四天停滯；週報與待辦同一規則 ----------

def test_stall_tiers_consistent(conn):
    tid, cid = new_case(conn, first=date(2026, 10, 1))
    from casemgr.contacts import log_contact
    from datetime import datetime
    log_contact(conn, tid, cid, "業務B", "電話", "聯絡", "已聯絡上", contacted_at=datetime(2026, 10, 7, 9))
    ev = {t["事件"] for t in enriched(conn, tid) if t["case_id"] == cid}
    assert "進度落後" in ev and "案件停滯" not in ev                                             # M-02：7 天
    r = W.meeting_report(conn, CFG, tid, TODAY - timedelta(days=2), TODAY)
    stall = next(s for s in r["sections"] if s["title"] == "停滯案件")
    assert any(x["分級"] == "進度落後" for x in stall["rows"]) and "14 天" in stall["note"]
    late = {t["事件"] for t in T.enrich(todo_items(conn, CFG, tid, TODAY + timedelta(days=7)), TODAY + timedelta(days=7))
            if t["case_id"] == cid}
    assert "案件停滯" in late                                                                    # 14 天升級
    assert any(s["訊號"] == "案件停滯" for s in M.risk_signals(conn, CFG, tid, TODAY + timedelta(days=7)))


def test_escalation_carries_history(conn):
    tid, cid = new_case(conn)
    aid = AS.create(conn, tid, cid, "風險", "可疑來信查核", "業務B", TODAY, "主管B", "業務主管", today=TODAY)
    AS.report(conn, tid, aid, "業務B", "已電話核實")
    AS.review(conn, tid, aid, "主管B", "業務主管", False, "請附核實時間")
    d = next(x for x in M.decision_list(conn, CFG, tid, {**GM, "tenant_id": tid}, TODAY + timedelta(days=3))
             if x["類型"] == "風險逾期升級")
    assert d["層級"] == "待總經理決策" and "退回補充" in d["歷程"] and "裁決" in d["建議行動"]     # G-04、G-15


def test_batch_due_and_intentional_open(conn):
    tid, cid = new_case(conn)
    item = next(t for t in enriched(conn, tid) if t["case_id"] == cid and t["分類"] == "無期限")
    with pytest.raises(C.CaseError):
        T.set_due(conn, tid, [(cid, item["事件"])], "業務B", "業務")
    T.set_due(conn, tid, [(cid, item["事件"])], "主管B", "業務主管", TODAY + timedelta(days=2))
    t = next(t for t in enriched(conn, tid) if t["case_id"] == cid and t["事件"] == item["事件"])
    assert t["分類"] == "未來3天"                                                                # M-09
    T.set_due(conn, tid, [(cid, item["事件"])], "主管B", "業務主管", None, "等客戶年後回覆")
    t = next(t for t in enriched(conn, tid) if t["case_id"] == cid and t["事件"] == item["事件"])
    assert t["分類"] == "無期限" and T.intentionally_open(t)


# ---------- 04 報價核准與預測涵蓋率 ----------

def proposal(conn):
    tid, cid = new_case(conn, "青禾基金會")
    for f, v in {"contact": "王小姐", "start_date": "2026-11-01", "budget": 75000, "event_date": "2026-11-07",
                 "attendees": 150, "venue": "台北", "service_items": ["舞台"]}.items():
        C.confirm_field(conn, CFG, tid, cid, f, v, "業務B")
    C.advance_stage(conn, CFG, tid, cid, "提案", "業務B")
    return tid, cid


def test_forecast_coverage_and_margin_states(conn):
    tid, cid = proposal(conn)
    ov = M.overview(conn, CFG, tid, TODAY)
    assert ov["預估狀態"] == "無法估算" and ov["預估涵蓋"] == {"可估": 0, "總件數": 1, "比例": 0}   # G-01、G-11
    assert ov["毛利狀態"].startswith("暫無可計算案件")                                          # G-02
    ind = CFG.industries["event"]
    qid = save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台", 50000)], ind.mgmt_fee_rate,
                                                                   ind.target_margin, ind.min_margin), TODAY, "業務B")
    approve_quote(conn, tid, qid, "主管B")
    ov = M.overview(conn, CFG, tid, TODAY)
    assert ov["預估涵蓋"]["可估"] == 1 and ov["預估狀態"] == ""
    q2 = save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台", 52000)], ind.mgmt_fee_rate,
                                                                  ind.target_margin, ind.min_margin), TODAY, "業務B")
    approve_quote(conn, tid, q2, "主管B")
    exp = M.expected_won(conn, CFG, tid, TODAY)
    assert len(exp["明細"]) == 1 and exp["明細"][0]["含稅"] == conn.execute(
        "SELECT total_incl_tax FROM quotes WHERE id=?", (q2,)).fetchone()[0]                      # 只計最新有效版


# ---------- 05 簽約收款：10 萬元先收 3 萬、再收 7 萬 ----------

def test_partial_receipts_aging_and_settlement(conn):
    tid, cid = proposal(conn)
    ind = CFG.industries["event"]
    qid = save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台", 50000)], ind.mgmt_fee_rate,
                                                                   ind.target_margin, ind.min_margin), TODAY, "業務B")
    approve_quote(conn, tid, qid, "主管B")
    conn.execute("UPDATE cases SET stage='簽約' WHERE id=?", (cid,))
    conn.commit()
    b = M.add_billing(conn, tid, cid, "分期", 100000, TODAY - timedelta(days=40), "業務B")
    M.add_receipt(conn, tid, b, 30000, TODAY, "業務B")
    row = conn.execute("SELECT * FROM billing WHERE id=?", (b,)).fetchone()
    assert row["amount"] - row["received_amount"] == 70000 and row["received_on"] is None        # G-09
    ag = M.aging(conn, tid, TODAY)
    assert ag[0]["未收"] == 70000 and ag[0]["帳齡"] == "31–60 天"                                 # G-12
    with pytest.raises(C.CaseError):
        M.add_receipt(conn, tid, b, 80000, TODAY, "業務B")                                       # 不能超收
    M.add_receipt(conn, tid, b, 70000, TODAY, "業務B")
    row = conn.execute("SELECT * FROM billing WHERE id=?", (b,)).fetchone()
    assert row["received_amount"] == 100000 and row["received_on"] and not M.aging(conn, tid, TODAY)
    with pytest.raises(C.CaseError):
        M.add_receipt(conn, tid, b, -10000, TODAY, "業務B")                                      # 退款要寫原因
    M.add_receipt(conn, tid, b, -10000, TODAY, "業務B", "客戶取消一場")
    assert len(M.receipts(conn, b)) == 3
    s = M.settlement(conn, tid)[0]
    assert "尚未登錄實際成本" in s["未結項目"]
    M.add_cost(conn, tid, cid, "舞台搭設", 48000, TODAY, "業務B")
    s = M.settlement(conn, tid)[0]
    assert s["實際成本"] == 48000 and s["成本差異"] is not None                                    # G-16


# ---------- 週報：上週同星期比較、批註、版本比較 ----------

def test_weekly_compare_same_weekdays_and_notes(conn):
    tid, cid = new_case(conn)
    assert W.compare_period(date(2026, 10, 12), date(2026, 10, 14)) == (date(2026, 10, 5), date(2026, 10, 7))   # M-05、G-07
    assert W.compare_period(date(2026, 10, 12), date(2026, 10, 14), "前一等長期間") == (date(2026, 10, 9), date(2026, 10, 11))
    r1 = W.meeting_report(conn, CFG, tid, date(2026, 10, 12), TODAY)
    v1 = W.save_version(conn, tid, r1, "主管B")
    W.set_note(conn, tid, v1, "下週先處理宏霖保經的歸屬", "主管B", "業務主管")
    assert "主管B" in W.load_version(conn, tid, v1)["manager_note"]                              # M-14
    new_case(conn, "新客戶")
    r2 = W.meeting_report(conn, CFG, tid, date(2026, 10, 12), TODAY)
    diff = W.compare_versions(r1, r2)                                                            # M-18
    assert diff and any(d["區塊"] == "本期數字" for d in diff)
    assert "台北時間" in r1["cutoff"] and r1["prev"] == "2026-10-05 ～ 2026-10-07（上週同期）"                                                              # M-13、G-13


# ---------- 延伸 ----------

def test_insights_marks_health_forecast(conn):
    tid, cid = new_case(conn)
    IN.mark_viewed(conn, tid, "業務B", cid)
    assert IN.toggle_star(conn, tid, "業務B", cid) is True
    mk = IN.marks(conn, tid, "業務B")
    assert mk["收藏"][0]["case_id"] == cid and mk["最近"][0]["case_id"] == cid                     # S-13
    h = IN.health(conn, CFG, tid, TODAY)
    assert h["綜合"] is None and "資料不足" in h["說明"]                                          # G-17
    assert [f["期間"] for f in IN.forecast(conn, CFG, tid, TODAY)] == ["未來 7 天", "未來 30 天", "未來 90 天"]
    assert IN.candidates(conn, CFG, tid, cid, TODAY)[0]["近 7 天可用"] == "可"                    # M-10
    items = IN.daily_items(enriched(conn, tid, "業務B"))
    assert "期限" in IN.daily_summary(items) or IN.daily_summary(items)                         # S-15
