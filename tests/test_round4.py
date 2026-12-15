"""前台第四輪試用（2026.12.15）第一批：測試資料隔離、指標口徑、預算未知與差距、核准狀態一致。"""
from datetime import date, timedelta
from pathlib import Path

import pytest

from casemgr import auth as A
from casemgr import cases as C
from casemgr import datascope as DS
from casemgr import management as M
from casemgr import performance as P
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.pricing import budget_gap, calculate_quote
from casemgr.quotes import approve_quote, pending_for, save_quote_version, status_trail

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


def proposal(conn, company, budget=75000):
    tid = nixi(conn)
    r = C.find_or_create_case(conn, tid, company, f"a@{company.encode().hex()[:8]}.example", date(2026, 10, 12), "x")
    C.resolve_review(conn, tid, r.case_id, "主管B", owner="業務B")
    vals = {"contact": "王小姐", "start_date": "2026-11-01", "event_date": "2026-11-07", "attendees": 150,
            "venue": "台北", "service_items": ["舞台"]}
    if budget is not None:
        vals["budget"] = budget
    for f, v in vals.items():
        C.confirm_field(conn, CFG, tid, r.case_id, f, v, "業務B")
    if budget is not None:
        C.advance_stage(conn, CFG, tid, r.case_id, "提案", "業務B")
    return tid, r.case_id


def quote(conn, tid, cid, amount=50000):
    ind = CFG.industries["event"]
    return save_quote_version(conn, CFG, tid, cid, calculate_quote([("stage", "舞台", amount)], ind.mgmt_fee_rate,
                                                                    ind.target_margin, ind.min_margin), TODAY, "業務B")


def approve_all(conn, tid, qid):
    approve_quote(conn, tid, qid, "主管B", note="例外核准：測試意見")
    if conn.execute("SELECT status FROM quotes WHERE id=?", (qid,)).fetchone()[0] == "待加簽":
        approve_quote(conn, tid, qid, "總經理B", note="例外核准：測試意見")


# ---------- 測試資料與正式業績分開（S4-04、M4-04、G4-01） ----------

def test_test_case_excluded_from_forecast_by_default(conn):
    tid, real = proposal(conn, "正式客戶")
    approve_all(conn, tid, quote(conn, tid, real))
    _, test = proposal(conn, "試用客戶")
    approve_all(conn, tid, quote(conn, tid, test, 3_000_000))
    DS.mark(conn, tid, test, True, "業務B", "業務")
    ids = {r["case_id"] for r in M.expected_won(conn, CFG, tid, TODAY)["明細"]}
    assert real in ids and test not in ids
    assert M.overview(conn, CFG, tid, TODAY)["資料範圍"].startswith("已排除測試／示範案件 1 件、報價 NT$")   # 列出排除金額（G5-01）
    assert all(p["客戶"] != "試用客戶" for p in P.personal(conn, CFG, tid, "業務B", TODAY)["明細"]["進行中"])
    with DS.include_test():
        ids = {r["case_id"] for r in M.expected_won(conn, CFG, tid, TODAY)["明細"]}
        assert test in ids
        assert "含測試" in M.overview(conn, CFG, tid, TODAY)["資料範圍"]
    assert not DS.including()                                     # 離開後恢復預設排除


def test_demo_prefix_counts_as_test_and_unmark_needs_reason(conn):
    tid, cid = proposal(conn, "示範｜晴川科技")
    case = C.get_case(conn, tid, cid)
    assert DS.is_test(case)
    _, other = proposal(conn, "一般客戶")
    with pytest.raises(C.CaseError):
        DS.mark(conn, tid, other, True, "路人", "業務")             # 非負責人、非主管
    DS.mark(conn, tid, other, True, "主管B", "業務主管")
    with pytest.raises(C.CaseError):
        DS.mark(conn, tid, other, False, "主管B", "業務主管", "")   # 取消要寫原因
    DS.mark(conn, tid, other, False, "主管B", "業務主管", "誤標，為正式客戶")
    assert not DS.is_test(C.get_case(conn, tid, other))
    kinds = [r[0] for r in conn.execute("SELECT kind FROM events WHERE case_id=? ORDER BY id", (other,))]
    assert "標記測試案件" in kinds and "取消測試標記" in kinds


# ---------- 有效報價與預估成交的口徑（M4-05、G4-06） ----------

def test_approved_unsent_quote_explained_in_reconcile(conn):
    tid, cid = proposal(conn, "核准未寄")
    approve_all(conn, tid, quote(conn, tid, cid))
    ov = M.overview(conn, CFG, tid, TODAY)
    assert ov["有效報價"] == [] and ov["預估成交"]["合計"] > 0
    row = next(r for r in ov["預估成交"]["明細"] if r["case_id"] == cid)
    assert row["金額依據"].endswith("已核准、未寄出")
    assert "已核准、未寄出 1 件" in ov["口徑對照"]


# ---------- 預算未知不記為 0、預算差距（S4-03、S4-06、M4-09、G4-02） ----------

def test_unknown_budget_is_none_not_zero(conn):
    tid, cid = proposal(conn, "沒給預算", budget=None)
    assert M._budget_value(conn, CFG, tid, cid) is None
    g = budget_gap(None, 3_400_000)
    assert g["狀態"] == "未提供" and g["差額"] is None and not g["需核對"]


def test_budget_gap_flags_34x():
    g = budget_gap(100_000, 3_400_000)
    assert g["倍數"] == 34 and g["需核對"] and "單位" in g["提示"]
    assert budget_gap(100_000, 120_000)["狀態"] == "高於預算"
    assert budget_gap(100_000, 90_000)["狀態"] == "在預算內"
    assert budget_gap(0, 10)["需核對"]


# ---------- 核准狀態一致（M4-02、G4-08） ----------

def test_superseded_pending_version_not_listed_and_trail(conn):
    tid, cid = proposal(conn, "版本核對")
    q1 = quote(conn, tid, cid)
    approve_all(conn, tid, q1)
    q2 = quote(conn, tid, cid, 45000)
    # 舊資料情境：舊版殘留待加簽、新版已存在 → 不應再出現在待我核准
    conn.execute("UPDATE quotes SET status='待加簽' WHERE id=?", (q1,))
    conn.commit()
    ids = {q["id"] for q in pending_for(conn, tid, "主管B")} | {q["id"] for q in pending_for(conn, tid, "總經理B")}
    assert q1 not in ids and q2 in ids
    trail = status_trail(conn, tid, cid)
    assert trail[0]["版本"] == "v2" and trail[0]["異動後狀態"] == "待送核"
    assert any(t["版本"] == "v1" and t["異動後狀態"] in ("已核准", "待加簽") and t["操作者"] for t in trail)


# ---------- 畫面冒煙：新切換、案件頁測試標記、核准摘要不出錯 ----------

def test_ui_pages_render(tmp_path, monkeypatch):
    st = pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    db = tmp_path / "ui.db"
    for k, v in {"CASEMGR_DB": str(db), "CASEMGR_CONFIG": str(Path(__file__).resolve().parent / "fixtures" / "config"),
                 "CASEMGR_REGISTRATION": "open", "MAIL_MODE": "dryrun"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("CASEMGR_ADMIN_PASSWORD_HASH", raising=False)
    c = connect(db)
    C.seed_tenants(c, CFG)
    tid = nixi(c)
    _, cid = proposal(c, "測試｜介面")
    _, cid2 = proposal(c, "正式介面")
    q = quote(c, tid, cid2)
    approve_all(c, tid, q)                     # 核准後才會出現寄送前檢查
    quote(c, tid, cid)                         # 待核准的測試報價
    pw = "Pw-round4-check!"
    from casemgr import assignments as AS
    AS.create(c, tid, cid2, "風險", "流失風險", "業務B", TODAY - timedelta(days=5), "主管B", "業務主管")
    for name, user in (("業務B", "sales.b"), ("主管B", "mgr.b"), ("總經理B", "gm.b")):
        sid = c.execute("SELECT id FROM staff WHERE tenant_id=? AND name=?", (tid, name)).fetchone()["id"]
        A.register(c, tid, name, user, pw, open_registration=True)
        A.approve_account(c, sid, user)
    c.commit()
    st.cache_resource.clear()
    try:
        for user, pages in (("sales.b", ["工作台", "案件頁", "需求確認與補件", "報價試算", "核准與寄送", "案件總覽"]),
                            ("mgr.b", ["工作台", "核准與寄送", "經營總覽", "案件總覽", "案件頁", "風險與交辦", "管理中心"]),
                            ("gm.b", ["經營總覽", "核准與寄送", "風險與交辦", "團隊"])):
            at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app.py"), default_timeout=90)
            at.run()
            entry = next((b for b in at.button if b.label == "員工登入"), None)
            if entry is not None:
                entry.click().run()
            next(x for x in at.text_input if x.label in ("帳號", "公司信箱或帳號")).input(user)
            next(x for x in at.text_input if x.label == "密碼").input(pw)
            next(b for b in at.button if b.label == "登入").click().run()
            assert not at.exception, at.exception
            tog = next(t for t in at.toggle if t.key == "include_test_data")
            assert "1 件" in tog.label
            for p in pages:
                btn = next((b for b in at.button if b.key == f"nav_{p}"), None)
                if btn is None:
                    continue
                btn.click().run()
                assert not at.exception, (user, p, at.exception)
                if (user, p) in {("sales.b", "案件頁"), ("mgr.b", "案件頁"), ("gm.b", "經營總覽"), ("gm.b", "團隊")}:  # AI 分析：未設定金鑰時只顯示事實或缺項，不出錯
                    _ai_btns = [b for b in at.button if (b.key or "").startswith("ai_")][:3]
                    assert _ai_btns, (user, p)
                    for b in _ai_btns:
                        b.click().run()
                        assert not at.exception, (user, p, b.key, at.exception)
                if user == "gm.b" and p == "經營總覽":
                    assert any(b.label == "要求查核" for b in at.button)
                    next(b for b in at.button if b.label == "持續追蹤").click().run()
                    assert not at.exception, at.exception
                if user == "sales.b" and p == "核准與寄送":
                    assert any("寄送前檢查" in str(m.value) for m in at.markdown)
            tog = next(t for t in at.toggle if t.key == "include_test_data")
            tog.set_value(True).run()
            assert not at.exception
            assert any("含測試" in w.value for w in at.warning)
    finally:
        st.cache_resource.clear()
        c.close()
