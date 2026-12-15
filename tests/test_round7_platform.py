"""後台第五輪 A5：平台與企業權限分工、授權矩陣、資料層隔離（第 13–16 頁）。"""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from casemgr import admin_ops as AO
from casemgr import auth as A
from casemgr import cases as C
from casemgr import datascope as DS
from casemgr import invites as I
from casemgr import platform_policy as PP
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.report import todo_items
from casemgr.search import search_cases

CFG = load_config(Path(__file__).resolve().parent / "fixtures" / "config")
TODAY = date(2026, 10, 14)
PW = "Pw-round7-platform!"


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def tid(conn, code):
    return conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]


def staff(conn, name):
    return conn.execute("SELECT * FROM staff WHERE name=?", (name,)).fetchone()


def me(conn, name):
    r = staff(conn, name)
    return {"tenant_id": r["tenant_id"], "role": r["role"], "name": r["name"]}


def open_account(conn, name, user):
    r = staff(conn, name)
    A.register(conn, r["tenant_id"], name, user, PW, open_registration=True)
    A.approve_account(conn, r["id"], user)


def new_case(conn, t, company):
    return C.find_or_create_case(conn, t, company, f"x@{abs(hash(company)) % 10**8}.example", TODAY, "x").case_id


# ---------- 席次與服務方案（A5-04、A5-17） ----------

def test_seat_limit_blocks_new_accounts_but_not_password_reset(conn):
    a = tid(conn, "lingyue")
    open_account(conn, "業務A", "sales.a")
    PP.set_plan(conn, a, "標準", 1, "服務中", None, "平台甲")
    assert PP.seats(conn, a) == {"已用": 1, "上限": 1, "剩餘": 0, "說明": "已用 1／1 席"}
    r = staff(conn, "主管A")
    A.register(conn, a, "主管A", "mgr.a", PW, open_registration=True)
    with pytest.raises(C.CaseError, match="席次已滿"):
        A.approve_account(conn, r["id"], "mgr.a")
    code, _ = I.issue_invite(conn, staff(conn, "業務A")["id"], {"admin": True, "name": "平台甲"})
    I.redeem_invite(conn, "sales-a@test.example", code, "Another-pass-123!")   # 重設密碼不佔席次


def test_pause_service_blocks_login_keeps_data(conn):
    a = tid(conn, "lingyue")
    open_account(conn, "業務A", "sales.a")
    cid = new_case(conn, a, "暫停客戶")
    sess = A.authenticate(conn, "sales.a", PW)
    with pytest.raises(C.CaseError, match="原因"):
        PP.set_plan(conn, a, "標準", None, "暫停", None, "平台甲", "")
    PP.set_plan(conn, a, "標準", None, "暫停", None, "平台甲", "合約到期未續約")
    assert A.current_user(conn, sess) is None
    with pytest.raises(C.CaseError, match="暫停"):
        A.authenticate(conn, "sales.a", PW)
    assert staff(conn, "業務A")["account_status"] == A.ACTIVE                   # 員工資料不動
    assert conn.execute("SELECT 1 FROM cases WHERE id=?", (cid,)).fetchone()
    PP.set_plan(conn, a, "標準", None, "服務中", None, "平台甲")
    assert A.authenticate(conn, "sales.a", PW)["name"] == "業務A"
    PP.set_plan(conn, a, "標準", None, "服務中", date(2020, 1, 1), "平台甲")
    assert PP.plan(conn, a)["狀態"] == "已到期"


# ---------- 臨時技術支援（A5-07、A5-08） ----------

def test_grant_rules_scope_expiry_and_revoke(conn):
    a, b = tid(conn, "lingyue"), tid(conn, "nixi")
    new_case(conn, a, "支援客戶")
    plat = {"kind": "platform", "name": "平台甲", "scope": "維運"}
    with pytest.raises(C.CaseError):
        PP.create_grant(conn, a, me(conn, "業務A"), "平台甲", "查問題", PP.DATA_SCOPES[0])        # 業務不能核准
    with pytest.raises(C.CaseError):
        PP.create_grant(conn, a, me(conn, "總經理B"), "平台甲", "查問題", PP.DATA_SCOPES[0])      # 別家不能核准
    with pytest.raises(C.CaseError):
        PP.create_grant(conn, a, me(conn, "總經理A"), "平台甲", "查問題", PP.DATA_SCOPES[0], "讀寫")
    with pytest.raises(C.CaseError):
        PP.create_grant(conn, a, me(conn, "總經理A"), "平台甲", "查問題", PP.DATA_SCOPES[0], days=30)
    assert PP.authorize(conn, plat, a, "讀取")[0] is False                                     # 預設無權
    now = datetime.now(timezone.utc)
    gid = PP.create_grant(conn, a, me(conn, "總經理A"), "平台甲", "PDF 缺字", PP.DATA_SCOPES[0], days=1, now=now)
    assert PP.authorize(conn, plat, a, "讀取")[0] is True
    assert PP.authorize(conn, plat, a, "匯出")[0] is False                                     # 唯讀不含匯出
    assert PP.authorize(conn, plat, a, "寫入")[0] is False                                     # 平台永遠不能寫
    assert PP.authorize(conn, plat, b, "讀取")[0] is False                                     # 不能擴到別家
    assert PP.authorize(conn, {**plat, "name": "平台乙"}, a, "讀取")[0] is False               # 只給指定人員
    rows = PP.support_view(conn, plat, a)
    assert rows and set(rows[0]) == {"案號", "階段", "更新時間"}                                # 不含客戶與金額
    assert PP.authorize(conn, plat, a, "讀取", now + timedelta(days=2))[0] is False            # 到期自動失效
    PP.revoke_grant(conn, a, gid, me(conn, "主管A"))
    assert PP.authorize(conn, plat, a, "讀取")[0] is False
    log = PP.support_log(conn, a)
    assert any(r["結果"].startswith("成功") for r in log) and any(r["結果"].startswith("拒絕") for r in log)
    assert all("支援客戶" not in str(r) for r in log)                                         # 紀錄不複製內容
    assert all(r["公司"] == "霓汐活動製作" for r in PP.support_log(conn, b))                 # 企業只看自己的紀錄
    assert conn.execute("SELECT COUNT(*) FROM admin_events WHERE kind='授權拒絕'").fetchone()[0] >= 4


# ---------- 後端授權矩陣（A5-01、A5-09） ----------

@pytest.mark.parametrize("actor,op,ok", [
    ({"kind": "staff", "tenant_id": 1, "role": "業務", "name": "業務A"}, "讀取", True),
    ({"kind": "staff", "tenant_id": 1, "role": "業務", "name": "業務A"}, "寫入", True),
    ({"kind": "staff", "tenant_id": 1, "role": "業務", "name": "業務A"}, "匯出", False),
    ({"kind": "staff", "tenant_id": 1, "role": "總經理", "name": "總經理A"}, "匯出", True),
    ({"kind": "staff", "tenant_id": 2, "role": "總經理", "name": "總經理B"}, "讀取", False),
    ({"kind": "staff", "tenant_id": 1, "role": "總經理", "name": "總經理A"}, "背景工作", False),
    ({"kind": "system", "tenant_id": 1}, "背景工作", True),
    ({"kind": "system", "tenant_id": 2}, "背景工作", False),
    ({"kind": "platform", "name": "平台主管理者", "scope": "平台"}, "讀取", False),
    ({"kind": "platform", "name": "平台主管理者", "scope": "平台"}, "寫入", False),
    ({"kind": "unknown"}, "讀取", False),
])
def test_authorization_matrix(conn, actor, op, ok):
    assert PP.authorize(conn, actor, 1, op)[0] is ok
    if not ok:
        assert conn.execute("SELECT COUNT(*) FROM admin_events WHERE kind='授權拒絕'").fetchone()[0] == 1


def test_two_enterprises_see_only_their_own(conn):
    """第 16 頁：分別登入兩家企業，以測試資料核對清單、搜尋與待辦的可見範圍。"""
    a, b = tid(conn, "lingyue"), tid(conn, "nixi")
    open_account(conn, "主管A", "mgr.a")
    open_account(conn, "主管B", "mgr.b")
    ca, cb = new_case(conn, a, "甲方獨有客戶"), new_case(conn, b, "乙方獨有客戶")
    ua, ub = A.authenticate(conn, "mgr.a", PW), A.authenticate(conn, "mgr.b", PW)
    for u, mine, other in ((ua, ca, cb), (ub, cb, ca)):
        t = u["tenant_id"]
        ids = {r["id"] for r in DS.listing(conn, t)}
        assert mine in ids and other not in ids
        assert {r["case_id"] for r in todo_items(conn, CFG, t, TODAY)} <= {mine}
        assert [r["id"] for r in search_cases(conn, t, "獨有客戶")] == [mine]
        with pytest.raises(C.CaseError):
            C.get_case(conn, t, other)                                                     # 寫入路徑也取不到別家案件


# ---------- 資料層隔離（A5-10） ----------

def test_isolation_audit_on_copy(conn):
    a, b = tid(conn, "lingyue"), tid(conn, "nixi")
    ca = new_case(conn, a, "隔離客戶")
    res = PP.isolation_audit(conn)
    assert all(r["結果"] == "通過" for r in res), [r for r in res if r["結果"] != "通過"]
    before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    conn.execute("INSERT INTO events (tenant_id, case_id, kind, actor) VALUES (?,?,?,?)", (b, ca, "錯置", "x"))
    conn.commit()
    bad = {r["檢查"]: r for r in PP.isolation_audit(conn)}
    assert bad["跨企業的資料關聯"]["結果"] == "未通過"
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before + 1          # 檢查不改正式資料


# ---------- 稽核分頁（A5-19）、效能（A5-18）、首頁（A5-06） ----------

def test_platform_audit_pages_beyond_500(conn):
    for i in range(620):
        AO.syslog(conn, "調整服務方案", "平台甲", i=i)
    log_event = C.log_event
    log_event(conn, 1, None, "登入成功", "業務A")                                            # 企業日誌不進平台稽核
    conn.commit()
    p1 = AO.platform_audit(conn, per_page=200)
    assert p1["總筆數"] == 620 and p1["頁數"] == 4
    p4 = AO.platform_audit(conn, page=4, per_page=200)
    assert len(p4["資料"]) == 20 and all(r["動作"] != "登入成功" for r in p4["資料"])


def test_perf_and_overview_seats(conn):
    for ms in (100, 200, 300, 4000):
        PP.record_perf(conn, "工作台", ms, "abc123")
    s = PP.perf_summary(conn)[0]
    assert s["次數"] == 4 and s["中位數（毫秒）"] == 300 and s["最新版本"] == "abc123"
    row = AO.overview(conn)["公司"][0]
    assert "席次" in row and "服務" in row and "案件" not in row


# ---------- 自動隔離檢查（A5-10 上線後每天執行） ----------

def test_isolation_runs_daily_and_reports_in_checklist(conn):
    from casemgr import autorun as AUTO
    now = datetime(2026, 12, 15, 8, tzinfo=timezone.utc)
    assert AUTO.run_isolation(conn, now) is True
    assert AUTO.run_isolation(conn, now) is None                                          # 同一天只跑一次
    assert AO.last_check(conn, "資料隔離")["狀態"] == "正常"
    row = next(r for r in AO.launch_checklist(conn, AO.overview(conn), "dryrun", "測試") if r["項目"] == "資料隔離")
    assert row["結果"] == "通過"
    a, b = tid(conn, "lingyue"), tid(conn, "nixi")
    ca = new_case(conn, a, "錯置客戶")
    conn.execute("INSERT INTO events (tenant_id, case_id, kind, actor) VALUES (?,?,?,?)", (b, ca, "錯置", "x"))
    conn.commit()
    assert AUTO.run_isolation(conn, now + timedelta(days=1)) is False
    assert AO.incidents(conn, True)                                                       # 未通過自動開異常
    assert "資料隔離" in AO.HEALTH_ITEMS
