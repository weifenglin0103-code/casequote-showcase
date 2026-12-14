"""業務端改善建議（2026.12.14 試用）的驗收情境。"""
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from casemgr import cases as C
from casemgr import contacts as K
from casemgr import dashboards as D
from casemgr import quote_tools as QT
from casemgr import todos as T
from casemgr import workdate as W
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.pricing import calculate_quote
from casemgr.quotes import approve_quote, save_quote_version
from casemgr.report import todo_items

CFG = load_config(Path(__file__).resolve().parent / "fixtures" / "config")
TODAY = date(2026, 10, 14)
ME = {"role": "業務", "name": "業務B"}


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def tid_of(conn):
    return conn.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]


def ready_case(conn, company="青禾基金會", stage="提案"):
    tid = tid_of(conn)
    r = C.find_or_create_case(conn, tid, company, f"a@{company.encode().hex()[:8]}.example", date(2026, 10, 1), "x")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    for f, v in {"contact": "王小姐", "start_date": "2026-11-01", "budget": 75000, "event_date": "2026-11-07",
                 "attendees": 150, "venue": "台北", "service_items": ["舞台"]}.items():
        C.confirm_field(conn, CFG, tid, r.case_id, f, v, "業務B")
    if stage == "提案":
        C.advance_stage(conn, CFG, tid, r.case_id, "提案", "業務B")
    K.log_contact(conn, tid, r.case_id, "業務B", "電話", "初次聯繫", "已聯絡上", contacted_at=datetime(2026, 10, 13, 9))
    return tid, r.case_id


def mine(conn, tid):
    return T.enrich([t for t in todo_items(conn, CFG, tid, TODAY) if t["責任人"] == "業務B"], TODAY)


# ---------- P0 期限：昨天、今天、明天、未設期限各一筆，各頁筆數與分類一致 ----------

def test_buckets_consistent_across_pages(conn):
    tid = tid_of(conn)
    ids = [ready_case(conn, n)[1] for n in ("甲公司", "乙公司", "丙公司")]
    for cid, d in zip(ids, (TODAY - timedelta(days=1), TODAY, TODAY + timedelta(days=1))):
        conn.execute("UPDATE cases SET next_followup_on=?, next_followup_note='電話' WHERE id=?", (d.isoformat(), cid))
    tid, nodate = ready_case(conn, "丁公司", stage="可行性評估")
    conn.execute("DELETE FROM requirements WHERE case_id=? AND field='venue'", (nodate,))
    conn.commit()
    ts = mine(conn, tid)
    s = T.summary(ts)
    assert (s["逾期"], s["今日"], s["未來3天"]) == (1, 1, 1)
    assert s["無期限"] >= 1 and any(t["事件"] == "需求待確認" and t["分類"] == "無期限" for t in ts)
    k = D.kpis(conn, CFG, tid, TODAY, "業務B")
    assert k["今日與逾期"] == 2 == s["今日與逾期"]                   # 工作台與待辦頁一致
    notes = {n["label"]: n["count"] for n in D.notifications(conn, CFG, tid, ME, TODAY)}
    assert notes["逾期"] == 1 and notes["今天到期"] == 1              # 側邊通知一致
    cards = [c for col in D.board(conn, CFG, tid, TODAY, "業務B").values() for c in col]
    assert sum(c["待辦"] for c in cards) == sum(1 for t in ts if t["分類"] != T.WAITING)   # 看板一致
    ev = D.calendar_events(conn, CFG, tid, TODAY, TODAY - timedelta(days=7), TODAY + timedelta(days=7), "業務B")
    assert sorted(e["日期"] for e in ev if e["事件"] == "下次跟進") == \
        [TODAY - timedelta(days=1), TODAY, TODAY + timedelta(days=1)]   # 行事曆一致
    card = next(c for c in cards if c["id"] == nodate)
    assert card["primary"]["事件"] == "需求待確認" and card["primary"]["原因"].startswith("缺少")


def test_waiting_not_double_counted(conn):
    tid, cid = ready_case(conn)
    C.record_followup(conn, CFG, tid, cid, TODAY, "業務B")             # 剛寄補件信，等待回覆
    ts = mine(conn, tid)
    w = [t for t in ts if t["分類"] == T.WAITING]
    assert w and all(t["分類"] == T.WAITING for t in w)
    s = T.summary(ts)
    assert s[T.WAITING] == len(w)
    assert sum(s[b] for b in T.BUCKETS) == len(ts) - len(w)


def test_work_date_modes(conn):
    from casemgr import app_settings as AS
    if CFG.common.base_date:
        assert W.is_demo(conn, CFG) and W.work_today(conn, CFG) == CFG.common.base_date
    W.set_mode(conn, "live", "admin")
    assert W.mode(conn, CFG) == "live" and W.work_today(conn, CFG) == W.real_today()
    with pytest.raises(C.CaseError):
        W.set_mode(conn, "x", "admin")
    assert AS.get(conn, "date_mode") == "live"


# ---------- 從待辦處理：需求待確認先於報價過期，處理一項後另一項保留 ----------

def test_needs_before_expired_quote(conn):
    tid, cid = ready_case(conn)
    q = calculate_quote([("stage", "舞台搭設", 50550)], "0.12", "0.30", "0.18")
    qid = save_quote_version(conn, CFG, tid, cid, q, date(2026, 9, 1), "業務B")
    approve_quote(conn, tid, qid, "主管B")
    conn.execute("UPDATE quotes SET status='已寄出', sent_on='2026-09-01', replied_on='2026-09-02' WHERE id=?", (qid,))
    conn.execute("DELETE FROM requirements WHERE case_id=? AND field='venue'", (cid,))   # 客戶改需求，場地待確認
    conn.commit()
    g = next(g for g in T.by_case(mine(conn, tid)) if g["case_id"] == cid)
    events = [t["事件"] for t in g["items"]]
    assert "報價效期" in events and "需求待確認" in events
    assert g["primary"]["事件"] == "需求待確認" and g["primary"]["處理"] == "前往確認需求"
    C.confirm_field(conn, CFG, tid, cid, "venue", "台北", "業務B")       # 處理完需求
    g = next(g for g in T.by_case(mine(conn, tid)) if g["case_id"] == cid)
    assert [t["事件"] for t in g["items"]] == ["報價效期"] and g["primary"]["處理"] == "建立新版報價"


# ---------- 跟進：未接聽、改約明天下午 → 一筆紀錄、明天一件待辦、重新整理不重複 ----------

def test_contact_reschedule_no_duplicates(conn):
    tid, cid = ready_case(conn)
    conn.execute("UPDATE cases SET next_followup_on=? WHERE id=?", (TODAY.isoformat(), cid))
    conn.commit()
    assert any(t["事件"] == "下次跟進" and t["分類"] == "今日" for t in mine(conn, tid))
    tok = K.new_token()
    before = conn.execute("SELECT COUNT(*) FROM events WHERE case_id=?", (cid,)).fetchone()[0]
    for _ in range(2):                                                  # 第二次＝重新整理重送
        K.log_contact(conn, tid, cid, "業務B", "電話", "客戶未接聽", "未接聽", token=tok,
                      next_on=TODAY + timedelta(days=1), next_note="明天下午再撥", today=TODAY)
    assert len(K.list_for(conn, tid, cid)) == 2                          # 初次聯繫＋這一筆
    assert conn.execute("SELECT COUNT(*) FROM events WHERE case_id=?", (cid,)).fetchone()[0] == before + 1
    follow = [t for t in mine(conn, tid) if t["事件"] == "下次跟進" and t["case_id"] == cid]
    assert len(follow) == 1 and follow[0]["期限"] == (TODAY + timedelta(days=1)).isoformat()
    assert follow[0]["原因"] == "明天下午再撥"
    ev = [e for e in D.calendar_events(conn, CFG, tid, TODAY, TODAY, TODAY + timedelta(days=2), "業務B")
          if e["case_id"] == cid and e["事件"] == "下次跟進"]
    assert len(ev) == 1 and ev[0]["日期"] == TODAY + timedelta(days=1)  # 行事曆指向同一件事


def test_reply_stops_chasing_and_snooze(conn):
    tid, cid = ready_case(conn)
    C.record_followup(conn, CFG, tid, cid, date(2026, 10, 1), "業務B")
    assert any(t["事件"] == "補件追問" for t in mine(conn, tid))
    K.snooze(conn, tid, cid, "補件追問", TODAY + timedelta(days=2), "業務B")
    assert not any(t["事件"] == "補件追問" for t in mine(conn, tid))       # 稍後提醒
    K.log_contact(conn, tid, cid, "業務B", "LINE", "客戶回覆資料", "客戶已回覆", today=TODAY)
    assert not any(t["事件"] in ("補件追問", "等待客戶回覆") and t["case_id"] == cid for t in mine(conn, tid))


def test_contact_validation(conn):
    tid, cid = ready_case(conn)
    with pytest.raises(C.CaseError):
        K.log_contact(conn, tid, cid, "業務B", "飛鴿", "x", "已聯絡上")
    with pytest.raises(C.CaseError):
        K.log_contact(conn, tid, cid, "業務B", "電話", " ", "已聯絡上")
    with pytest.raises(C.CaseError):
        K.log_contact(conn, tid, cid, "業務B", "電話", "x", "已聯絡上", next_on=TODAY - timedelta(days=1), today=TODAY)


def test_first_contact_and_stale_rules(conn):
    tid = tid_of(conn)
    r = C.find_or_create_case(conn, tid, "新客戶", "n@new.example", date(2026, 10, 1), "x")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    ev = {t["事件"] for t in mine(conn, tid) if t["case_id"] == r.case_id}
    assert "首次聯絡" in ev and "案件停滯" not in ev          # 同一件事不重複提醒
    K.log_contact(conn, tid, r.case_id, "業務B", "電話", "已聯繫", "已聯絡上", contacted_at=datetime(2026, 10, 2, 9),
                  today=TODAY)
    ev = {t["事件"] for t in mine(conn, tid) if t["case_id"] == r.case_id}
    assert "首次聯絡" not in ev and "案件停滯" in ev            # 10/2 後 7 天沒有進度
    K.log_contact(conn, tid, r.case_id, "業務B", "電話", "補記進度", "已聯絡上", contacted_at=datetime(2026, 10, 14, 9),
                  today=TODAY)
    assert "案件停滯" not in {t["事件"] for t in mine(conn, tid) if t["case_id"] == r.case_id}


# ---------- 報價：草稿可恢復、退回定位、版本比較、客戶確認推進到簽約 ----------

def test_quote_draft_diff_and_decision(conn):
    tid, cid = ready_case(conn)
    QT.save_draft(conn, cid, "業務B", {"codes": ["stage"], "price": 60000})
    d = QT.load_draft(conn, cid, "業務B")
    assert d["price"] == 60000 and d["_saved_at"]                       # 中斷後可恢復
    q1 = save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台搭設", 50550)], "0.12", "0.30",
                                                                  "0.18"), date(2026, 10, 9), "業務B")
    approve_quote(conn, tid, q1, "主管B", "退回", "舞台報價過低", items=["stage"])
    rej = QT.latest_rejection(conn, tid, cid)
    assert rej["note"] == "舞台報價過低" and rej["labels"] == ["舞台搭設"]   # 退回定位到品項
    base = QT.copy_base(conn, tid, q1)
    assert base["codes"] == ["stage"] and base["from_version"] == 1
    q2 = save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台搭設", 58000)], "0.12", "0.30",
                                                                  "0.18"), date(2026, 10, 10), "業務B")
    df = QT.diff(conn, tid, q1, q2)
    assert df["items"][0]["變化"] == "變動" and df["items"][0]["差額"] == 58000 - 50550
    assert any(r["項目"] == "報價（未稅）" and r["差額"] > 0 for r in df["totals"])
    assert len(QT.versions(conn, tid, cid)) == 2                        # 舊版仍可查看
    approve_quote(conn, tid, q2, "主管B")
    p = QT.send_preview(conn, CFG, tid, q2)
    assert p["收件人"].endswith(".example") and p["附件"].endswith(".pdf") and p["有效至"]
    conn.execute("UPDATE quotes SET status='已寄出', sent_on='2026-10-10' WHERE id=?", (q2,))
    conn.commit()
    assert any(t["事件"] == "報價追蹤" for t in mine(conn, tid))          # 寄出 3 天未回覆
    with pytest.raises(C.CaseError):
        QT.customer_decision(conn, CFG, tid, q2, "客戶要求改價", "業務B")  # 需說明
    assert QT.customer_decision(conn, CFG, tid, q2, "客戶確認", "業務B", on=TODAY) == "簽約"
    assert not any(t["事件"] in ("報價追蹤", "報價效期") and t["case_id"] == cid for t in mine(conn, tid))


def test_quote_check_and_templates(conn):
    tid, cid = ready_case(conn)
    issues = QT.check(conn, CFG, tid, cid, 40000, 45000, ["stage"], {})
    assert {i["項目"] for i in issues} >= {"報價低於底價", "品項 stage"}
    QT.save_template(conn, tid, "標準舞台", {"codes": ["stage"], "notes": {"stage": "含燈光"}}, "業務B")
    assert QT.templates(conn, tid)[0]["notes"]["stage"] == "含燈光"
