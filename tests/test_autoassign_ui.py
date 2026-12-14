"""待歸案畫面的建議顯示與一鍵採用（Streamlit AppTest，用暫存資料庫與測試設定，不碰正式資料）。"""
import os
from datetime import date
from pathlib import Path

import pytest

st = pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

from casemgr import auth as A
from casemgr import cases as C
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.ingest import ingest_file, unassigned_sources

REPO = Path(__file__).resolve().parent.parent
FIX = REPO / "tests" / "fixtures" / "config"
CFG = load_config(FIX)
PW = "correct-horse-9"


def _eml(frm, subject, body):
    return (f"From: {frm}\nTo: sales@lingyue.example\nSubject: {subject}\nDate: Thu, 01 Oct 2026 10:00:00 +0800\n"
            f"Message-ID: <{abs(hash(subject + body))}@x>\nContent-Type: text/plain; charset=utf-8\n\n{body}\n").encode()


@pytest.fixture
def app(tmp_path, monkeypatch):
    db = tmp_path / "ui.db"
    monkeypatch.setenv("CASEMGR_DB", str(db))
    monkeypatch.setenv("CASEMGR_CONFIG", str(FIX))
    monkeypatch.setenv("CASEMGR_REGISTRATION", "open")
    monkeypatch.setenv("MAIL_MODE", "dryrun")
    monkeypatch.delenv("CASEMGR_ADMIN_PASSWORD_HASH", raising=False)
    conn = connect(db)
    C.seed_tenants(conn, CFG)
    t = conn.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    nx = conn.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]
    C.find_or_create_case(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example", date(2026, 10, 5), "x")
    conn.execute("UPDATE cases SET owner='業務A' WHERE tenant_id=?", (t,))   # 業務登入只看得到自己負責的案件
    conn.commit()
    C.find_or_create_case(conn, nx, "青禾基金會", "a@qinghe.example", date(2026, 10, 5), "x")
    base = date(2026, 10, 14)
    ingest_file(conn, CFG, t, "筆記_佑廷_1007.txt", "10/7 跟暖丘梁小姐補問\n合約先簽 6 個月".encode(), "業務A", base_date=base)
    ingest_file(conn, CFG, t, "筆記_佑廷_1008.txt", "今天沒有特別事項".encode(), "業務A", base_date=base)
    ingest_file(conn, CFG, t, "new.eml", _eml("許 <hsu@beichen.example>", "裝修", "想詢問客服委外。\n\n北辰牙醫診所 許立文"), "業務A")
    ingest_file(conn, CFG, t, "ok.eml", _eml("梁 <liang@nuanqiu.example>", "補充", "預算不變"), "業務A")   # high：自動歸入，不會待歸案
    ingest_file(conn, CFG, nx, "筆記_測_1005.txt", "暖丘寵物用品有限公司來電".encode(), "業務B", base_date=base)  # 別家公司的待歸案
    staff = conn.execute("SELECT id FROM staff WHERE tenant_id=? AND name='業務A'", (t,)).fetchone()["id"]
    A.register(conn, t, "業務A", "sales.a", PW, open_registration=True)
    A.approve_account(conn, staff, "sales.a")
    conn.commit()
    st.cache_resource.clear()
    yield conn, t
    st.cache_resource.clear()
    conn.close()


def _login(at):
    entry = next((b for b in at.button if b.label == "員工登入"), None)   # 舊版入口頁；新版直接顯示登入表單
    if entry is not None:
        entry.click().run()
    next(x for x in at.text_input if x.label in ("帳號", "公司信箱或帳號")).input("sales.a")
    next(x for x in at.text_input if x.label == "密碼").input(PW)
    next(b for b in at.button if b.label == "登入").click().run()


def _open_page(at):
    next(b for b in at.button if b.key == "nav_批次匯入與歸案").click().run()


def _start():
    at = AppTest.from_file(str(REPO / "app.py"), default_timeout=60)
    at.run()
    _login(at)
    _open_page(at)
    return at


def test_pending_page_shows_suggestions_without_error(app):
    conn, t = app
    assert len(unassigned_sources(conn, t)) == 3       # high 那封已自動歸入
    at = _start()
    assert not at.exception
    captions = " ".join(c.value for c in list(at.caption) + list(at.text))   # 原因改用純文字（st.text）顯示
    assert "建議信心" in " ".join(m.value for m in at.markdown)
    assert "簡稱" in captions and "北辰牙醫診所" in captions
    assert "青禾" not in captions                                          # 別家公司的案件與來源看不到
    assert any(e.label.startswith("【中】") for e in at.expander)          # 標題直接顯示信心
    labels = [b.label for b in at.button]
    assert any(l.startswith("採用建議：歸入") for l in labels)
    assert any(l.startswith("採用建議：建立新案件") for l in labels)
    # create_new：預設切到「建立新案件」，公司與信箱已預填
    assert any(i.value == "北辰牙醫診所" for i in at.text_input if i.label == "客戶公司")
    assert any(i.value == "hsu@beichen.example" for i in at.text_input if i.label.startswith("登記信箱"))


def test_one_click_confirm_assigns_and_low_stays_manual(app):
    conn, t = app
    at = _start()
    next(b for b in at.button if b.label.startswith("採用建議：歸入")).click().run()
    assert not at.exception
    assert len(unassigned_sources(conn, t)) == 2
    row = conn.execute("SELECT s.case_id, c.company_name FROM sources s JOIN cases c ON c.id=s.case_id"
                       " WHERE s.ref='筆記_佑廷_1007.txt'").fetchone()
    assert row["company_name"] == "暖丘寵物用品有限公司"
    ev = conn.execute("SELECT actor FROM events WHERE kind='來源歸案' ORDER BY id DESC").fetchone()
    assert ev["actor"] == "業務A"                      # 人工確認記在操作者名下，不是「系統自動」
    next(b for b in at.button if b.label.startswith("採用建議：建立新案件")).click().run()
    assert not at.exception
    assert conn.execute("SELECT contact_email FROM cases WHERE company_name='北辰牙醫診所'").fetchone()[0] == "hsu@beichen.example"
    left = unassigned_sources(conn, t)
    assert [r["ref"] for r in left] == ["筆記_佑廷_1008.txt"]   # low 仍待歸案，沒有被動到
    _open_page(at)
    assert not at.exception and not any(b.label.startswith("採用建議") for b in at.button)
    assert any(r.label == "歸案方式" for r in at.radio)          # 原本的手動流程還在


def test_unassign_from_case_page_and_markdown_safety(app):
    conn, t = app
    # 1. 別有用心的公司名：畫面上不得出現可被渲染成連結或圖片的 Markdown
    evil = "![x](https://evil.example/a.png) [點我](https://evil.example)"
    C.find_or_create_case(conn, t, evil, "evil@evil.example", date(2026, 10, 5), "x")
    ingest_file(conn, CFG, t, "e.eml", _eml("x <evil@evil.example>", "補充", "預算不變 評估中"), "業務A")
    at = _start()
    assert not at.exception
    shown = [b.label for b in at.button] + [e.label for e in at.expander] + [m.value for m in at.markdown]
    assert not any("](" in x or "![" in x for x in shown)
    # 2. 案件頁：自動歸入的來源有標示，按「解除歸案」後回到待歸案
    cid = conn.execute("SELECT id FROM cases WHERE company_name='暖丘寵物用品有限公司'").fetchone()[0]
    next(b for b in at.sidebar.button if b.key == "nav_需求確認與補件").click().run() if any(
        b.key == "nav_需求確認與補件" for b in at.sidebar.button) else next(
        b for b in at.button if b.key == "nav_需求確認與補件").click().run()
    assert not at.exception
    pick = next((s for s in at.selectbox if s.key == "rq"), None) or next((s for s in at.selectbox if "案件" in s.label), None)
    if pick is not None:
        pick.select_index(next(i for i, o in enumerate(pick.options) if "暖丘" in str(o))).run()
    texts = " ".join(x.value for x in at.text)
    assert "系統自動歸入" in texts
    btn = next(b for b in at.button if b.label == "解除歸案")
    assert btn.disabled                                    # 要先勾選確認才能按
    next(c for c in at.checkbox if c.label.startswith("確認要解除")).check().run()
    next(b for b in at.button if b.label == "解除歸案").click().run()
    assert not at.exception
    assert any(r["ref"] == "ok.eml" for r in unassigned_sources(conn, t))
    assert conn.execute("SELECT 1 FROM events WHERE kind='撤銷歸案' AND actor='業務A'").fetchone()


def test_round3_redo_warning_cache_and_confirm_text(app):
    from casemgr.ingest import unassign_source
    conn, t = app
    at = _start()
    assert not at.exception
    # 建議暫存在 session：key 含公司 ID，且不會每次重繪重算
    cache = at.session_state["_aa_cache"]
    assert cache and all(k[0] == t for k in cache)
    # 對「簡稱」那份來源按一鍵採用，再到案件頁解除歸案（確認文字要提醒候選值會被刪除）
    next(b for b in at.button if b.label.startswith("採用建議：歸入")).click().run()
    cid = conn.execute("SELECT id FROM cases WHERE company_name='暖丘寵物用品有限公司'").fetchone()[0]
    sid = conn.execute("SELECT id FROM sources WHERE ref='筆記_佑廷_1007.txt'").fetchone()[0]
    next(b for b in at.button if b.key == "nav_需求確認與補件").click().run()
    pick = next(s for s in at.selectbox if s.key == "rq")
    pick.select_index(next(i for i, o in enumerate(pick.options) if "暖丘" in str(o))).run()
    label = next(c.label for c in at.checkbox if c.key == f"uok{sid}")
    assert "尚未被需求確認採用的候選值會被刪除" in label
    next(c for c in at.checkbox if c.key == f"uok{sid}").check().run()
    next(b for b in at.button if b.key == f"ub{sid}").click().run()
    assert any(r["id"] == sid for r in unassigned_sources(conn, t))
    # 再回待歸案：曾被解除歸案 → 警告、次要色按鈕、勾選前不能按
    next(b for b in at.button if b.key == "nav_批次匯入與歸案").click().run()
    assert not at.exception
    assert any("曾被解除歸案" in w.value for w in at.warning)
    btn = next(b for b in at.button if b.key == f"ad{sid}")
    assert btn.disabled and btn.proto.type == "secondary"
    next(c for c in at.checkbox if c.key == f"rk{sid}").check().run()
    assert not next(b for b in at.button if b.key == f"ad{sid}").disabled
    assert unassigned_sources(conn, t)    # 還沒按，仍待歸案
