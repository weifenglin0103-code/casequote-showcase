"""前台第四輪試用（2026.12.15）第四批：主管與總經理的決策合併、金額定義、交辦檢查與草稿、經營預測與成效。"""
from datetime import date, timedelta

import pytest

from casemgr import assignments as AS
from casemgr import cases as C
from casemgr import management as M
from test_round4 import CFG, TODAY, approve_all, conn, nixi, proposal, quote  # noqa: F401

GM = {"name": "總經理B", "role": "總經理"}
MGR = {"name": "主管B", "role": "業務主管"}


def rows(case_id, *kinds, amt=(100, 300)):
    return [{"case_id": case_id, "類型": k, "案號": "X-1", "客戶": "甲", "原因": f"{k}原因", "金額": a, "期限": d,
             "嚴重度": s, "金額意義": f"依據{a}"}
            for k, a, d, s in zip(kinds, amt, ("2026-10-20", "2026-10-16"), (2, 3))]


def test_merge_same_case_keeps_reasons_and_max_amount():
    items = rows(1, "案件停滯", "未排跟進") + [{"case_id": 2, "類型": "待我核准", "案號": "X-2", "客戶": "乙",
                                             "原因": "v1", "金額": 50, "期限": "", "嚴重度": 3}]
    merged = M.merge_by_case(items)
    assert len(merged) == 2
    m = merged[0]
    assert m["項目數"] == 2 and "案件停滯原因" in m["原因"] and "未排跟進原因" in m["原因"]
    assert m["金額"] == 300 and m["期限"] == "2026-10-16" and m["嚴重度"] == 3 and m["類型"] == "案件停滯、未排跟進"
    cs = M.count_summary(items)
    assert cs == {"事項筆數": 3, "案件數": 2, "非案件事項": 0}
    ra = M.risk_amount(items)
    assert ra["去重金額"] == 350 and ra["未去重加總"] == 450 and ra["案件數"] == 2


def test_amount_meaning_separates_budget_quote_impact(conn):
    tid, cid = proposal(conn, "金額客戶")
    assert M.amount_meaning(conn, {"金額": 0, "類型": "x"}) == "無金額"
    assert M.amount_meaning(conn, {"金額": 5, "類型": "高價值複合風險", "原因": "尚無報價（以客戶預算估）",
                                   "case_id": cid}).startswith("客戶預算")
    assert M.amount_meaning(conn, {"金額": 5, "類型": "風險逾期升級", "case_id": cid}) == "交辦登記的影響金額"
    approve_all(conn, tid, quote(conn, tid, cid))
    assert "已核准、未寄出" in M.amount_meaning(conn, {"金額": 5, "類型": "案件停滯", "case_id": cid})


def test_gm_tiers_and_options(conn):
    tid, cid = proposal(conn, "升級客戶")
    aid = AS.create(conn, tid, cid, "風險", "大客戶流失風險", "業務B", TODAY - timedelta(days=3), "主管B", "業務主管")
    assert aid
    items = M.decision_list(conn, CFG, tid, GM, TODAY)
    esc = [d for d in items if d["類型"] == "風險逾期升級"]
    assert esc and esc[0]["層級"] == "重大異常" and esc[0]["決策選項"] == list(M.GM_OPTIONS)
    assert {d["層級"] for d in items} <= set(M.GM_TIERS)
    assert all("金額意義" in d for d in items)


def test_assignment_existing_check_amend_and_draft(conn):
    tid, cid = proposal(conn, "交辦客戶")
    aid = AS.create(conn, tid, cid, "交辦", "說明停滯原因", "業務B", TODAY + timedelta(days=3), "主管B", "業務主管")
    ex = AS.open_for_case(conn, tid, cid)
    assert [e["id"] for e in ex] == [aid]
    with pytest.raises(C.CaseError):
        AS.create(conn, tid, cid, "交辦", "再交辦一次", "業務B", TODAY + timedelta(days=3), "主管B", "業務主管")
    AS.amend(conn, tid, aid, "主管B", "業務主管", "也請附上客戶預算", TODAY + timedelta(days=1))
    a = AS.get(conn, tid, aid)
    assert "也請附上客戶預算" in a["detail"] and a["due_on"] == (TODAY + timedelta(days=1)).isoformat()
    assert any(h["動作"] == "補充" for h in AS.history(conn, aid))
    with pytest.raises(C.CaseError):
        AS.amend(conn, tid, aid, "業務B", "業務", "x")
    ch = AS.due_choices(TODAY, 3)
    assert ch[0][1] == TODAY and ch[0][0].startswith("今天")
    assert AS.due_choices(TODAY, 1)[0][1] == TODAY + timedelta(days=1)
    d = AS.draft_text({"類型": "案件停滯", "原因": "10 天沒有更新", "金額": 500000, "金額意義": "最新報價含稅"},
                      TODAY + timedelta(days=2))
    assert "停滯原因" in d["title"] and "預期成果" in d["detail"] and "回報期限：2026-10-16" in d["detail"]
    assert "NT$ 500,000" in d["detail"]


def test_forecast_completeness_followup_funnel_effect(conn):
    tid, c1 = proposal(conn, "預測甲")
    _, c2 = proposal(conn, "預測乙", budget=2_000_000)
    approve_all(conn, tid, quote(conn, tid, c1))
    conn.execute("UPDATE cases SET expected_close_on='2026-11-01' WHERE id=?", (c1,))
    conn.commit()
    fc = M.forecast_completeness(conn, CFG, tid, TODAY)
    assert fc["進行中"] >= 2 and fc["缺報價"] >= 1 and any(r["case_id"] == c2 for r in fc["缺漏案件"])
    fr = M.followup_rate(conn, CFG, tid, TODAY)
    assert fr["高價值案件"] >= 1 and any(r["case_id"] == c2 for r in fr["未排"])
    conn.execute("UPDATE cases SET next_followup_on=? WHERE id=?", ((TODAY + timedelta(days=2)).isoformat(), c2))
    conn.commit()
    assert all(r["case_id"] != c2 for r in M.followup_rate(conn, CFG, tid, TODAY)["未排"])
    fn = {r["階段"]: r for r in M.quote_funnel(conn, tid)}
    assert fn["已核准"]["件數"] == 1 and fn["已核准"]["含稅金額"] > 0 and "簽約" in fn
    a1 = AS.create(conn, tid, c1, "交辦", "回報", "業務B", TODAY - timedelta(days=1), "主管B", "業務主管")
    AS.report(conn, tid, a1, "業務B", "已聯絡")
    ae = M.assignment_effect(conn, tid, date.today())
    assert ae["交辦數"] == 1 and ae["逾期率%"] == 100 and ae["負責人"][0]["負責人"] == "業務B"
