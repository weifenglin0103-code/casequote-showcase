"""前台第三輪與後台第一輪試用（2026.12.15）：第 15 頁五條跨角色驗收流程與 P0 項目。"""
from datetime import date, timedelta
from pathlib import Path

import pytest

from casemgr import admin_ops as AO
from casemgr import assignments as AS
from casemgr import auth as A
from casemgr import cases as C
from casemgr import management as M
from casemgr import team as TM
from casemgr import todos as T
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.pricing import calculate_quote
from casemgr.quotes import approve_quote, save_quote_version

CFG = load_config(Path(__file__).resolve().parent / "fixtures" / "config")
TODAY = date(2026, 10, 14)
GM = {"name": "總經理B", "role": "總經理"}
MGR = {"name": "主管B", "role": "業務主管"}


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    c.execute("UPDATE staff SET account_status=?", (A.ACTIVE,))
    c.commit()
    return c


def tids(conn):
    return [r["id"] for r in conn.execute("SELECT id FROM tenants ORDER BY id")]


def nixi(conn):
    return conn.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]


def proposal(conn, company):
    tid, cid = new_case(conn, company)
    for f, v in {"contact": "王小姐", "start_date": "2026-11-01", "event_date": "2026-11-07",
                 "attendees": 150, "venue": "台北", "service_items": ["舞台"], "budget": 75000}.items():
        C.confirm_field(conn, CFG, tid, cid, f, v, "業務B")
    C.advance_stage(conn, CFG, tid, cid, "提案", "業務B")
    return tid, cid


def new_case(conn, company="宏霖保經", owner="業務B", review=False):
    tid = nixi(conn)
    r = C.find_or_create_case(conn, tid, company, f"a@{company.encode().hex()[:8]}.example", date(2026, 10, 12), "x")
    if review:
        conn.execute("UPDATE cases SET owner=?, needs_review=1 WHERE id=?", (owner, r.case_id))
    else:
        C.resolve_review(conn, tid, r.case_id, "主管B", owner=owner)
    conn.commit()
    return tid, r.case_id


# ---------- 流程 01 身分與隔離：改名、調職、停用、還原（A-03、A-04、A-06、A-12） ----------

def test_rename_keeps_id_login_and_history(conn):
    tid, cid = new_case(conn)
    sid = conn.execute("SELECT id FROM staff WHERE tenant_id=? AND name='業務B'", (tid,)).fetchone()["id"]
    conn.execute("UPDATE staff SET username='yuting', password_hash=? WHERE id=?", (A.hash_password("Pa55word!x"), sid))
    AS.create(conn, tid, cid, "交辦", "回報進度", "業務B", TODAY, "主管B", "業務主管", today=TODAY)
    moved = AO.rename_staff(conn, tid, sid, "業務B2", "管理者")
    assert moved.get("cases.owner") == 1 and moved.get("assignments.owner") == 1
    row = conn.execute("SELECT * FROM staff WHERE id=?", (sid,)).fetchone()
    assert row["name"] == "業務B2" and row["username"] == "yuting"
    assert A.authenticate(conn, "yuting", "Pa55word!x")["name"] == "業務B2"              # 改名後仍可登入
    assert C.get_case(conn, tid, cid)["owner"] == "業務B2"
    # 另一家公司同名的人不受影響（A-06）
    other = [t for t in tids(conn) if t != tid][0]
    conn.execute("INSERT INTO staff (tenant_id, name, role) VALUES (?, '業務B', '業務')", (other,))
    AO.rename_staff(conn, tid, sid, "業務B3", "管理者")
    assert conn.execute("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND name='業務B'", (other,)).fetchone()[0] == 1
    with pytest.raises(C.CaseError):
        AO.rename_staff(conn, tid, sid, "主管B", "管理者")                                 # 不能改成同公司已有姓名


def test_cross_tenant_isolation(conn):
    tid, cid = new_case(conn)
    other = [t for t in tids(conn) if t != tid][0]
    with pytest.raises(C.CaseError):
        C.get_case(conn, other, cid)
    with pytest.raises(C.CaseError):
        AS.create(conn, other, cid, "交辦", "x", "業務B", TODAY, "主管B", "業務主管", today=TODAY)


def test_impact_preview_and_restore_drill(conn):
    tid, cid = new_case(conn)
    imp = AO.staff_impact(conn, tid, "業務B")
    assert len(imp["進行中案件"]) == 1
    ti = AO.tenant_impact(conn, tid)
    assert ti["進行中案件"] == 1 and ti["週報同步"] == "否"
    from casemgr.db_sync import snapshot
    rows = AO.restore_drill(conn, snapshot(conn))
    assert all(r["結果"] == "一致" for r in rows)
    with pytest.raises(C.CaseError):
        AO.restore_drill(conn, b"not a db")


def test_import_rowwise_check():
    industries = {"活動": "event.xlsx"}
    entries = [({"code": "AB", "name": "甲公司", "industry": "活動"}, [{"name": "王", "role": "業務主管"}]),
               ({"code": "AC", "name": "乙公司", "industry": "活動"}, [{"name": "李", "role": "業務"}]),   # 缺主管
               ({"code": "AB", "name": "丙公司", "industry": "活動"}, [{"name": "陳", "role": "業務主管"}])]  # 代碼重複
    ok, report = AO.check_import(entries, industries, [])
    assert [r["結果"] for r in report] == ["通過", "錯誤", "錯誤"] and len(ok) == 1
    assert report[1]["列"] == 3 and "業務主管" in report[1]["原因"]


def test_scope_and_sync_settings(conn):
    from casemgr import admins as AD
    _, _ = AD.create(conn, "維運甲", "ops@example.com", {"name": "管理者", "primary": True})
    aid = conn.execute("SELECT id FROM admins WHERE email='ops@example.com'").fetchone()["id"]
    with pytest.raises(C.CaseError):
        AO.set_scope(conn, aid, "維運", "", {"name": "x", "primary": False})
    AO.set_scope(conn, aid, "維運", "", {"name": "管理者", "primary": True})
    assert AO.scope_for_email(conn, "ops@example.com") == ("維運", None)
    tabs = AO.allowed_tabs({"scope": "維運"}, ["總覽", "邀請碼", "待開通（0）", "系統狀態", "維運", "操作稽核", "管理者"])
    assert tabs == ["總覽", "系統狀態", "維運", "操作稽核"]
    assert AO.set_sheets_sync(conn, "nixi", True, "管理者") == ["nixi"]
    assert AO.overview(conn)["服務"]["Supabase"]["狀態"] == "未檢查"
    AO.record_check(conn, "Supabase", False, "Storage 失敗", "管理者")
    AO.record_check(conn, "Supabase", False, "Storage 失敗", "管理者")
    inc = AO.incidents(conn, True)
    assert len(inc) == 1 and inc[0]["次數"] == 2                                            # 相同來源合併
    assert any(r["動作"] == "調整管理者權限" for r in AO.audit(conn, "權限與帳號"))


# ---------- 流程 02 主按鈕：同案依序由業務、主管、總經理開啟（S3-03、M3-01、G3-01） ----------

def test_primary_action_by_role():
    t = {"case_id": 1, "事件": "下次跟進", "處理": "跟進並記錄", "處理頁": "案件頁", "分頁": "溝通"}
    assert T.role_action(t, "業務", True)["處理"] == "跟進並記錄"
    m = T.role_action(t, "業務主管", False)
    assert m["處理"] == "要求回報" and m["分頁"] == "總覽" and m["定位"] == "交辦"
    g = T.role_action(t, "總經理", False)
    assert g["處理"] == "查看進度" and g["定位"] == "進度"
    assert T.role_action({**t, "處理頁": "核准與寄送", "分頁": "報價"}, "總經理", False)["處理"] == "跟進並記錄"


def test_gm_intervention_logged_and_duplicate_guard(conn):
    tid, cid = new_case(conn)
    AS.create(conn, tid, cid, "交辦", "回報進度", "業務B", TODAY, "主管B", "業務主管", today=TODAY)
    with pytest.raises(C.CaseError):                                                    # 防止重複交辦（G3-05）
        AS.create(conn, tid, cid, "交辦", "再回報一次", "業務B", TODAY, "主管B", "業務主管", today=TODAY)
    with pytest.raises(C.CaseError):
        TM.intervene(conn, tid, cid, "主管B", "業務主管", "要求主管回報", "主管B", "x", "", TODAY, TODAY)
    with pytest.raises(C.CaseError):
        TM.intervene(conn, tid, cid, "總經理B", "總經理", "要求主管回報", "主管B", "", "", TODAY, TODAY)
    TM.intervene(conn, tid, cid, "總經理B", "總經理", "要求主管回報", "主管B", "逾期兩天", "150 萬可能流失",
                 TODAY + timedelta(days=1), TODAY)
    log = TM.interventions(conn, tid, cid)[0]
    assert log["介入者"] == "總經理B" and "回報進度" in log["介入前"] and "主管B" in log["介入後"]
    a = [x for x in AS.listing(conn, tid, TODAY) if x["owner"] == "業務B"][0]
    AS.nudge(conn, tid, a["id"], "主管B", "業務主管")
    assert any(h["動作"] == "催辦" for h in AS.history(conn, a["id"]))


# ---------- 流程 03 待辦與升級（S3-01、M3-03、G3-04） ----------

def test_split_counts_and_escalation(conn):
    items = [{"責任人": "業務B"}, {"責任人": "業務B"}, {"責任人": "主管B"}]
    assert T.split_counts(items, "業務B", {"主管B", "總經理B"}) == {"我的": 2, "主管": 1, "其他": 0, "全案": 3}
    e = M.escalation({"期限": (TODAY - timedelta(days=2)).isoformat(), "金額": 0}, TODAY, "10/13 主管B建立交辦")
    assert e["建議升級"] and "逾期 2／2 天" in e["已符合"] and e["上次處理"].startswith("10/13")
    e2 = M.escalation({"期限": TODAY.isoformat(), "金額": 1_500_000}, TODAY)
    assert not e2["建議升級"] and "影響金額" in e2["已符合"]


def test_high_value_composite_risk_single_entry(conn):
    tid, cid = new_case(conn, "暖丘寵物")
    C.confirm_field(conn, CFG, tid, cid, "budget", 1_500_000, "業務B")
    conn.execute("UPDATE cases SET next_followup_on=NULL WHERE id=?", (cid,))
    conn.execute("INSERT INTO events (tenant_id, case_id, kind, actor, at) VALUES (?,?,?,?,?)",
                 (tid, cid, "x", "業務B", "2026-09-01 00:00:00"))
    conn.commit()
    sig = [s for s in M.risk_signals(conn, CFG, tid, TODAY) if s["case_id"] == cid]
    kinds = [s["訊號"] for s in sig]
    assert "高價值複合風險" in kinds and "案件停滯" not in kinds and "未排跟進" not in kinds   # 不重複加權
    hv = next(s for s in sig if s["訊號"] == "高價值複合風險")
    assert hv["金額"] == 1_500_000 and "未排下次聯絡" in hv["原因"]


# ---------- 流程 04 報價與指標：不透露預算、無法估算、改價重送（S3-02、S3-04、G3-03、G3-06） ----------

def test_forecast_state_shared_and_latest_version_only(conn):
    tid, cid = new_case(conn, "晨熙旅行社")
    fs = M.forecast_state(M.expected_won(conn, CFG, tid, TODAY, "業務B"))
    assert fs["顯示"] == "無法估算" and fs["涵蓋"].startswith("可估 0／1")
    team = M.forecast_state(M.expected_won(conn, CFG, tid, TODAY))
    assert team["狀態"] == fs["狀態"]                                                       # 個人與全公司同口徑
    tid, cid = proposal(conn, "晨熙旅行社二")
    conn.execute("UPDATE cases SET budget_status='客戶拒絕透露' WHERE id=?", (cid,))
    ind = CFG.industries["event"]
    q1 = save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台", 50000)], ind.mgmt_fee_rate,
                                                                  ind.target_margin, ind.min_margin), TODAY, "業務B")
    approve_quote(conn, tid, q1, "主管B", "退回", "請降價")
    q2 = save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台", 45000)], ind.mgmt_fee_rate,
                                                                  ind.target_margin, ind.min_margin), TODAY, "業務B")
    approve_quote(conn, tid, q2, "主管B")
    exp = M.expected_won(conn, CFG, tid, TODAY)
    exp["明細"] = [r for r in exp["明細"] if r["case_id"] == cid]
    total2 = conn.execute("SELECT total_incl_tax FROM quotes WHERE id=?", (q2,)).fetchone()[0]
    assert len(exp["明細"]) == 1 and exp["明細"][0]["含稅"] == total2                       # 只計最新有效版本
    hist = conn.execute("SELECT approver FROM approvals a JOIN quotes q ON q.id=a.quote_id WHERE q.case_id=?",
                        (cid,)).fetchall()
    assert len(hist) >= 2                                                                    # 各版核准人保留


# ---------- 流程 05 收款與維運：分期、部分退款、折讓、合約對帳（G3-07、G3-16、A-11） ----------

def test_contract_ledger_installments_refund_discount(conn):
    tid, cid = proposal(conn, "青禾基金會")
    ind = CFG.industries["event"]
    q = save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台", 500000)], ind.mgmt_fee_rate,
                                                                 ind.target_margin, ind.min_margin), TODAY, "業務B")
    approve_quote(conn, tid, q, "主管B")
    approve_quote(conn, tid, q, "總經理B") if conn.execute("SELECT status FROM quotes WHERE id=?", (q,)).fetchone()[0] != "已核准" else None
    conn.execute("UPDATE cases SET stage='簽約' WHERE id=?", (cid,))
    conn.execute("DROP TRIGGER trg_quote_locked")     # 測試捷徑：直接設定合約金額（正式流程不允許改已核准報價）
    conn.execute("UPDATE quotes SET total_incl_tax=1000000 WHERE id=?", (q,))
    conn.commit()
    plan = [("訂金", 300000), ("分期", 400000), ("分期", 200000), ("尾款", 100000)]
    bills = [M.add_billing(conn, tid, cid, k, a, TODAY + timedelta(days=30 * i), "業務B") for i, (k, a) in enumerate(plan)]
    left = []
    for b, (_, a) in zip(bills, plan):
        M.add_receipt(conn, tid, b, a, TODAY, "業務B")
        left.append(M.contract_ledger(conn, tid, cid, TODAY)["合約未收餘額"])
    assert left == [700000, 300000, 100000, 0]                                              # 報告第 10 頁範例
    M.add_receipt(conn, tid, bills[3], -50000, TODAY, "業務B", "客戶取消一項")              # 部分退款
    lg = M.contract_ledger(conn, tid, cid, TODAY)
    assert lg["已收"] == 950000 and lg["合約未收餘額"] == 50000
    with pytest.raises(C.CaseError):
        M.adjust_billing(conn, tid, bills[3], "折讓", 60000, "主管B", "x")                  # 已收超過新應收
    M.adjust_billing(conn, tid, bills[3], "折讓", 50000, "主管B", "客戶取消一項，改折讓")
    lg = M.contract_ledger(conn, tid, cid, TODAY)
    assert lg["排程合計"] == 950000 and lg["排程未收"] == 0 and lg["差異"] == 50000
    assert any(p["資料"].startswith("案件") for p in AO.PERSISTENCE)


def test_target_history_and_allocation(conn):
    tid = nixi(conn)
    M.set_target(conn, tid, "2026-10", 1_000_000, "總經理B", "總經理")
    with pytest.raises(C.CaseError):
        M.set_target(conn, tid, "2026-10", 1_200_000, "總經理B", "總經理")                  # 調整要寫原因
    M.set_target(conn, tid, "2026-10", 1_200_000, "總經理B", "總經理", reason="新增大型客戶")
    M.set_target(conn, tid, "2026-10", 700_000, "主管B", "業務主管", owner="業務B")
    h = M.target_history(conn, tid, "2026-10")
    assert h[1]["舊目標"] == 1_000_000 and h[1]["新目標"] == 1_200_000 and h[1]["原因"] == "新增大型客戶"
    al = M.target_allocation(conn, tid, "2026-10")
    assert al["分配差額"] == 500_000 and "尚未分配" in al["說明"]
    assert M.target_allocation(conn, tid, "2026-Q4")["團隊目標"] == 1_200_000


# ---------- P1／P2 ----------

def test_sales_helpers_conflicts_precall_timeline(conn):
    from casemgr import contacts as K
    tid, cid = new_case(conn, "宏霖保經")
    conn.execute("INSERT INTO staff_away (tenant_id, name, from_on, to_on, delegate, set_by) VALUES (?,?,?,?,?,?)",
                 (tid, "業務B", "2026-10-16", "2026-10-17", "業務C", "主管B"))
    K.log_contact(conn, tid, cid, "業務B", "電話", "客戶未接聽", "未接聽", token=K.new_token(),
                  next_on=date(2026, 10, 16), next_note="下午再撥", today=TODAY)
    w = K.schedule_conflicts(conn, CFG, tid, cid, "業務B", date(2026, 10, 16))
    assert any("休假" in x for x in w) and any("同一天" in x for x in w)
    pc = K.precall(conn, CFG, tid, cid)
    assert pc["上次約定"] == "2026-10-16 下午再撥" and pc["本次應詢問"]
    assert K.timeline(conn, cid)[0]["類型"] == "電話"


def test_gm_helpers_quality_scenarios_decisions(conn):
    tid, cid = new_case(conn, "暖丘寵物")
    dq = M.data_quality(conn, CFG, tid, TODAY)
    assert any(r["case_id"] == cid and "報價" in r["缺少"] for r in dq)
    sc = M.scenarios(M.expected_won(conn, CFG, tid, TODAY))
    assert [r["情境"] for r in sc] == ["保守", "基準", "樂觀"] and sc[0]["預估"] is None
    with pytest.raises(C.CaseError):
        M.add_decision(conn, tid, "改派", "業務B", "", "總經理B", "總經理")
    d = M.add_decision(conn, tid, "改由業務B主談", "業務B", "10/20 前取得預算", "總經理B", "總經理", cid)
    M.close_decision(conn, tid, d, "已取得預算 150 萬", "建立報價", "總經理B")
    assert M.decisions_log(conn, tid)[0]["狀態"] == "已結案"
    conn.execute("INSERT INTO staff (tenant_id, name, role) VALUES (?, '業務D', '業務')", (tid,))
    sim = {r["業務"]: r for r in TM.simulate_move(conn, CFG, tid, cid, "業務D", TODAY)}
    assert sim["業務D"]["異動後"].startswith("1 件") and sim["業務B"]["異動前"] != sim["業務B"]["異動後"]


def test_admin_ops_rules_template_maintenance_schedule(conn):
    from casemgr import todo_rules as TR
    a, b = tids(conn)[:2]
    TR.set_rules(conn, a, {"stall_days": 10}, "管理者")
    diff = AO.preview_rules(conn, a, [b])
    assert any(r["規則"] == TR.LABELS["stall_days"] and r["套用後"] == 10 for r in diff)
    AO.apply_rules(conn, a, [b], "管理者")
    assert TR.rule_days(conn, b, "stall_days") == 10 and not AO.preview_rules(conn, a, [b])
    with pytest.raises(C.CaseError):
        AO.set_maintenance(conn, True, "", "", "管理者")
    AO.set_maintenance(conn, True, "收信", "18:00", "管理者")
    assert AO.maintenance(conn)["服務"] == "收信"
    AO.set_maintenance(conn, False, "", "", "管理者")
    assert AO.maintenance(conn) is None
    assert {r["排程"] for r in AO.schedule_history(conn)} == {"自動收信", "到期提醒"}
    assert len(AO.ai_usage(conn)) == len(tids(conn))
