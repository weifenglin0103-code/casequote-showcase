"""工作台、看板、客戶主檔、行事曆與甘特圖的統計。"""
from datetime import date

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import cases as C
from casemgr import dashboards as D
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)
TODAY = date(2026, 10, 14)


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def tid(conn, code):
    return conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]


def new_case(conn, t, company, email, owner, on=date(2026, 10, 1)):
    case_id = C.find_or_create_case(conn, t, company, email, on, owner).case_id
    conn.execute("UPDATE cases SET owner=? WHERE id=?", (owner, case_id))
    conn.commit()
    return case_id


def move(conn, t, case_id, path, at):
    """直接寫入階段異動（略過推進前的資料檢查，只測統計）。"""
    cur = C.get_case(conn, t, case_id)["stage"]
    for to in path:
        conn.execute("UPDATE cases SET stage=? WHERE id=?", (to, case_id))
        conn.execute("INSERT INTO events (tenant_id, case_id, kind, actor, detail, at) VALUES (?,?,?,?,?,?)",
                     (t, case_id, "階段異動", "測試", __import__("json").dumps({"from_stage": cur, "to_stage": to},
                                                                          ensure_ascii=False), at))
        cur = to
    conn.commit()


def add_quote(conn, case_id, total, status="已寄出", version=1):
    conn.execute("INSERT INTO quotes (case_id, version, quote_date, cost, mgmt_fee, suggested_ex_tax, floor_ex_tax,"
                 " price_ex_tax, total_incl_tax, margin, items, required_roles, status, created_by)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (case_id, version, "2026-10-01", 1, 1, 1, 1, total, total, "0.3", "[]", '["業務主管"]', status, "業務A"))
    conn.commit()


def test_funnel_counts_furthest_stage_including_lost(conn):
    t = tid(conn, "lingyue")
    a = new_case(conn, t, "甲公司", "a@jia.example", "業務A")
    b = new_case(conn, t, "乙公司", "b@yi.example", "業務A")
    new_case(conn, t, "丙公司", "c@bing.example", "業務A")
    move(conn, t, a, ["提案", "範圍確認", "議價", "簽約"], "2026-10-10 10:00:00")
    move(conn, t, b, ["提案", C.LOST], "2026-10-11 10:00:00")
    f = {r["階段"]: r for r in D.stage_funnel(conn, t)}
    assert f["可行性評估"]["件數"] == 3
    assert f["提案"]["件數"] == 2 and f["提案"]["轉換率"] == pytest.approx(2 / 3)
    assert f["簽約"]["件數"] == 1


def test_won_amount_month_and_ranking(conn):
    t = tid(conn, "lingyue")
    a = new_case(conn, t, "甲公司", "a@jia.example", "業務A")
    b = new_case(conn, t, "乙公司", "b@yi.example", "主管A")
    add_quote(conn, a, 1_050_000)
    add_quote(conn, b, 210_000, status="待送核")     # 未核准的不算
    move(conn, t, a, ["提案", "範圍確認", "議價", "簽約"], "2026-10-12 09:00:00")
    move(conn, t, b, ["提案", "範圍確認", "議價", "簽約"], "2026-09-20 09:00:00")
    months = {m["月份"]: m for m in D.monthly_won(conn, t, TODAY)}
    assert months["2026-10"] == {"月份": "2026-10", "件數": 1, "金額": 1_050_000}
    assert months["2026-09"]["件數"] == 1 and months["2026-09"]["金額"] == 0
    assert len(months) == 6 and "2026-05" in months
    rank = D.sales_ranking(conn, t)
    assert rank[0]["負責人"] == "業務A" and rank[0]["金額"] == 1_050_000
    k = D.kpis(conn, CFG, t, TODAY)
    assert k["本月成交件數"] == 1 and k["本月成交金額"] == 1_050_000 and k["進行中案件"] == 0


def test_kpis_and_board_scoped_to_owner(conn):
    t = tid(conn, "lingyue")
    new_case(conn, t, "甲公司", "a@jia.example", "業務A")
    new_case(conn, t, "乙公司", "b@yi.example", "主管A")
    assert D.kpis(conn, CFG, t, TODAY, owner="業務A")["進行中案件"] == 1
    assert D.kpis(conn, CFG, t, TODAY)["進行中案件"] == 2
    cols = D.board(conn, CFG, t, TODAY, owner="業務A")
    assert [c["客戶"] for c in cols["可行性評估"]] == ["甲公司"]
    assert set(cols) >= set(C.STAGES + [C.LOST])


def test_followup_overdue_shows_in_workload_calendar_and_gantt(conn):
    t = tid(conn, "lingyue")
    a = new_case(conn, t, "甲公司", "a@jia.example", "業務A")
    C.record_followup(conn, CFG, t, a, date(2026, 10, 2), "業務A")
    load = {r["負責人"]: r for r in D.owner_workload(conn, CFG, t, TODAY)}
    assert load["業務A"]["進行中"] == 1 and load["業務A"]["逾期"] == 1
    ev = D.calendar_events(conn, CFG, t, TODAY, date(2026, 10, 1), date(2026, 10, 31))
    assert ev and ev[0]["事件"] == "補件追問" and ev[0]["日期"] < TODAY
    g = D.gantt_rows(conn, CFG, t, TODAY)
    assert g[0]["逾期"] and g[0]["開始"] == "2026-10-01"
    assert D.kpis(conn, CFG, t, TODAY)["逾期"] == 1


def test_customers_group_by_domain_and_alias(conn):
    t = tid(conn, "lingyue")
    new_case(conn, t, "森果生活百貨股份有限公司", "tsai@senguo.example", "業務A")
    new_case(conn, t, "森果", "lin@senguo.example", "業務A", on=date(2026, 10, 5))
    new_case(conn, t, "個人工作室", "studio@gmail.com", "業務A")
    rows = D.customers(conn, t)
    senguo = next(r for r in rows if r["網域"] == "senguo.example")
    assert senguo["案件數"] == 2 and "lin@senguo.example" in senguo["窗口"]
    gmail = next(r for r in rows if r["客戶"] == "個人工作室")
    assert gmail["網域"] == "" and gmail["案件數"] == 1


def test_week_range():
    assert D.week_range(date(2026, 10, 14)) == (date(2026, 10, 12), date(2026, 10, 18))


def test_notifications_by_role():
    from casemgr import digests as DG
    c, tid = _notif_ctx()
    sales = {"role": "業務", "name": "業務A"}
    mgr = {"role": "業務主管", "name": "主管A"}
    gm = {"role": "總經理", "name": "總經理A"}
    labels = lambda me: {n["label"]: n["count"] for n in D.notifications(c, CFG, tid, me, date(2026, 10, 14))}  # noqa: E731
    s = labels(sales)
    assert s.get("逾期") == 1 and s.get("摘要草稿待確認") == 1 and "來源待歸案" not in s
    m = labels(mgr)
    assert m.get("逾期") == 1 and m.get("來源待歸案") == 1 and "摘要草稿待確認" not in m
    assert "來源待歸案" not in labels(gm)
    assert labels({"role": "業務", "name": "沒案件的人"}) == {}


def _notif_ctx():
    from casemgr import digests as DG
    from casemgr.db import connect
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    cid = C.find_or_create_case(c, tid, "甲公司", "a@jia.example", date(2026, 10, 1), "業務A").case_id
    c.execute("UPDATE cases SET owner='業務A' WHERE id=?", (cid,))
    c.commit()
    C.record_followup(c, CFG, tid, cid, date(2026, 10, 2), "業務A")
    DG.add_digest(c, tid, cid, "業務A", "t", "x")
    C.register_source(c, tid, None, "客戶來信", date(2026, 10, 13), "沒歸案的信", ref="M9")
    return c, tid
