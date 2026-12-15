"""前台第七輪 11～20 項：業務 S7、業務主管 M7、總經理 G7 的資料整理與畫面。"""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from casemgr import assignments as AS
from casemgr import auth as A
from casemgr import cases as C
from casemgr import contacts as K
from casemgr import management as M
from casemgr import quote_tools as QT
from casemgr import workhub as W
from casemgr.ai_insights import FEATURES, run
from casemgr.dashboards import _todos
from casemgr.quotes import approve_quote

from test_round5 import CFG, TODAY, conn, nixi, proposal, quote  # noqa: F401  (fixture)


def _setup(conn):
    tid, cid = proposal(conn, "第七輪客戶")
    qid = quote(conn, tid, cid)
    approve_quote(conn, tid, qid, "主管B", note="例外核准：測試")
    return tid, cid, qid


# ---------- 個人版面（S7-11、M7-17、G7-11） ----------

def test_layout_order_hide_reset_per_user(conn):
    tid = nixi(conn)
    secs = ["甲", "乙", "丙"]
    assert W.layout(conn, tid, "業務B", "k", secs)["顯示"] == secs
    W.set_pref(conn, tid, "業務B", "k", {"order": W.move(secs, "丙", -2), "hidden": ["乙"]})
    lay = W.layout(conn, tid, "業務B", "k", secs + ["丁"])
    assert lay["顯示"] == ["丙", "甲", "丁"] and lay["自訂"]
    assert W.layout(conn, tid, "主管B", "k", secs)["顯示"] == secs                   # 其他人不受影響
    W.reset_pref(conn, tid, "業務B", "k")
    assert W.layout(conn, tid, "業務B", "k", secs)["顯示"] == secs


# ---------- 業務（S7-12～20） ----------

def test_quick_filters_match_lists(conn):
    tid, _, _ = _setup(conn)
    todos = _todos(conn, CFG, tid, TODAY, "業務B")
    cnt = W.quick_counts(todos)
    assert cnt["全部"] == len(todos)
    for f in W.QUICK:
        assert cnt[f] == len(W.quick_filter(todos, f))


def test_daily_plan_orders_with_reasons_and_separates_waiting(conn):
    todos = [{"case_id": 1, "案號": "A", "客戶": "a", "事件": "下次跟進", "期限": "2026-10-20", "分類": "之後", "狀態": "已排定",
              "原因": "", "下一步": ""},
             {"case_id": 2, "案號": "B", "客戶": "b", "事件": "補件追問", "期限": "2026-10-10", "分類": "逾期", "逾期天數": 4,
              "狀態": "已逾期", "原因": "", "下一步": ""},
             {"case_id": 3, "案號": "C", "客戶": "c", "事件": "寄送報價", "期限": "", "分類": "無期限",
              "狀態": "未寄出（預覽）", "原因": "", "下一步": ""}]
    p = W.daily_plan(todos, TODAY)
    assert [t["案號"] for t in p["今日規劃"]] == ["B", "A"]
    assert "逾期 4 天" in p["今日規劃"][0]["排序原因"]
    assert [t["案號"] for t in p["等待他人"]] == ["C"] and p["等待他人"][0]["等待"] == "企業管理者"


def test_case_header_timeline_recent_and_drafts(conn):
    tid, cid, _ = _setup(conn)
    h = W.case_header(conn, tid, cid, [])
    assert h["報價版本"].startswith("v1") and h["案號"]
    K.log_contact(conn, tid, cid, "業務B", "電話", "客戶要求加場次", "已聯絡上",
                  contacted_at=datetime(2026, 10, 1, 10))
    tl = W.customer_timeline(conn, tid, cid)
    call = next(r for r in tl if r["類型"] == "電話")
    assert call["原始紀錄"].startswith("聯絡紀錄#") and call["補登"].startswith("是")            # 事後補登要標出
    assert any(r["類型"] == "報價" for r in tl)
    from casemgr.insights import mark_viewed, toggle_star
    mark_viewed(conn, tid, "業務B", cid)
    toggle_star(conn, tid, "業務B", cid)
    rc = W.recent_cases(conn, tid, "業務B", _todos(conn, CFG, tid, TODAY, "業務B"))
    assert rc["最近開啟"][0]["最新版本"].startswith("v1") and rc["收藏"]
    QT.save_draft(conn, cid, "業務B", {"rows": []})
    d = next(x for x in W.drafts(conn, tid, "業務B") if x["頁面"] == "報價試算")
    assert "將建立 v2" in d["版本"] and "不受影響" in d["版本"]                              # 不覆寫已核准


def test_comms_summary_requires_citations(conn):
    tid, cid, _ = _setup(conn)
    K.log_contact(conn, tid, cid, "業務B", "電話", "客戶擔心預算", "已聯絡上", contacted_at=datetime(2026, 10, 12, 9))
    f = W.comms_facts(conn, tid, cid)
    ref = f["事件"][0]["事件"]
    assert W.cited_ok(f"【客戶疑慮】預算偏緊［{ref}］", f) == (True, [])
    assert W.cited_ok("【客戶疑慮】預算偏緊", f)[0] is False
    assert W.cited_ok("【承諾】下週回覆［C99999］", f) == (False, ["C99999"])
    with pytest.raises(C.CaseError):
        W.adopt_summary(conn, tid, cid, "業務B", "沒有引用", f)
    W.adopt_summary(conn, tid, cid, "業務B", f"預算偏緊［{ref}］", f)
    assert conn.execute("SELECT 1 FROM events WHERE case_id=? AND kind='採用溝通摘要'", (cid,)).fetchone()
    r = run(conn, tid, "業務B", "溝通摘要", f, "", "", caller=lambda p: f"預算偏緊［{ref}］")
    assert r["草稿"] and "［C" in r["草稿"]


# ---------- 業務主管（M7-11～20） ----------

def test_decision_center_heatmap_board_shortcuts(conn):
    tid, cid, _ = _setup(conn)
    aid = AS.create(conn, tid, cid, "交辦", "核實客戶身分與折扣要求", "業務B", TODAY + timedelta(days=1), "主管B", "業務主管")
    AS.report(conn, tid, aid, "業務B", "已致電登記窗口確認身分")
    me = {"name": "主管B", "role": "業務主管", "tenant_id": tid}
    g = W.decision_center(conn, CFG, tid, me, TODAY)
    assert set(g) == set(W.CENTER) and any(r.get("assignment_id") == aid for r in g["待複核"])
    h = W.heatmap(conn, CFG, tid, TODAY)
    total = sum(len(v) for n in h["人員"] for v in h["格"][n].values())
    expected = sum(1 for t in _todos(conn, CFG, tid, TODAY) if t["責任人"] in h["人員"] and t["分類"] != "等待回覆")
    assert total == expected
    assert set(W.opportunity_board(conn, CFG, tid, TODAY, big=1)["欄"]) == set(M.ACTIVE)
    assert [a for _, a in W.shortcuts("業務主管", None)] == ["assign"]
    assert "intervene" in [a for _, a in W.shortcuts("總經理", {"owner": "業務B"})]
    assert ("指定負責人", "owner") in W.shortcuts("業務主管", {"owner": "", "needs_review": 1})
    rc = W.report_check(conn, tid, aid)
    assert {r["項目"] for r in rc["逐項"]} >= {"身分核實", "折扣處理", "處理結果", "下次跟進"}
    assert "折扣處理" in rc["缺漏"] and "身分核實" not in rc["缺漏"]
    assert rc["回報原文"].startswith("已致電")


def test_assign_facts_and_team_report(conn):
    tid, cid, _ = _setup(conn)
    f = W.assign_facts(conn, CFG, tid, cid, TODAY)
    assert f["候選人"] and all("原因" in p for p in f["候選人"])
    assert f["候選人"] == sorted(f["候選人"], key=lambda p: -p["規則分數"])
    t = W.team_report_facts(conn, CFG, tid, TODAY)
    assert t["統計期間"].endswith(str(TODAY)) and "正式案件" in t["資料範圍"]


# ---------- 總經理（G7-11～20） ----------

def test_completeness_manager_table_anomaly_timeline(conn):
    tid, cid, _ = _setup(conn)
    c = W.completeness(conn, CFG, tid, TODAY)
    for r in c["項目"]:
        assert r["完成"] + len(r["未完成案件"]) == r["分母"] == c["進行中案件"]
    M.add_decision(conn, tid, "晨熙改由主管主談", "主管B", "10/20 前取得預算", "總經理B", "總經理")
    mt = {r["主管"]: r for r in W.manager_responsibility(conn, tid, TODAY)}
    assert mt["主管B"]["未完成決策"] == 1
    me = {"name": "總經理B", "role": "總經理", "tenant_id": tid}
    for r in W.anomaly_panel(conn, CFG, tid, me, TODAY):
        assert {"歷史處理", "決策", "交辦", "操作影響"} <= set(r)
    tl = W.approval_timeline(conn, tid, cid)
    assert tl[0]["版本"] == "v1" and any("核准" in s["動作"] for s in tl[0]["步驟"])


def test_forecast_snapshot_bias_risk_and_decision_effect(conn):
    tid, cid, _ = _setup(conn)
    past = TODAY - timedelta(days=30)
    assert W.snapshot_forecast(conn, CFG, tid, past) >= 1
    assert W.snapshot_forecast(conn, CFG, tid, past) == 0                                   # 同日只存一次
    b = W.bias_facts(conn, tid, TODAY)
    assert b["快照"]["筆數"] >= 1 and b["快照"]["偏差"] is None and b["回溯估算"]["件數"] == 0 and b["缺項"]
    conn.execute("UPDATE cases SET stage='簽約' WHERE id=?", (cid,))
    conn.commit()
    b = W.bias_facts(conn, tid, TODAY)
    assert b["快照"]["已結案對照"] >= 1 and b["快照"]["偏差"] is not None and not b["缺項"]
    bt = b["回溯估算"]
    assert bt["件數"] == 1 and bt["明細"][0]["當時階段"] == "提案" and bt["明細"][0]["規則機率"] == 35
    assert bt["偏差"] == bt["實際合計"] - bt["回溯預估合計"] and "不是當時實際" in bt["說明"]
    r = W.risk_facts(conn, CFG, tid, TODAY)
    assert set(r["對照期間"]) == {"本期", "前期"}
    M.add_decision(conn, tid, "調整分派", "主管B", "降低逾期", "總經理B", "總經理")
    d = W.decision_effect_facts(conn, CFG, tid, TODAY)
    assert d["決策"] and "因果" in d["提醒"] and "同期其他變動" in d["決策"][0]


def test_new_ai_features_registered():
    for f in ("溝通摘要", "每日規劃", "分派建議", "回報檢查", "團隊報告", "預測偏差", "風險預警"):
        assert f in FEATURES


# ---------- 畫面 ----------

def test_round7_ui_render(tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    from casemgr.db import connect
    db = tmp_path / "ui7.db"
    for k, v in {"CASEMGR_DB": str(db), "CASEMGR_CONFIG": str(Path(__file__).resolve().parent / "fixtures" / "config"),
                 "CASEMGR_REGISTRATION": "open", "MAIL_MODE": "dryrun"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CASEMGR_ADMIN_PASSWORD_HASH", raising=False)
    c = connect(db)
    C.seed_tenants(c, CFG)
    tid, cid, _ = _setup(c)
    AS.create(c, tid, cid, "交辦", "核實折扣", "業務B", TODAY - timedelta(days=1), "主管B", "業務主管")
    pw = "Pw-round7-ui-check!"
    for name, user in (("業務B", "sales.b"), ("主管B", "mgr.b"), ("總經理B", "gm.b")):
        sid = c.execute("SELECT id FROM staff WHERE tenant_id=? AND name=?", (tid, name)).fetchone()["id"]
        A.register(c, tid, name, user, pw, open_registration=True)
        A.approve_account(c, sid, user)
    c.commit()
    import streamlit as st
    st.cache_resource.clear()

    def login(user):
        at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=90)
        at.run()
        entry = next((b for b in at.button if b.label == "員工登入"), None)
        if entry is not None:
            entry.click().run()
        next(x for x in at.text_input if x.label in ("帳號", "公司信箱或帳號")).input(user)
        next(x for x in at.text_input if x.label == "密碼").input(pw)
        next(b for b in at.button if b.label == "登入").click().run()
        assert not at.exception, at.exception
        return at

    def nav(at, p):
        btn = next((b for b in at.button if b.key == f"nav_{p}"), None)
        if btn is not None:
            btn.click().run()
            assert not at.exception, (p, at.exception)

    try:
        at = login("sales.b")
        nav(at, "工作台")
        assert any(s.label == "快速篩選" for s in at.segmented_control)
        next(b for b in at.button if b.key == "layout_sales_wb_d_主管提醒").click().run()   # 調整版面
        assert not at.exception, at.exception
        nav(at, "報價試算")
        next(b for b in at.button if (b.key or "").startswith("qt_latest_")).click().run()   # 載入 v1 後才有試算
        assert not at.exception, at.exception
        assert any("報價摘要" in m.value for m in at.markdown)                              # 雙欄報價摘要
        at = login("mgr.b")
        for p in ("風險與交辦", "團隊", "經營總覽"):
            nav(at, p)
        at = login("gm.b")
        nav(at, "經營總覽")
        next(t for t in at.toggle if t.key == "ov_project").set_value(True).run()
        assert not at.exception, at.exception
        assert any("基準日" in m.value for m in at.caption)
    finally:
        st.cache_resource.clear()


def test_drag_value_applied_once_and_validated(conn, monkeypatch):
    import streamlit as st
    from casemgr import workhub_ui as WU
    tid = nixi(conn)
    st.session_state.clear()
    lay = W.layout(conn, tid, "業務B", "k", ["甲", "乙", "丙"])
    v = {"order": ["丙", "甲", "乙"], "hidden": ["乙"]}
    assert WU.apply_drag(conn, tid, "業務B", "k", lay, v) is True
    assert W.layout(conn, tid, "業務B", "k", ["甲", "乙", "丙"])["顯示"] == ["丙", "甲"]
    W.reset_pref(conn, tid, "業務B", "k")
    lay = W.layout(conn, tid, "業務B", "k", ["甲", "乙", "丙"])
    assert WU.apply_drag(conn, tid, "業務B", "k", lay, v) is False                        # 舊的拖曳結果不會蓋掉還原
    assert WU.apply_drag(conn, tid, "業務B", "k", lay, {"order": ["甲", "X"], "hidden": []}) is False   # 不合法的順序忽略
    assert W.layout(conn, tid, "業務B", "k", ["甲", "乙", "丙"])["自訂"] is False
