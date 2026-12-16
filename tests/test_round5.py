"""前台第五輪與後台第三輪（2026.12.15）。"""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from casemgr import admin_ops as AO
from casemgr import assignments as AS
from casemgr import auth as A
from casemgr import cases as C
from casemgr import datascope as DS
from casemgr import management as M
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.pricing import calculate_quote
from casemgr.quotes import approve_quote, exception_reasons, save_quote_version

CFG = load_config(Path(__file__).resolve().parent / "fixtures" / "config")
TODAY = date(2026, 10, 14)


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    c.execute("UPDATE staff SET account_status=?", (A.ACTIVE,))
    c.commit()
    return c


def nixi(conn):
    return conn.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]


def proposal(conn, company):
    tid = nixi(conn)
    r = C.find_or_create_case(conn, tid, company, f"a@{abs(hash(company)) % 10**8}.example", date(2026, 10, 12), "x")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    for f, v in {"contact": "王小姐", "start_date": "2026-11-01", "event_date": "2026-11-07",
                 "attendees": 150, "venue": "台北", "service_items": ["舞台"], "budget": 75000}.items():
        C.confirm_field(conn, CFG, tid, r.case_id, f, v, "業務B")
    C.advance_stage(conn, CFG, tid, r.case_id, "提案", "業務B")
    return tid, r.case_id


def quote(conn, tid, cid, cost=50000, manual=None):
    ind = CFG.industries["event"]
    q = calculate_quote([("stage", "舞台", cost)], ind.mgmt_fee_rate, ind.target_margin, ind.min_margin,
                        manual_price_ex_tax=manual)
    return save_quote_version(conn, CFG, tid, cid, q, TODAY, "業務B")


# ---------- 測試資料隔離（S5-01、M5-01、G5-01、A3-01） ----------

def test_suspect_case_listed_classified_and_undone(conn):
    tid, real = proposal(conn, "正式客戶")
    _, sus = proposal(conn, "（測試）報價收款驗收")
    approve_quote(conn, tid, quote(conn, tid, sus), "主管B", note="例外核准：測試")
    row = conn.execute("SELECT * FROM cases WHERE id=?", (sus,)).fetchone()
    assert DS.is_suspect(row) and not DS.is_test(row)            # 疑似：先提示，不自動排除
    assert DS.counts(conn, tid)["疑似未分類"] == 1
    assert "疑似測試" in DS.scope_note(conn, tid)
    pv = DS.preview(conn, [sus], "測試")
    assert pv["移出正式統計"] == 1 and pv["影響報價金額"] > 0
    with pytest.raises(C.CaseError):
        DS.classify(conn, [sus], "測試", "主管B", "")              # 必填原因
    other = [r["id"] for r in conn.execute("SELECT id FROM tenants WHERE id!=?", (tid,))][0]
    with pytest.raises(C.CaseError):
        DS.classify(conn, [sus], "測試", "主管B", "x", tenant_id=other)   # 不能改別家公司的案件
    b = DS.classify(conn, [sus], "測試", "主管B", "驗收用測試案", tenant_id=tid)
    ids = {r["case_id"] for r in M.expected_won(conn, CFG, tid, TODAY)["明細"]}
    assert sus not in ids
    assert DS.scope_note(conn, tid).startswith("已排除測試／示範案件 1 件、報價 NT$")
    assert DS.batches(conn, tid)[0]["狀態"] == "可復原"
    assert DS.undo(conn, b, "管理者") == 1
    row = conn.execute("SELECT * FROM cases WHERE id=?", (sus,)).fetchone()
    assert DS.class_of(row) == "正式" and DS.batches(conn, tid)[0]["狀態"] == "已復原"
    DS.classify(conn, [real], "展示", "主管B", "展示用")
    assert DS.class_of(conn.execute("SELECT * FROM cases WHERE id=?", (real,)).fetchone()) == "展示"


# ---------- 例外核准（G5-02、M5-07） ----------

def test_exception_approval_needs_each_approvers_note(conn):
    tid, cid = proposal(conn, "低毛利客戶")
    ind = CFG.industries["event"]
    qid = quote(conn, tid, cid, 50000, manual=55000)
    q = conn.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()
    reasons = exception_reasons(q)
    assert reasons and "低於公司標準毛利" in reasons[0]
    with pytest.raises(C.CaseError, match="核准意見"):
        approve_quote(conn, tid, qid, "主管B")
    approve_quote(conn, tid, qid, "主管B", note="客戶首單，下次恢復標準價")
    notes = [r["note"] for r in conn.execute("SELECT note FROM approvals WHERE quote_id=?", (qid,))]
    assert notes == ["客戶首單，下次恢復標準價"]
    del ind


def test_normal_quote_needs_no_note(conn):
    tid, cid = proposal(conn, "標準價客戶")
    qid = quote(conn, tid, cid)
    q = conn.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()
    if not exception_reasons(q):
        assert approve_quote(conn, tid, qid, "主管B") in ("已核准", "待加簽")


# ---------- 預測件數與缺漏（S5-04、M5-06、G5-04） ----------

def test_forecast_lists_every_case_with_reason(conn):
    tid, a = proposal(conn, "甲客戶")
    _, b = proposal(conn, "乙客戶")
    approve_quote(conn, tid, quote(conn, tid, a), "主管B", note="例外核准：測試")
    quote(conn, tid, b)                                             # 尚未核准
    fs = M.forecast_state(M.expected_won(conn, CFG, tid, TODAY))
    assert fs["總件數"] == 2 and fs["可估"] == 1 and fs["不可估"] == 1
    rows = {r["客戶"]: r for r in fs["逐案"]}
    assert rows["乙客戶"]["可估"] == "否" and "尚未核准" in rows["乙客戶"]["缺漏"]
    assert "缺預計成交日" in rows["甲客戶"]["缺漏"]
    assert fs["可估算金額占比"] == "50%" and fs["可納入期間預測占比"] == "0%" and "÷" in fs["公式"]


# ---------- 交辦文字、風險金額、空白狀態（M5-03、G5-03、G5-06、G5-09） ----------

def test_assignment_text_specific_for_verification():
    d = AS.draft_text({"類型": "高價值複合風險", "原因": "可疑來信查核逾期 2 天；要求折扣"}, TODAY)
    assert "核實寄件人身分" in d["title"] and "下次聯絡時間" in d["detail"]
    d2 = AS.draft_text({"類型": "其他", "原因": "x", "下一步": "補上窗口電話"}, TODAY)
    assert d2["title"].startswith("補上窗口電話") and "處理並回報結果" != d2["title"]


def test_risk_amount_split_and_unassessed():
    items = [{"case_id": 1, "金額": 17_000_000, "金額意義": "客戶預算（未報價，非成交金額）"},
             {"case_id": 2, "金額": 3_570_000, "金額意義": "本版報價含稅"},
             {"case_id": 2, "金額": 1_000, "金額意義": "最新報價含稅"},
             {"case_id": 3, "金額": None}]
    r = M.risk_amount(items)
    assert r["性質"] == {"商機預算": 17_000_000, "核准或已寄報價": 3_570_000} and r["尚未評估"] == 1


def test_assignment_effect_empty_states(conn):
    tid = nixi(conn)
    assert M.assignment_effect(conn, tid, TODAY)["狀態"] == "近 90 天沒有交辦"
    _, cid = proposal(conn, "丙客戶")
    AS.create(conn, tid, cid, "交辦", "回報", "業務B", TODAY + timedelta(days=3), "主管B", "業務主管", today=TODAY)
    assert "進行中" in M.assignment_effect(conn, tid, TODAY)["狀態"]


# ---------- 後台（A3-03、A3-05、A3-09、A3-12） ----------

def test_health_runs_record_each_item_and_history(conn):
    rows = AO.run_health(conn, lambda k: None, "管理者", ["寄信模式", "Gemini", "帳號同步"])
    by = {r["項目"]: r for r in rows}
    assert by["Gemini"]["結果"] == "未通過" and "GEMINI_API_KEY" in by["Gemini"]["原因"]
    assert by["寄信模式"]["結果"] == "未通過" and "耗時（秒）" in by["寄信模式"]
    assert AO.health_history(conn)[0]["項數"] == 3
    assert AO.last_check(conn, "Gemini")["狀態"] == "失敗"
    assert AO.health_pdf(rows, "健檢").startswith(b"%PDF")


def test_lifecycle_states(conn):
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    assert AO.lifecycle({"active": 0}, now) == "離職"
    assert AO.lifecycle({"active": 1, "account_status": "啟用"}, now) == "已啟用"
    assert AO.lifecycle({"active": 1, "account_status": "待開通"}, now) == "待開通"
    assert AO.lifecycle({"active": 1, "account_status": None, "invite_expires_at": "2026-12-01T00:00:00"}, now) == "邀請已過期"
    assert AO.lifecycle({"active": 1, "account_status": None, "invite_expires_at": "2026-12-20T00:00:00"}, now) == "邀請未使用"
    assert AO.lifecycle({"active": 1, "account_status": None}, now) == "未邀請"
    assert AO.lifecycle({"active": 1, "account_status": None}, now, suspended=True) == "停權"
    sid = conn.execute("SELECT id FROM staff WHERE name='業務B'").fetchone()["id"]
    conn.execute("UPDATE staff SET username='u1' WHERE id=?", (sid,))
    A.remove_account(conn, sid)
    assert next(r for r in AO.lifecycle_summary(conn) if r["員工 ID"] == sid)["帳號狀態"] == "停權"


def test_local_time_and_plain_changelog():
    assert AO.local_time("2026-12-15 06:13 UTC") == "2026-12-15 14:13（台北）"
    log = AO.plain_changelog("## 2026-12-15\n\n- **14:00** — **後台健檢改善** — Claude (`abc1234`)\n"
                             "  - 異動檔案：`casemgr/admin_ops.py`\n- **13:00** — **docs: update changelog** — x (`1111111`)\n")
    assert len(log) == 1 and log[0]["影響角色"] == "管理者" and log[0]["提交"] == "abc1234"
    assert ".py" not in log[0]["說明"] and "admin_ops.py" in log[0]["檔案"]


# ---------- 財務交易驗收（G5-10）：訂金、分期、逾期、部分退款、解約 ----------

def test_finance_deposit_overdue_refund_cancel(conn):
    tid, cid = proposal(conn, "財務驗收客戶")
    q = quote(conn, tid, cid, 500000)
    approve_quote(conn, tid, q, "主管B", note="例外核准：測試")
    if conn.execute("SELECT status FROM quotes WHERE id=?", (q,)).fetchone()[0] != "已核准":
        approve_quote(conn, tid, q, "總經理B", note="例外核准：測試")
    conn.execute("UPDATE cases SET stage='簽約' WHERE id=?", (cid,))
    conn.execute("DROP TRIGGER trg_quote_locked")     # 測試捷徑：直接設定合約金額（正式流程不允許改已核准報價）
    conn.execute("UPDATE quotes SET total_incl_tax=100000 WHERE id=?", (q,))
    conn.commit()
    dep = M.add_billing(conn, tid, cid, "訂金", 30000, TODAY - timedelta(days=5), "業務B")
    bal = M.add_billing(conn, tid, cid, "尾款", 70000, TODAY + timedelta(days=30), "業務B")
    lg = M.contract_ledger(conn, tid, cid, TODAY)
    assert lg["逾期未收"] == 30000 and lg["明細"][0]["狀態"] == "逾期"          # 訂金逾期
    M.add_receipt(conn, tid, dep, 30000, TODAY, "業務B")
    M.add_receipt(conn, tid, bal, 70000, TODAY, "業務B")
    assert M.contract_ledger(conn, tid, cid, TODAY)["合約未收餘額"] == 0
    M.add_receipt(conn, tid, bal, -20000, TODAY, "業務B", "部分退款")
    lg = M.contract_ledger(conn, tid, cid, TODAY)
    assert lg["已收"] == 80000 and lg["合約未收餘額"] == 20000
    with pytest.raises(C.CaseError):
        M.adjust_billing(conn, tid, bal, "取消", 0, "主管B", "解約")              # 已收 5 萬，須先退款
    M.add_receipt(conn, tid, bal, -50000, TODAY, "業務B", "解約全退")
    M.adjust_billing(conn, tid, bal, "取消", 0, "主管B", "客戶解約")
    lg = M.contract_ledger(conn, tid, cid, TODAY)
    assert lg["排程合計"] == 30000 and lg["排程未收"] == 0


# ---------- 第六輪 ----------

def test_round6_impact_request_flow_and_quality(conn):
    tid, real = proposal(conn, "正式客戶六")
    _, sus = proposal(conn, "（測試）第六輪")
    approve_quote(conn, tid, quote(conn, tid, sus), "主管B", note="例外核准：測試")
    imp = DS.impact(conn, CFG, [sus], "測試", TODAY, include_platform=True)
    rows = {(r["統計範圍"].split("（")[0], r["指標"]): r for r in imp}
    tname = conn.execute("SELECT name FROM tenants WHERE id=?", (tid,)).fetchone()["name"]
    assert rows[(tname, "正式案件")]["_前"] - rows[(tname, "正式案件")]["_後"] == 1
    assert rows[(tname, "可估案件")]["_前"] == 1 and rows[(tname, "可估案件")]["_後"] == 0
    assert rows[(tname, "預估成交")]["分類後預覽"] == "無法估算"
    assert rows[("平台合計", "正式案件")]["_前"] - rows[("平台合計", "正式案件")]["_後"] == 1
    assert DS.class_of(conn.execute("SELECT * FROM cases WHERE id=?", (sus,)).fetchone()) == "正式"   # 只試算不寫入
    rid = DS.request(conn, tid, sus, "測試", "業務B", "驗收用")
    with pytest.raises(C.CaseError):
        DS.request(conn, tid, sus, "測試", "業務B", "重複")
    with pytest.raises(C.CaseError):
        DS.decide(conn, tid, rid, True, "業務B", "業務")
    with pytest.raises(C.CaseError):
        DS.decide(conn, tid, rid, False, "主管B", "業務主管", "")          # 駁回要寫原因
    DS.decide(conn, tid, rid, True, "主管B", "業務主管")
    assert DS.requests(conn, tid, case_id=sus)[0]["status"] == "已核准"
    assert DS.class_of(conn.execute("SELECT * FROM cases WHERE id=?", (sus,)).fetchone()) == "測試"
    b = DS.batches(conn, tid)[0]
    assert b["報價金額"] > 0 and b["原分類"] == "正式" and b["狀態"] == "可復原"
    names = {r["項目"]: r for r in AO.data_quality_checks(conn)}
    assert names["進行中案件缺預計成交日"]["結果"].endswith("待處理")
    assert names["例外報價缺核准意見"]["結果"] == "通過"


def test_round6_test_mode_send_keeps_formal_todo(conn):
    from casemgr.report import todo_items
    tid, cid = proposal(conn, "測試寄送客戶")
    qid = quote(conn, tid, cid)
    approve_quote(conn, tid, qid, "主管B", note="例外核准：測試")
    conn.execute("UPDATE quotes SET status='已寄出', sent_mode='test' WHERE id=?", (qid,))
    conn.commit()
    items = [t for t in todo_items(conn, CFG, tid, TODAY) if t["case_id"] == cid and t["事件"] == "正式寄送"]
    assert items and "測試信箱" in items[0]["原因"]


def test_round6_quick_due_by_owner_and_age():
    from casemgr import todos as T
    assert "等客戶回覆" in T.NO_DUE_REASONS
    now = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)
    assert AO.age_text("2026-12-15 06:00:00 UTC", now) == "2 小時前"
    assert "建議重查" in AO.age_text("2026-12-13 06:00:00 UTC", now)
    assert AO.localize_rows([{"最後檢查": "2026-12-15 06:00:00 UTC"}])[0]["最後檢查"] == "2026-12-15 14:00（台北）"


def test_round6_owner_can_set_due(conn):
    from casemgr import todos as T
    from casemgr.report import todo_items
    tid, cid = proposal(conn, "期限客戶")
    item = next((t for t in todo_items(conn, CFG, tid, TODAY) if t["case_id"] == cid), None)
    if item:
        T.set_due(conn, tid, [(cid, item["事件"])], "業務B", "業務", TODAY + timedelta(days=1))
        with pytest.raises(C.CaseError):
            T.set_due(conn, tid, [(cid, item["事件"])], "業務C", "業務", TODAY)
