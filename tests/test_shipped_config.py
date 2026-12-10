"""正式設定（config/）直接讀題目素材：三份產業設定 XLSX 與試用客戶設定 XLSX。"""
from datetime import date
from decimal import Decimal

import pytest

from casemgr import cases as C
from casemgr.config import load_config, pending_items
from casemgr.costing import compute_items, compute_scope
from casemgr.db import connect
from casemgr.pricing import calculate_quote, required_approvals

CFG = load_config()
EV, RE, CC = CFG.industries["活動製作"], CFG.industries["裝潢"], CFG.industries["客服委外"]


def quote(ind, values):
    _, items = compute_items(ind, values)
    return items, calculate_quote(items, ind.mgmt_fee_rate, ind.target_margin, ind.min_margin)


def test_tenants_and_staff_from_xlsx():
    assert [(t["code"], t["name"], t["industry"]) for t in CFG.tenants] == [
        ("LY", "聆悅客服管理", "客服委外"), ("NX", "霓汐活動製作", "活動製作"), ("MQ", "木七空間設計", "裝潢")]
    for t in CFG.tenants:
        roles = [s["role"] for s in t["staff"]]
        assert roles.count("總經理") == 1 and roles.count("業務主管") == 1 and roles.count("業務") == 3
        assert all(s["email"].endswith("@" + t["email_domain"]) for s in t["staff"])


def test_transcript_values():
    assert str(CFG.common.tax_rate) == "0.05" and CFG.common.base_date == date(2026, 10, 14)
    assert {d.isoformat() for d in CFG.common.holidays} == {"2026-09-25", "2026-09-28", "2026-10-09", "2026-10-26"}
    days = {k: (v.followup_workdays, v.quote_valid_days, v.quote_remind_days) for k, v in CFG.industries.items()}
    assert days == {"活動製作": (2, 7, 2), "客服委外": (3, 30, 5), "裝潢": (3, 14, 3)}
    rates = {k: (str(v.mgmt_fee_rate), str(v.target_margin), str(v.min_margin)) for k, v in CFG.industries.items()}
    assert rates == {"活動製作": ("0.12", "0.3", "0.18"), "客服委外": ("0.1", "0.25", "0.15"), "裝潢": ("0.1", "0.25", "0.15")}


def test_lead_fields_from_settings():
    for k in CFG.industries:
        assert [f.code for f in CFG.lead_fields(k)] == ["contact_name", "contact_email", "start_date", "budget"]
        assert all(f.required for f in CFG.lead_fields(k))


def test_official_example_a():
    items, q = quote(EV, {"guests": 180, "outdoor": False, "need_stage": False, "need_sound": True,
                          "need_light": True, "extra_halfdays": 0, "exec_days": 1})
    assert [int(a) for _, _, a in items] == [8000, 12000, 0, 15000, 10000, 5550]
    assert (q.cost, q.mgmt_fee, q.suggested_ex_tax, q.floor_ex_tax, q.total_incl_tax) == (50550, 6066, 80880, 69044, 84924)


def test_official_example_b():
    items, q = quote(RE, {"site_type": "辦公室", "total_ping": 12, "demo_ping": 0, "elec_ping": 12, "wood_ping": 6,
                          "paint_ping": 12, "material_grade": "中", "with_design": True,
                          "start_date": "2026-11-02", "target_finish_date": "2026-12-01"})
    assert [int(a) for _, _, a in items] == [36000, 0, 71760, 71760, 26910]
    assert (q.cost, q.mgmt_fee, q.suggested_ex_tax, q.floor_ex_tax, q.total_incl_tax) == (206430, 20643, 302764, 267145, 317902)


def test_call_center_contract_total_includes_months_and_setup_once():
    items, q = quote(CC, {"service_hours": "每日12小時", "peak_calls_per_hour": 100, "avg_handle_min": 5,
                          "outbound": False, "contract_months": 12, "channel": "電話+文字"})
    got = {c: int(a) for c, _, a in items}
    assert got["line"] == 30000                       # 前置一次，不乘月數
    assert got["agent_cost"] == 20 * 45000 * 12
    assert q.total_incl_tax == 19420632
    assert required_approvals(q.margin, q.total_incl_tax) == ["業務主管", "總經理"]   # 含稅 ≥ 200 萬


def test_defaults_from_settings_note():
    """「未提及填 0／1」的欄位未確認時用設定檔的預設值。"""
    _, q = quote(EV, {"guests": 150, "outdoor": False, "need_stage": False, "need_sound": True, "need_light": False})
    assert q.cost > 0


def test_scope_items_from_settings():
    inc, exc, und = compute_scope(EV, {"need_stage": False, "need_sound": True, "need_light": True,
                                       "extra_halfdays": 0, "outdoor": False, "closing_report": True})
    assert "音響" in inc and "燈光" in inc and "結案報告" in inc and "舞台" in exc
    assert {"場地租金", "餐飲"} <= set(exc) and not und
    inc, exc, und = compute_scope(EV, {"need_stage": True})
    assert "舞台" in inc and "音響" in und


def test_renovation_options_from_settings():
    conn = connect(":memory:")
    C.seed_tenants(conn, CFG)
    tid = conn.execute("SELECT id FROM tenants WHERE code='MQ'").fetchone()["id"]
    r = C.find_or_create_case(conn, tid, "某公司", "a@b.example", date(2026, 10, 1), "x")
    C.confirm_field(conn, CFG, tid, r.case_id, "site_type", "店面", "x")
    with pytest.raises(C.CaseError):
        C.confirm_field(conn, CFG, tid, r.case_id, "site_type", "展示間", "x")


def test_case_number_and_lead_status():
    conn = connect(":memory:")
    C.seed_tenants(conn, CFG)
    tid = conn.execute("SELECT id FROM tenants WHERE code='LY'").fetchone()["id"]
    r = C.find_or_create_case(conn, tid, "森果生活", "tsai.yc@senguo.example.com", date(2026, 10, 8), "林佑廷")
    assert C.get_case(conn, tid, r.case_id)["case_no"] == "LY-2610-001"
    status, lead_miss = C.lead_status(conn, CFG, tid, r.case_id)
    assert status == "待補資料" and set(lead_miss) == {"窗口姓名", "預計啟動日", "預算（未稅）"}


def test_pending_items_only_unfindable():
    items = pending_items(CFG)
    assert not any("人員名單" in i["項目"] for i in items)
    assert any("地址" in i["項目"] for i in items) and any("總經理" in i["影響"] for i in items)
