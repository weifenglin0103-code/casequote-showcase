"""後台第二輪試用（2026.12.15）第二批：帳號統計核對、服務四級狀態、上線健檢、環境與寄信模式標示。"""
from pathlib import Path

import pytest

from casemgr import admin_ops as AO
from casemgr import app_settings as AS
from casemgr import auth as A
from casemgr import cases as C
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(Path(__file__).resolve().parent / "fixtures" / "config")
PW = "Pw-admin-round2!"


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def open_account(c, name, user):
    row = c.execute("SELECT id, tenant_id FROM staff WHERE name=?", (name,)).fetchone()
    A.register(c, row["tenant_id"], name, user, PW, open_registration=True)
    A.approve_account(c, row["id"], user)
    return row


def test_company_totals_match_active_tab(conn):
    """已開通分頁有人時，公司總覽不能是 0（A2-01 根因：狀態值寫錯）。"""
    open_account(conn, "業務A", "sales.a")
    open_account(conn, "業務B", "sales.b")
    ov = AO.overview(conn)
    total = next(r for r in ov["公司"] if r["公司"] == "合計")
    assert total["已開通"] == len(A.list_accounts(conn, A.ACTIVE)) == 2
    assert ov["帳號核對"]["一致"] and "一致" in ov["帳號核對"]["說明"]


def test_reconcile_explains_difference(conn):
    row = open_account(conn, "業務A", "sales.a")
    open_account(conn, "業務B", "sales.b")
    conn.execute("UPDATE staff SET active=0 WHERE id=?", (row["id"],))      # 離職但帳號沒停
    conn.commit()
    ac = AO.account_reconcile(conn)
    assert ac["名單筆數"] == 2 and ac["公司合計"] == 1 and ac["差額"] == 1 and not ac["一致"]
    assert ac["差額明細"][0]["帳號"] == "sales.a" and "離職" in ac["差額明細"][0]["原因"]
    assert any(t["分頁"] == "已開通" for t in AO.todo_summary(AO.overview(conn)))


def test_service_four_states_and_mailbox(conn):
    AO.record_check(conn, "Gemini", False, "401")
    sv = AO.service_states(conn, {"Supabase": False})
    assert sv["Supabase"]["狀態"] == "設定不完整"
    assert sv["Gemini"]["狀態"] == "異常"
    assert sv["帳號同步"]["狀態"] == "未檢查" and sv["備份還原演練"]["狀態"] == "未檢查"
    ov = AO.overview(conn, {"Supabase": False}, mailboxes={})
    boxes = [r for r in ov["公司"] if r["公司"] != "合計"]
    assert boxes and all(r["收信"] == "設定不完整" for r in boxes)
    assert ov["狀態統計"]["設定不完整"] >= len(boxes) + 1
    items = " ".join(t["事項"] for t in AO.todo_summary(ov))
    assert f"{len(boxes)} 家公司收信設定不完整" in items and "尚未檢查" in items


def test_launch_checklist_never_passes_unchecked(conn):
    ov = AO.overview(conn)
    rows = AO.launch_checklist(conn, ov, "dryrun", "展示")
    by = {r["項目"]: r["結果"] for r in rows}
    assert by["資料庫連線（Supabase）"] == "未檢查" and by["備份還原演練"] == "未檢查"
    assert by["寄信模式"] == "未檢查" and by["權限：至少一位管理者可登入"] == "未通過"
    assert all(r["處理方式"] for r in rows if r["結果"] != "通過")
    AO.record_check(conn, "Supabase", True, "ok")
    by = {r["項目"]: r["結果"] for r in AO.launch_checklist(conn, AO.overview(conn), "dryrun", "展示", True)}
    assert by["資料庫連線（Supabase）"] == "通過" and by["權限：至少一位管理者可登入"] == "通過"


def test_environment_label(conn, monkeypatch):
    monkeypatch.setenv("MAIL_MODE", "dryrun")
    e = AS.environment(conn, None, True)
    assert e["環境"] == "展示" and "不會寄出" in e["標籤"] and not e["真實客戶"]
    assert AS.environment(conn, "正式", True)["環境"] == "正式"
    assert AS.environment(conn, None, False)["環境"] == "正式"
    AO.set_maintenance(conn, True, "收信", "18:00", "管理者")
    assert AS.environment(conn, "正式", False)["環境"] == "維護"


def test_admin_overview_ui(tmp_path, monkeypatch):
    st = pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    db = tmp_path / "a.db"
    monkeypatch.setenv("CASEMGR_DB", str(db))
    monkeypatch.delenv("CASEMGR_CONFIG", raising=False)       # 用正式設定檔（公司管理頁需要信箱網域欄）
    monkeypatch.setenv("MAIL_MODE", "dryrun")
    c = connect(db)
    real = load_config(Path(__file__).resolve().parent.parent / "config")
    C.seed_tenants(c, real)
    first = c.execute("SELECT name FROM staff ORDER BY id LIMIT 1").fetchone()["name"]
    open_account(c, first, "first.user")
    c.commit()
    c.close()
    monkeypatch.setenv("TEST_ADMIN_HASH", A.hash_password(PW))

    def page():
        import os
        from casemgr.login_page import render_admin
        from casemgr.runtime import get_conn
        render_admin(get_conn(), os.environ["TEST_ADMIN_HASH"])

    st.cache_resource.clear()
    try:
        at = AppTest.from_function(page, default_timeout=90)
        at.run()
        next(x for x in at.text_input if x.label == "管理者密碼").input(PW)
        next(b for b in at.button if b.label == "驗證管理者").click().run()
        assert not at.exception, at.exception
        text = " ".join(str(m.value) for m in at.markdown) + " ".join(str(m.value) for m in at.caption)
        assert "需要處理" in text and "設定不完整" in text
        nav = [b.key for b in at.button if (b.key or "").startswith("anav_")]
        assert {"anav_總覽", "anav_公司管理", "anav_已開通", "anav_系統狀態", "anav_維運", "anav_操作稽核",
                "anav_服務方案", "anav_技術支援"} <= set(nav)
        for k in nav:                       # 左側導覽每一頁都能開啟
            next(b for b in at.button if b.key == k).click().run()
            assert not at.exception, (k, at.exception)
        assert at.session_state["admin_section"] == nav[-1].removeprefix("anav_")
        assert any("平台管理中心" in str(t.value) for t in at.title)
    finally:
        st.cache_resource.clear()
