"""前台第七輪與後台第五輪（2026.12.15）：分類影響只看本公司、預測不輸出原始值、待辦對帳、時區標示、
平台與企業權限分工。"""
from datetime import timedelta

from casemgr import admin_ops as AO
from casemgr import datascope as DS
from casemgr import insights as IN
from casemgr import management as M
from casemgr import team as TM
from casemgr.mailer import PREVIEW
from casemgr.quotes import approval_history, approve_quote, status_trail

from test_round5 import CFG, TODAY, conn, proposal, quote  # noqa: F401  (fixture)


def _suspect(conn):
    tid, real = proposal(conn, "正式客戶七")
    _, sus = proposal(conn, "（測試）第七輪")
    approve_quote(conn, tid, quote(conn, tid, sus), "主管B", note="例外核准：測試")
    return tid, real, sus


# ---------- 分類影響（第 2 頁、M7-05） ----------

def test_impact_company_only_with_change_column(conn):
    tid, _, sus = _suspect(conn)
    imp = DS.impact(conn, CFG, [sus], "測試", TODAY, tenant_id=tid)
    assert all("平台" not in r["統計範圍"] for r in imp)            # 企業端不透露平台合計
    rows = {r["指標"]: r for r in imp}
    assert rows["正式案件"]["變化"] == "減少 1 件"
    assert rows["可估案件"]["變化"] == "減少 1 件"
    assert rows["預估成交"]["分類後預覽"] == "無法估算"
    assert rows["預估成交"]["變化"] == "缺少可估樣本，無法估算"     # 不用 0 元或負數取代
    assert rows["預估成交"]["幣別"] == "NT$"
    other = conn.execute("SELECT id FROM tenants WHERE id!=? LIMIT 1", (tid,)).fetchone()["id"]
    assert DS.impact(conn, CFG, [sus], "測試", TODAY, tenant_id=other) == []   # 別家看不到這案


# ---------- 預測表（G7-01、G7-02、G7-07） ----------

def test_forecast_has_no_raw_values_and_split_denominator(conn):
    tid, _, _ = _suspect(conn)
    for r in IN.forecast(conn, CFG, tid, TODAY):
        text = " ".join(str(v) for v in r.values())
        assert "None" not in text and "nan" not in text.lower() and "0／0" not in text
        assert r["預估成交"].startswith("無法估算") and "未填預計成交日" in r["預估成交"]
        assert r["總案量"] == r["已填成交日"] + r["未填成交日"]


def test_scenarios_include_and_exclude_suspect(conn):
    tid, _, sus = _suspect(conn)
    exp = M.expected_won(conn, CFG, tid, TODAY)
    with DS.scenario(out_ids=[sus]):
        excl = M.expected_won(conn, CFG, tid, TODAY)
    sc = M.scenarios(exp, excl)
    assert [r["情境"] for r in sc] == list(M.SCENARIOS)
    assert all(r["預估"] is not None and r["排除疑似案後"] is None for r in sc)
    assert "排除疑似案後" not in M.scenarios(exp)[0]


# ---------- 待辦責任與對帳（M7-01、G7-05、S7-02） ----------

def test_todo_reconcile_adds_up_and_splits_admin_wait(conn):
    tid, cid, _ = _suspect(conn)
    conn.execute("INSERT INTO outbox (tenant_id, case_id, dedup_key, send_type, doc_version, status, to_addr, subject,"
                 " actor) VALUES (?,?,?,?,?,?,?,?,?)",
                 (tid, cid, f"{tid}|{cid}|報價|v1", "報價", "v1", PREVIEW, "a@x.example", "報價", "業務B"))
    conn.commit()
    rc = TM.todo_reconcile(conn, CFG, tid, TODAY)
    assert sum(rc["分列"].values()) == rc["全部"] == len(rc["明細"])
    assert rc["分列"]["企業管理者"] >= 1
    assert all("｜" in r["識別碼"] and r["案件負責人"] for r in rc["明細"])
    wl = {r["業務"]: r for r in TM.workload(conn, CFG, tid, TODAY)}
    assert wl["業務B"]["等待他人"] >= 1                              # 等管理者的事項不算個人可執行量
    sales_rows = [r for r in rc["明細"] if r["當前責任"] == "業務" and r["分類"] != "等待回覆"]
    assert sum(r["待辦"] for r in wl.values()) == len(sales_rows)


def test_manual_review_keeps_case_owner(conn):
    from casemgr.report import todo_items
    tid, cid = proposal(conn, "人工核對客戶")
    conn.execute("UPDATE cases SET needs_review=1, owner='業務B' WHERE id=?", (cid,))
    conn.commit()
    t = next(t for t in todo_items(conn, CFG, tid, TODAY) if t["case_id"] == cid and t["事件"] == "人工核對")
    assert t["案件負責人"] == "業務B" and t["責任人"] != "業務B"


# ---------- 時區（G7-04）、影響額語意（G7-09） ----------

def test_approval_times_carry_timezone(conn):
    tid, cid = proposal(conn, "時區客戶")
    approve_quote(conn, tid, quote(conn, tid, cid), "主管B", note="例外核准：測試")
    assert all(h["時間"].endswith("（台北）") and h["時間"].count(":") == 2 for h in approval_history(conn, tid, cid))
    assert all(r["時間"].endswith("（台北）") for r in status_trail(conn, tid, cid))
    assert AO.local_time("2026-12-15 02:32:50", seconds=True) == "2026-12-15 10:32:50（台北）"


def test_escalation_unassessed_amount_not_zero():
    e = M.escalation({"期限": (TODAY - timedelta(days=2)).isoformat(), "金額": None}, TODAY)
    assert "尚未評估" in e["尚缺"] and "NT$ 0" not in e["尚缺"]


# ---------- 平台與企業分工（A5-02、A5-06、A5-11） ----------

def test_platform_quality_checks_show_counts_only(conn):
    tid, _, sus_id = _suspect(conn)
    case_no = conn.execute("SELECT case_no FROM cases WHERE id=?", (sus_id,)).fetchone()[0]
    plat = AO.data_quality_checks(conn)
    assert all(r["說明"] == "" for r in plat)                          # 平台看不到案號
    sus = next(r for r in plat if r["項目"] == "疑似測試案未分類")
    assert sus["結果"] == "1 筆待處理" and "企業" in sus["處理方式"]
    mine = AO.data_quality_checks(conn, tid)
    assert case_no not in str(plat)
    assert case_no in next(r for r in mine if r["項目"] == "疑似測試案未分類")["說明"]   # 企業端列案號
    assert all(r["項目"] != "跨公司共用同一信箱" for r in mine)       # 跨企業檢查只在平台端


def test_platform_overview_has_no_case_volume(conn):
    _suspect(conn)
    ov = AO.overview(conn)
    assert all("案件" not in r and "未結交辦" not in r for r in ov["公司"])
    assert "測試資料" not in AO.TABS_BY_SCOPE["維運"]


def test_todo_summary_uses_checklist_count(conn):
    ov = AO.overview(conn)
    rows = AO.launch_checklist(conn, ov, "dryrun", "測試")
    n_un = sum(r["結果"] == "未檢查" for r in rows)
    item = next(t for t in AO.todo_summary(ov, rows) if "尚未檢查" in t["事項"])
    assert item["事項"].startswith(f"{n_un} 項") and "寄信模式" in item["事項"]
