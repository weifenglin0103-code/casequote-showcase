"""前台第四輪試用（2026.12.15）第三批：業務端流程狀態、中文狀態與單位、聯絡時間、寄送檢查、合約期間、版本摘要。"""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from casemgr import cases as C
from casemgr import contacts as CT
from casemgr import management as M
from casemgr import performance as P
from casemgr import quote_tools as QT
from casemgr.display import money, value_text
from casemgr.flow import flow_state
from casemgr.pricing import budget_for_contract, budget_gap
from casemgr.quotes import send_checklist
from casemgr.todo_ui import due_text
from casemgr.todos import enrich
from test_round4 import CFG, TODAY, approve_all, conn, nixi, proposal, quote  # noqa: F401


def case(conn, cid):
    return conn.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()


# ---------- S4-02 階段、下一步、主按鈕共用判斷 ----------

def test_flow_state_follows_stage_and_quote(conn):
    tid = nixi(conn)
    r = C.find_or_create_case(conn, tid, "流程客戶", "f@flow.example", date(2026, 10, 12), "x")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    fl = flow_state(conn, CFG, tid, case(conn, r.case_id))
    assert fl["處理"] == "確認需求" and fl["分頁"] == "需求" and "缺漏" in fl["下一步"]
    tid, cid = proposal(conn, "流程二")
    fl = flow_state(conn, CFG, tid, case(conn, cid))
    assert fl["處理"] == "試算報價" and fl["處理頁"] == "報價試算"
    qid = quote(conn, tid, cid)
    assert flow_state(conn, CFG, tid, case(conn, cid))["處理"] == "查看核准"
    approve_all(conn, tid, qid)
    fl = flow_state(conn, CFG, tid, case(conn, cid))
    assert fl["處理"] == "寄出報價" and "已核准" in fl["下一步"]
    conn.execute("UPDATE quotes SET status='已寄出' WHERE id=?", (qid,))
    assert flow_state(conn, CFG, tid, case(conn, cid))["處理"] == "記錄聯絡"


# ---------- S4-07、S4-08 中文狀態與單位 ----------

def test_value_text_bool_and_units():
    f = SimpleNamespace(code="need_recording", label="錄音", unit="")
    assert value_text(True, f) == "需要" and value_text("False", f) == "不需要"
    assert value_text(True) == "是"
    b = SimpleNamespace(code="budget", label="預算（未稅）", unit="元")
    assert value_text(100000, b) == "NT$ 100,000（未稅）"
    n = SimpleNamespace(code="attendees", label="人數", unit="人")
    assert value_text(150, n) == "150 人"
    assert money(1200000, "未稅", "年") == "NT$ 1,200,000（未稅／年）"
    assert money(None) == "未提供"


# ---------- S4-09、S4-15 聯絡時間取實際互動、補登分開 ----------

def test_last_contact_uses_actual_interaction_and_flags_backfill(conn):
    tid, cid = proposal(conn, "聯絡客戶")
    CT.log_contact(conn, tid, cid, "業務B", "電話", "確認場地", "已聯絡上", contacted_at=datetime(2026, 10, 1, 10, 0))
    li = CT.last_contact_info(conn, cid)
    assert li["時間"].startswith("2026-10-01") and li["來源"].startswith("聯絡紀錄") and li["補登"]   # 今天才補登
    conn.execute("INSERT INTO sources (tenant_id, case_id, kind, received_on, fingerprint, created_at) VALUES"
                 " (?,?,?,?,?,?)", (tid, cid, "客戶來信", "2026-10-05", "fp-x", "2026-10-05 09:00:00"))
    conn.commit()
    li = CT.last_contact_info(conn, cid)
    assert li["來源"] == "客戶來信" and not li["補登"] and CT.last_contact(conn, cid) == "2026-10-05"
    with pytest.raises(C.CaseError):
        CT.log_contact(conn, tid, cid, "業務B", "電話", "未來", "已聯絡上", contacted_at=datetime.now() + timedelta(days=3))
    tl = CT.timeline(conn, cid)
    assert any("補登" in r["類型"] and r["記錄時間"] for r in tl)


# ---------- S4-10 待辦時間附日期 ----------

def test_due_text_shows_date_and_days_left():
    t = enrich([{"案號": "X", "客戶": "Y", "責任人": "B", "事件": "下次跟進", "期限": "2026-10-16", "狀態": "已排定",
                 "原因": "", "下一步": "", "case_id": 1}], TODAY)[0]
    assert due_text(t) == "2026-10-16（剩 2 天）"
    t2 = enrich([{**t, "期限": "2026-10-14"}], TODAY)[0]
    assert due_text(t2) == "2026-10-14（今天）"
    t3 = enrich([{**t, "期限": "2026-10-10", "狀態": "已逾期"}], TODAY)[0]
    assert "逾期 4 天" in due_text(t3)


# ---------- S4-11、S4-12 寄送檢查與郵件模式 ----------

def test_send_checklist(conn):
    tid, cid = proposal(conn, "寄送客戶")
    qid = quote(conn, tid, cid)
    chk = send_checklist(conn, CFG, tid, qid, TODAY, "dryrun")
    assert not chk["可寄送"] and next(r for r in chk["項目"] if r["檢查"] == "核准")["結果"] == "✗"
    approve_all(conn, tid, qid)
    chk = send_checklist(conn, CFG, tid, qid, TODAY, "dryrun")
    assert chk["可寄送"] and "不會寄出" in chk["寄送方式"] and not chk["真實寄出"]
    assert {r["檢查"] for r in chk["項目"]} >= {"客戶", "收件信箱", "報價版本", "核准", "效期", "總額", "附件", "寄信模式"}
    late = send_checklist(conn, CFG, tid, qid, TODAY + timedelta(days=400), "test", "t@x.example")
    assert not late["可寄送"] and "t@x.example" in late["寄送方式"]
    assert send_checklist(conn, CFG, tid, qid, TODAY, "live")["真實寄出"]


# ---------- S4-13 合約期間換算 ----------

def test_monthly_budget_converted_to_contract_total():
    assert budget_for_contract(100_000, "每月", 34)[0] == 3_400_000
    assert budget_for_contract(1_200_000, "每年", 6)[0] == 600_000
    g = budget_gap(100_000, 3_400_000, "每月", 34)
    assert g["倍數"] == 1 and not g["需核對"] and "合約總額" in g["提示"]
    g = budget_gap(100_000, 3_400_000, "每月", None)
    assert g["需核對"] and "合約月數未知" in g["提示"]


# ---------- S4-17 版本差異摘要、S4-05 成交卡片與明細一致 ----------

def test_version_summary_and_forecast_consistency(conn):
    tid, cid = proposal(conn, "版本客戶")
    q1 = quote(conn, tid, cid, 50000)
    q2 = quote(conn, tid, cid, 40000)
    s = QT.diff(conn, tid, q1, q2)["摘要"]
    assert s.startswith("v1 → v2") and "變動 1 項" in s and "含稅總額" in s
    approve_all(conn, tid, q2)
    exp = M.expected_won(conn, CFG, tid, TODAY, "業務B")
    per = P.personal(conn, CFG, tid, "業務B", TODAY)
    assert len(exp["明細"]) == len(per["明細"]["進行中"])
    assert exp["合計"] == per["預估成交金額"] == sum(r["預估"] for r in exp["明細"])
