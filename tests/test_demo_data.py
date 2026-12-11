from datetime import date

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import cases as C
from casemgr import dashboards as D
from casemgr import demo_data as DD
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)
AS_OF = date(2026, 10, 14)


def setup():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    real = C.find_or_create_case(c, tid, "真實客戶", "a@real.example", date(2026, 10, 1), "x").case_id
    return c, tid, real


def test_load_fills_dashboards_and_is_repeatable():
    c, tid, real = setup()
    r = DD.load_demo(c, tid, AS_OF)
    assert r["案件"] == 14 and r["簽約"] == 8 and r["金額"] > 0
    months = D.monthly_won(c, tid, AS_OF)
    assert sum(m["件數"] for m in months) == 8 and sum(m["金額"] for m in months) == r["金額"]
    assert sum(1 for m in months if m["件數"]) >= 4                     # 分散在多個月份
    rank = D.sales_ranking(c, tid)
    assert sum(x["件數"] for x in rank) == 8 and len(rank) == min(8, len(DD._owners(c, tid)))
    funnel = {f["階段"] if "階段" in f else list(f.values())[0]: f for f in D.stage_funnel(c, tid)}
    assert funnel
    again = DD.load_demo(c, tid, AS_OF)
    assert again == r and len(DD.demo_case_ids(c, tid)) == 14         # 重載不重複、結果一致


def test_remove_keeps_real_data():
    c, tid, real = setup()
    DD.load_demo(c, tid, AS_OF)
    assert DD.remove_demo(c, tid) == 14
    assert [r[0] for r in c.execute("SELECT id FROM cases")] == [real]
    assert c.execute("SELECT COUNT(*) FROM quotes").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM events WHERE kind='階段異動'").fetchone()[0] == 0


def test_other_tenant_untouched():
    c, tid, real = setup()
    other = c.execute("SELECT id FROM tenants WHERE id<>? LIMIT 1", (tid,)).fetchone()[0]
    DD.load_demo(c, other, AS_OF)
    DD.load_demo(c, tid, AS_OF)
    DD.remove_demo(c, tid)
    assert len(DD.demo_case_ids(c, other)) == 14


def test_requirements_filled_except_early_stage():
    real_cfg = load_config()
    c = connect(":memory:")
    C.seed_tenants(c, real_cfg)
    for code in ("LY", "NX", "MQ"):
        tid = c.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]
        DD.load_demo(c, tid, AS_OF, real_cfg)
        for cid, stage in c.execute("SELECT id, stage FROM cases WHERE tenant_id=?", (tid,)).fetchall():
            missing = C.missing_items(c, real_cfg, tid, cid)
            if stage == "可行性評估":
                assert 1 <= len(missing) <= 3, (code, missing)
            else:
                assert missing == [], (code, stage, missing)
            for v in C.field_views(c, real_cfg, tid, cid):       # 值都符合欄位型別與選項
                if v.status == "已確認":
                    C._validate_value(v.field, v.confirmed)


def test_demo_quote_matches_formula():
    from casemgr.costing import case_items
    from casemgr.pricing import calculate_quote
    real_cfg = load_config()
    c = connect(":memory:")
    C.seed_tenants(c, real_cfg)
    for code in ("LY", "NX", "MQ"):
        tid = c.execute("SELECT id, industry FROM tenants WHERE code=?", (code,)).fetchone()
        DD.load_demo(c, tid["id"], AS_OF, real_cfg)
        ind = real_cfg.industries[tid["industry"]]
        for q in c.execute("SELECT q.*, k.stage FROM quotes q JOIN cases k ON k.id=q.case_id WHERE k.tenant_id=?",
                           (tid["id"],)).fetchall():
            _, items = case_items(c, real_cfg, tid["id"], q["case_id"])
            r = calculate_quote(items, ind.mgmt_fee_rate, ind.target_margin, ind.min_margin, real_cfg.common.tax_rate)
            assert int(r.total_incl_tax) == q["total_incl_tax"], (code, q["stage"])
