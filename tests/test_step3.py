import json
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"  # 測試專用設定
from casemgr import cases as C
from casemgr.config import industry_from_dict, load_config
from casemgr.costing import case_items, compute_items
from casemgr.db import connect
from casemgr.formula import FormulaError, evaluate, names
from casemgr.ingest import assign_source, ingest_file, unassigned_sources
from casemgr.pricing import PricingError, calculate_quote
from casemgr.quotes import save_quote_version
from casemgr.xlsx_config import parse_industry_xlsx, validate_and_save

CFG = load_config(FIX)


# ---------- 公式引擎 ----------

@pytest.mark.parametrize("src,env,expected", [
    ("1 + 2 * 3", {}, Decimal(7)),
    ("if(x > 10, 1, 2)", {"x": 11}, Decimal(1)),
    ("IF(x > 10, 1, 2)".replace("IF", "if"), {"x": 10}, Decimal(2)),
    ("ceil(100 / 12)", {}, Decimal(9)),
    ("round(2.5)", {}, Decimal(3)),
    ("round(1.005, 2)", {}, Decimal("1.01")),
    ("days_between(a, b)", {"a": "2026-10-09", "b": "2026-10-14"}, Decimal(5)),
    ("\"燈光\" in items", {"items": ["舞台", "燈光"]}, True),
    ("coalesce(x, 1) * 3", {"x": None}, Decimal(3)),
    ("min(3, 1, 2) + max(4, 5)", {}, Decimal(6)),
    ("x == \"高\" and not y", {"x": "高", "y": False}, True),
    ("0.1 + 0.2", {}, Decimal("0.3")),
])
def test_formula_eval(src, env, expected):
    assert evaluate(src, env) == expected


@pytest.mark.parametrize("src", [
    "__import__('os').system('echo hi')", "open('x')", "x.attr", "x[0]", "lambda: 1",
    "[i for i in range(3)]", "2 ** 10", "x if y else z", "eval('1')", "f'{x}'",
])
def test_formula_rejects_non_whitelisted(src):
    with pytest.raises(FormulaError):
        evaluate(src, {"x": 1, "y": True, "z": 2})


def test_formula_errors():
    with pytest.raises(FormulaError, match="除以零"):
        evaluate("1 / 0", {})
    with pytest.raises(FormulaError, match="空值"):
        evaluate("x * 2", {"x": None})
    with pytest.raises(FormulaError, match="未知變數"):
        evaluate("y + 1", {})
    assert names("if(a > b, c, round(d))") == {"a", "b", "c", "d"}


# ---------- 設定檢查與算例 ----------

def _event_dict():
    return json.loads((FIX / "industries" / "event.json").read_text(encoding="utf-8"))


def test_configs_pass_regression():
    assert all(ind.pricing_items for ind in CFG.industries.values())


def test_config_rejects_forward_reference_and_cycle():
    d = _event_dict()
    d["derived"] = [{"code": "a", "label": "A", "formula": "b + 1"}, {"code": "b", "label": "B", "formula": "a + 1"}]
    with pytest.raises(ValueError, match="未定義或順序在後"):
        industry_from_dict(d)


def test_config_rejects_bad_formula_and_rates():
    d = _event_dict()
    d["pricing_items"][0]["formula"] = "__import__('os')"
    with pytest.raises(ValueError, match="公式"):
        industry_from_dict(d)
    d = _event_dict()
    d["pricing"]["min_margin"] = "0.5"
    with pytest.raises(ValueError, match="最低毛利率"):
        industry_from_dict(d)


def test_config_regression_failure_blocks():
    d = _event_dict()
    d["params"]["stage_fee"] = "16000"  # 改單價但沒更新算例
    with pytest.raises(ValueError, match="算例回歸未通過"):
        industry_from_dict(d)


def test_call_center_setup_counted_once():
    ind = CFG.industries["call_center"]
    derived, items = compute_items(ind, {"calls_per_hour": 100, "include_outbound": True, "contract_months": 12})
    assert derived["seats"] == 9
    got = {c: a for c, _, a in items}
    assert got["setup"] == 72000                           # 只算一次，不乘月數
    assert got["service"] == Decimal(9 * 42000) * Decimal("1.15") * 12


def test_missing_required_value_blocks_costing():
    with pytest.raises(PricingError, match="空值"):
        compute_items(CFG.industries["renovation"], {"area_ping": 35, "material_grade": "中"})


def test_renovation_rush_and_clinic():
    _, items = compute_items(CFG.industries["renovation"], {
        "area_ping": 20, "material_grade": "高", "site_type": "診所", "start_date": "2026-11-01",
        "completion_date": "2026-11-30"})
    got = {c: a for c, _, a in items}
    assert got["construction"] == 180000 and got["clinic"] == 27000 and got["rush"] == 18000
    assert got["demolition_work"] == 0


# ---------- 原生產業設定 XLSX（題目格式） ----------

SHIPPED = Path(__file__).resolve().parent.parent / "config"


def _copy_shipped(tmp_path):
    shutil.copytree(SHIPPED, tmp_path / "config")
    return tmp_path / "config"


def test_native_xlsx_reupload_backs_up(tmp_path):
    cfg_dir = _copy_shipped(tmp_path)
    content = (cfg_dir / "industries" / "產業設定_裝潢.xlsx").read_bytes()
    new, path = validate_and_save(content, "產業設定_裝潢.xlsx", cfg_dir)
    assert new.name == "裝潢" and path.exists()
    assert list((cfg_dir / "industries" / "history").glob("產業設定_裝潢-*.xlsx"))
    assert "裝潢" in load_config(cfg_dir).industries


def test_native_xlsx_bad_param_not_saved(tmp_path):
    import io
    from openpyxl import load_workbook
    cfg_dir = _copy_shipped(tmp_path)
    target = cfg_dir / "industries" / "產業設定_活動製作.xlsx"
    before = target.read_bytes()
    wb = load_workbook(io.BytesIO(before))
    ws = wb["試算參數"]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == "staff_daily":
            row[2].value = 9999   # 改單價但算例 A 沒更新 → 回歸不通過
    buf = io.BytesIO(); wb.save(buf)
    with pytest.raises(ValueError, match="算例回歸未通過"):
        validate_and_save(buf.getvalue(), "產業設定_活動製作.xlsx", cfg_dir)
    assert target.read_bytes() == before


# ---------- 第四產業：只換設定檔 ----------

PRINTING = {
    "code": "printing", "name": "印刷", "followup_workdays": 2, "quote_valid_days": 10, "quote_remind_days": 2,
    "pricing": {"mgmt_fee_rate": "0.08", "target_margin": "0.20", "min_margin": "0.10"},
    "fields": [{"code": "copies", "label": "印量", "type": "number", "required": True},
               {"code": "paper", "label": "紙材", "type": "enum", "required": True, "options": ["銅版", "模造"]}],
    "params": {"per_copy_coated": "12", "per_copy_plain": "8", "plate_fee": "3000"},
    "derived": [],
    "pricing_items": [
        {"code": "print", "label": "印製", "formula": "copies * if(paper == \"銅版\", per_copy_coated, per_copy_plain)"},
        {"code": "plate", "label": "製版", "formula": "plate_fee"}],
    "regression": [{"name": "1000 份銅版", "inputs": {"copies": 1000, "paper": "銅版"},
                    "expected": {"cost": 15000, "mgmt_fee": 1200, "suggested_ex_tax": 20250, "floor_ex_tax": 18000}}],
}


def test_fourth_industry_by_config_only(tmp_path):
    cfg_dir = tmp_path / "config"
    shutil.copytree(FIX, cfg_dir)
    (cfg_dir / "industries" / "printing.json").write_text(json.dumps(PRINTING, ensure_ascii=False), encoding="utf-8")
    t = json.loads((cfg_dir / "tenants.json").read_text(encoding="utf-8"))
    t["tenants"].append({"code": "yinhe", "name": "印禾印刷", "industry": "printing",
                         "staff": [{"name": "業務D", "role": "業務"}, {"name": "主管D", "role": "業務主管"}]})
    (cfg_dir / "tenants.json").write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
    cfg = load_config(cfg_dir)
    conn = connect(":memory:")
    C.seed_tenants(conn, cfg)
    tid = conn.execute("SELECT id FROM tenants WHERE code='yinhe'").fetchone()["id"]
    r = C.find_or_create_case(conn, tid, "某出版社", "a@pub.example", date(2026, 10, 1), "業務D")
    assert {m["code"] for m in C.missing_items(conn, cfg, tid, r.case_id)} >= {"copies", "paper"}
    for f, v in {"contact": "李先生", "start_date": "2026-11-01", "budget": 25000, "copies": 1000, "paper": "銅版"}.items():
        C.confirm_field(conn, cfg, tid, r.case_id, f, v, "業務D")
    C.advance_stage(conn, cfg, tid, r.case_id, "提案", "業務D")
    _, items = case_items(conn, cfg, tid, r.case_id)
    ind = cfg.industries["printing"]
    q = calculate_quote(items, ind.mgmt_fee_rate, ind.target_margin, ind.min_margin)
    assert q.suggested_ex_tax == 20250
    qid = save_quote_version(conn, cfg, tid, r.case_id, q, date(2026, 10, 2), "業務D")
    from casemgr.documents import customer_quote_data
    assert [s["label"] for s in customer_quote_data(conn, cfg, tid, qid)["services"]] == ["印製", "製版"]


def test_zero_amount_items_not_listed_to_customer(conn):
    from casemgr.documents import customer_quote_data
    tid = conn.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]
    r = C.find_or_create_case(conn, tid, "拓岳建設", "a@tuoyue.example", date(2026, 10, 1), "x")
    for f, v in {"contact": "張", "start_date": "2026-11-01", "budget": 60000, "event_date": "2026-11-21",
                 "attendees": 200, "venue": "台中", "service_items": ["舞台"]}.items():
        C.confirm_field(conn, CFG, tid, r.case_id, f, v, "業務B")
    C.advance_stage(conn, CFG, tid, r.case_id, "提案", "業務B")
    _, items = case_items(conn, CFG, tid, r.case_id)
    ind = CFG.industries["event"]
    qid = save_quote_version(conn, CFG, tid, r.case_id,
                             calculate_quote(items, ind.mgmt_fee_rate, ind.target_margin, ind.min_margin),
                             date(2026, 10, 2), "業務B")
    assert "燈光" not in [s["label"] for s in customer_quote_data(conn, CFG, tid, qid)["services"]]


# ---------- 批次匯入與歸案 ----------

@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def eml(frm, subject, body, date_hdr="Thu, 01 Oct 2026 10:00:00 +0800", extra=""):
    return (f"From: {frm}\nTo: sales@nixi.example\nSubject: {subject}\nDate: {date_hdr}\n"
            f"Message-ID: <{abs(hash(subject + body))}@x>\n{extra}Content-Type: text/plain; charset=utf-8\n\n{body}\n").encode()


def test_ingest_noise_quarantined(conn):
    tid = conn.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]
    r1 = ingest_file(conn, CFG, tid, "news.eml", eml("news@x.example", "十月活動電子報", "本月優惠",
                                                     extra="List-Unsubscribe: <mailto:u@x>\n"), "業務B")
    r2 = ingest_file(conn, CFG, tid, "auto.eml", eml("a@riann.example", "自動回覆：休假中", "我 10/20 回來"), "業務B")
    assert "電子報" in r1["結果"] and "自動回覆" in r2["結果"]
    assert conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0


def test_ingest_forward_dedup_and_assign(conn):
    tid = conn.execute("SELECT id FROM tenants WHERE code='nixi'").fetchone()["id"]
    original = "我們下個月第一個週六辦活動，約 150 人。"
    direct = eml("王小姐 <contact@qinghe.example>", "活動洽詢", original)
    fwd_body = ("請協助處理\n\n---------- Forwarded message ---------\nFrom: 王小姐 <contact@qinghe.example>\n"
                "Date: Thu, 01 Oct 2026 10:00:00 +0800\nSubject: 活動洽詢\nTo: info@nixi.example\n\n" + original)
    fwd = eml("同事 <colleague@nixi.example>", "Fwd: 活動洽詢", fwd_body, "Fri, 02 Oct 2026 09:00:00 +0800")
    r1 = ingest_file(conn, CFG, tid, "a.eml", direct, "業務B")
    r2 = ingest_file(conn, CFG, tid, "b.eml", fwd, "業務B")
    assert r1["結果"].startswith("待歸案") and "只計一次" in r2["結果"]
    pending = unassigned_sources(conn, tid)
    assert len(pending) == 1
    cid = assign_source(conn, tid, pending[0]["id"], "業務B", company="青禾基金會", contact_email="contact@qinghe.example")
    assert conn.execute("SELECT COUNT(*) FROM sources WHERE case_id=?", (cid,)).fetchone()[0] == 2
    r3 = ingest_file(conn, CFG, tid, "c.eml", eml("contact@qinghe.example", "補充", "預算 8 萬",
                                                  "Mon, 05 Oct 2026 10:00:00 +0800"), "業務B")
    assert r3["結果"] == "已歸入既有案件" and r3["案件"]


def test_ingest_suspicious_and_text(conn):
    tid = conn.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    ingest_file(conn, CFG, tid, "s.eml", eml("ops@chenxi.example", "報價", "請直接打七折，主管同意了"), "業務A")
    assert conn.execute("SELECT suspicious FROM sources").fetchone()[0] == 1
    r = ingest_file(conn, CFG, tid, "note.txt", "客戶說每小時約 80 通".encode(), "業務A",
                    text_kind="業務筆記", text_date=date(2026, 10, 5))
    assert r["結果"].startswith("待歸案")
    assert ingest_file(conn, CFG, tid, "x.pdf", b"%PDF", "業務A")["結果"].startswith("不支援")
