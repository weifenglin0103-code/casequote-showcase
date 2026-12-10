"""用題目素材（案件追蹤表、訪談素材 zip）跑 10/14 的回放檢查。"""
from datetime import date
from pathlib import Path

import pytest

from casemgr import cases as C
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.history import import_history, load_mapping
from casemgr.ingest import ingest_zip
from casemgr.report import todo_items

SRC = Path(__file__).resolve().parent / "fixtures" / "source"
CFG = load_config()
TODAY = date(2026, 10, 14)


@pytest.fixture(scope="module")
def db():
    conn = connect(":memory:")
    C.seed_tenants(conn, CFG)
    tracking = (SRC / "案件追蹤表_0915-1013.xlsx").read_bytes()
    zipped = (SRC / "訪談素材_0915-1013.zip").read_bytes()
    out = {}
    for t in conn.execute("SELECT * FROM tenants").fetchall():
        stats = import_history(conn, t["id"], tracking, load_mapping(), "tracking.xlsx", "x",
                               (CFG.common.gm_margin_below, CFG.common.gm_total_incl_tax_at_least))
        files = ingest_zip(conn, CFG, t["id"], zipped, "x", base_date=TODAY)
        out[t["code"]] = (t["id"], stats, files, todo_items(conn, CFG, t["id"], TODAY))
    return conn, out


def _todo(out, code, event):
    return {(x["客戶"], x["狀態"]) for x in out[code][3] if x["事件"] == event}


def test_tracking_rows_split_by_tenant(db):
    conn, out = db
    assert {k: v[1]["rows"] for k, v in out.items()} == {"LY": 5, "NX": 5, "MQ": 5}
    nos = {r[0] for r in conn.execute("SELECT case_no FROM cases")}
    assert {"LY-2609-003", "NX-2610-002", "MQ-2610-001"} <= nos
    assert conn.execute("SELECT stage FROM cases WHERE case_no='LY-2609-004'").fetchone()[0] == "未成交"


def test_followup_replay(db):
    _, out = db
    assert ("瑞峰電信加值服務", "已逾期") in _todo(out, "LY", "補件追問")
    assert ("禾豐食品股份有限公司", "今日到期") in _todo(out, "LY", "補件追問")
    assert ("鼎新醫材股份有限公司", "已逾期") in _todo(out, "NX", "補件追問")
    assert ("日安烘焙坊", "已逾期") in _todo(out, "MQ", "補件追問")
    assert not any(c == "澄心瑜珈" for c, _ in _todo(out, "MQ", "補件追問"))


def test_quote_expiry_replay(db):
    _, out = db
    assert ("雲朵文旅", "已過期") in _todo(out, "NX", "報價效期")
    assert ("晴川科技股份有限公司", "即將到期") in _todo(out, "NX", "報價效期")
    assert ("藍鯨共享辦公", "即將到期") in _todo(out, "MQ", "報價效期")
    assert ("品澄家電有限公司", "即將到期") in _todo(out, "LY", "報價效期")
    assert not any(c == "星岬遊戲有限公司" for c, _ in _todo(out, "NX", "報價效期"))   # 議價階段不提醒


def test_history_anomaly(db):
    _, out = db
    assert ("青山律師事務所", "待修正") in _todo(out, "MQ", "歷史異常")
    assert out["MQ"][1]["anomalies"] == 1 and out["LY"][1]["anomalies"] == 0


def test_material_ingest(db):
    _, out = db
    res = {k: {f["檔案"].rsplit("/", 1)[-1]: f["結果"] for f in v[2]} for k, v in out.items()}
    assert "電子報" in res["NX"]["信件_H8.eml"] and "自動回覆" in res["MQ"]["信件_M1.eml"]
    assert "只計一次" in res["LY"]["信件_C9.eml"] and "只計一次" in res["NX"]["信件_G3.eml"]
    assert "2026-10-01" in res["NX"]["筆記_芷寧_1001.txt"] and "錄音逐字稿" in res["MQ"]["錄音_1006_1100.txt"]
    assert len(res["LY"]) == 9 and len(res["NX"]) == 9 and len(res["MQ"]) == 8   # 只匯入自己公司的資料夾


def test_suspicious_letter_flagged(db):
    conn, out = db
    row = conn.execute("SELECT suspicious_reason FROM sources WHERE ref LIKE '%信件_D4.eml'").fetchone()
    assert "折扣" in row[0] and "核准" in row[0]


# ---------- 報價單號、報價單範本、核准 ----------

SENGUO = {"client_company": "森果生活百貨股份有限公司", "contact_name": "蔡雅筑", "start_date": "2026-12-01",
          "budget": 17000000, "service_hours": "每日12小時", "contract_months": 12, "channel": "電話+文字",
          "outbound": False, "peak_calls_per_hour": 100, "avg_handle_min": 5}


@pytest.fixture
def senguo():
    from casemgr.costing import case_items, case_scope, confirmed_values, item_descriptions
    from casemgr.pricing import calculate_quote
    from casemgr.quotes import save_quote_version
    conn = connect(":memory:")
    C.seed_tenants(conn, CFG)
    tid = conn.execute("SELECT id FROM tenants WHERE code='LY'").fetchone()["id"]
    cid = C.find_or_create_case(conn, tid, "森果生活", "tsai.yc@senguo.example.com", date(2026, 10, 8), "林佑廷").case_id
    C.resolve_review(conn, tid, cid, "林佑廷", owner="林佑廷")
    for k, v in SENGUO.items():
        C.confirm_field(conn, CFG, tid, cid, k, v, "林佑廷")
    assert C.lead_status(conn, CFG, tid, cid)[0] == "線索"
    C.advance_stage(conn, CFG, tid, cid, "提案", "林佑廷")
    derived, items = case_items(conn, CFG, tid, cid)
    ind = CFG.industries["客服委外"]
    q = calculate_quote(items, ind.mgmt_fee_rate, ind.target_margin, ind.min_margin)
    inc, exc, _ = case_scope(conn, CFG, tid, cid)
    notes = item_descriptions(ind, confirmed_values(conn, CFG, tid, cid), derived)
    return conn, tid, cid, q, inc, exc, notes, save_quote_version


def test_quote_number_and_template(senguo):
    from casemgr.documents import build_quote_docx, customer_quote_data
    conn, tid, cid, q, inc, exc, notes, save = senguo
    qid = save(conn, CFG, tid, cid, q, TODAY, "林佑廷", inc, exc, notes)
    qid2 = save(conn, CFG, tid, cid, q, TODAY, "林佑廷", inc, exc, notes)
    nos = [r[0] for r in conn.execute("SELECT quote_no FROM quotes ORDER BY id")]
    assert nos == ["Q-LY-261014-01", "Q-LY-261014-02"]
    d = customer_quote_data(conn, CFG, tid, qid2)
    assert d["contact_name"] == "蔡雅筑" and d["owner_email"] == "lin.yt@lingyue.example.com"
    assert d["valid_days"] == 30 and d["company"] == "森果生活百貨股份有限公司"
    assert "文字客服" in d["included"] and "外撥服務" in d["excluded"]
    assert any("客服人數 20" in s["desc"] for s in d["services"])
    text = build_quote_docx(d).decode("latin-1", errors="ignore")
    assert text  # 產生得出檔案
    for bad in ("cost", "mgmt_fee", "floor_ex_tax", "margin"):
        assert bad not in d


def test_manager_created_quote_needs_gm_for_manager_step(senguo):
    from casemgr.quotes import approve_quote
    conn, tid, cid, q, inc, exc, notes, save = senguo
    qid = save(conn, CFG, tid, cid, q, TODAY, "周品睿", inc, exc, notes)     # 業務主管自建
    with pytest.raises(C.CaseError, match="自己建立"):
        approve_quote(conn, tid, qid, "周品睿")
    assert approve_quote(conn, tid, qid, "何允晴") == "待加簽"               # 總經理代核業務主管那一關
    assert approve_quote(conn, tid, qid, "何允晴") == "已核准"               # 再核總經理加簽（含稅 ≥ 200 萬）


def test_sales_created_quote_normal_flow(senguo):
    from casemgr.quotes import approve_quote
    conn, tid, cid, q, inc, exc, notes, save = senguo
    qid = save(conn, CFG, tid, cid, q, TODAY, "林佑廷", inc, exc, notes)
    with pytest.raises(C.CaseError, match="業務主管"):
        approve_quote(conn, tid, qid, "何允晴")
    assert approve_quote(conn, tid, qid, "周品睿") == "待加簽"


def test_signed_case_can_close_as_lost(senguo):
    conn, tid, cid, *_ = senguo
    conn.execute("UPDATE cases SET stage='簽約' WHERE id=?", (cid,))
    with pytest.raises(C.CaseError, match="只能結為未成交"):
        C.advance_stage(conn, CFG, tid, cid, "議價", "x", "x")
    C.advance_stage(conn, CFG, tid, cid, "未成交", "林佑廷", "客戶解約")
    assert C.get_case(conn, tid, cid)["stage"] == "未成交"
