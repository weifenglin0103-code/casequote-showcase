import io
import shutil
import zipfile
from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import Workbook

from casemgr import cases as C
from casemgr.backup import make_backup, restore_backup
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.history import FIELDS, import_history, load_mapping, mark_anomaly_fixed, save_mapping
from casemgr.report import render_report_html, todo_items, weekly_report

FIX = Path(__file__).resolve().parent / "fixtures" / "config"  # 測試專用設定
CFG = load_config(FIX)

# 測試用欄名（D07 真正欄名待提供）
MAP = {"sheet": None, "columns": {
    "company": "客戶", "contact_email": "信箱", "owner": "業務", "stage": "階段", "first_contact_on": "接觸日",
    "quote_no": "單號", "quote_date": "報價日", "sent_on": "寄送日", "approval": "核准",
    "price_ex_tax": "未稅", "price_incl_tax": None, "followup_sent_on": "追問日", "replied_on": "回覆日"}}
HEAD = ["客戶", "信箱", "業務", "階段", "接觸日", "單號", "報價日", "寄送日", "核准", "未稅", "追問日", "回覆日"]


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    ws.append(HEAD)
    for r in rows:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def T(conn, code="nixi"):
    return conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]


ROWS = [
    # 先寄後核：有寄送日、沒有核准
    ["甲公司", "a@x.example", "業務B", "提案", datetime(2026, 10, 1), "MQ-2610-001", None, datetime(2026, 10, 8), None, 845000, None, None],
    # 正常：有核准，只有寄送日 → 報價日以寄送日代入
    ["乙公司", "b@x.example", "業務B", "提案", datetime(2026, 10, 2), "MQ-2610-002", None, datetime(2026, 10, 9), "主管B", 186000, None, None],
    # 重複列：同案件同單號只計一次
    ["乙公司", "b@x.example", "業務B", "提案", datetime(2026, 10, 2), "MQ-2610-002", None, datetime(2026, 10, 9), "主管B", 186000, None, None],
    # 只有追問，未回覆
    ["丙公司", "c@x.example", "業務B", "可行性評估", datetime(2026, 10, 5), None, None, None, None, None, datetime(2026, 10, 9), None],
    # 缺接觸日、階段無法對應
    ["丁公司", "d@x.example", "", "洽談中", None, "MQ-2610-003", datetime(2026, 9, 1), datetime(2026, 9, 2), "是", 50000, None, None],
]


def test_mapping_pending_blocks_import(conn):
    shipped = load_mapping()
    assert set(shipped["columns"]) == set(FIELDS) and shipped["columns"]["company"] == "客戶名稱"
    with pytest.raises(C.CaseError, match="待提供"):
        import_history(conn, T(conn), xlsx(ROWS), {"columns": {}}, "D07.xlsx", "x")


def test_mapping_unknown_column(conn):
    bad = {"columns": dict(MAP["columns"], company="不存在的欄")}
    with pytest.raises(C.CaseError, match="不在檔案中"):
        import_history(conn, T(conn), xlsx(ROWS), bad, "D07.xlsx", "x")


def test_import_history_and_replay(conn):
    tid = T(conn)
    st = import_history(conn, tid, xlsx(ROWS), MAP, "D07.xlsx", "x")
    assert st["quotes"] == 3 and st["duplicates"] == 1 and st["anomalies"] == 1 and st["followups"] == 1
    assert not st["errors"]
    h = {r["quote_no"]: r for r in conn.execute("SELECT * FROM history_quotes")}
    assert h["MQ-2610-001"]["anomaly"] and h["MQ-2610-002"]["quote_date_basis"] == "以寄送日代入"
    d = conn.execute("SELECT * FROM cases WHERE company_name='丁公司'").fetchone()
    assert d["needs_review"] and d["first_contact_on"] is None

    r = weekly_report(conn, CFG, tid, date(2026, 10, 8), date(2026, 10, 14))
    assert r["hist_count"] == 2 and r["hist_ex_tax"] == 1031000      # 845,000 + 186,000
    assert "丁公司" not in [x["company_name"] for x in r["new_cases"]]
    html = render_report_html(r)
    assert "已寄但未送核" in html and "以寄送日代入" in html

    todos = todo_items(conn, CFG, tid, date(2026, 10, 14))
    kinds = {(t["客戶"], t["事件"], t["狀態"]) for t in todos}
    assert ("甲公司", "歷史異常", "待修正") in kinds
    assert ("丙公司", "補件追問", "已逾期") in kinds            # 10/9 寄出，活動 2 工作天 → 10/13 到期
    assert ("乙公司", "報價效期", "即將到期") in kinds          # 10/9 + 7 天 = 10/16，提前 2 天
    hid = h["MQ-2610-001"]["id"]
    with pytest.raises(C.CaseError):
        mark_anomaly_fixed(conn, tid, hid, "x", "")
    mark_anomaly_fixed(conn, tid, hid, "主管B", "已補送核")
    assert not any(t["事件"] == "歷史異常" for t in todo_items(conn, CFG, tid, date(2026, 10, 14)))
    assert conn.execute("SELECT anomaly FROM history_quotes WHERE id=?", (hid,)).fetchone()[0]  # 原狀保留


def test_reimport_is_idempotent(conn):
    tid = T(conn)
    import_history(conn, tid, xlsx(ROWS), MAP, "D07.xlsx", "x")
    st = import_history(conn, tid, xlsx(ROWS), MAP, "D07.xlsx", "x")
    assert st["quotes"] == 0 and st["cases_created"] == 0 and st["followups"] == 0
    assert conn.execute("SELECT COUNT(*) FROM history_quotes").fetchone()[0] == 3


def test_save_mapping(tmp_path):
    shutil.copytree(FIX, tmp_path / "cfg")
    save_mapping(MAP, tmp_path / "cfg")
    assert load_mapping(tmp_path / "cfg")["columns"]["company"] == "客戶"


# ---------- 備份還原 ----------

def test_backup_and_restore(tmp_path):
    cfg_dir = tmp_path / "config"
    shutil.copytree(FIX, cfg_dir)
    db = tmp_path / "data" / "casemgr.db"
    conn = connect(db)
    C.seed_tenants(conn, CFG)
    tid = T(conn)
    C.find_or_create_case(conn, tid, "甲公司", "a@x.example", date(2026, 10, 1), "x")
    conn.close()
    blob = make_backup(db, cfg_dir)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        assert {"casemgr.db", "manifest.json", "config/tenants.json"} <= set(z.namelist())

    conn = connect(db)                       # 備份後又有異動
    C.find_or_create_case(conn, tid, "乙公司", "b@x.example", date(2026, 10, 2), "x")
    conn.close()
    (cfg_dir / "tenants.json").write_text("{}", encoding="utf-8")

    safety = restore_backup(blob, db, cfg_dir, tmp_path / "backups")
    assert safety.exists()
    conn = connect(db)
    assert [r[0] for r in conn.execute("SELECT company_name FROM cases")] == ["甲公司"]
    assert load_config(cfg_dir).tenants                          # 設定也還原


def test_restore_rejects_foreign_zip(tmp_path):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("x.txt", "hi")
    with pytest.raises(ValueError, match="不是本系統"):
        restore_backup(b.getvalue(), tmp_path / "x.db", tmp_path, tmp_path / "bk")
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("manifest.json", "{}"); z.writestr("casemgr.db", ""); z.writestr("../evil.json", "{}")
    with pytest.raises(ValueError, match="不安全"):
        restore_backup(b.getvalue(), tmp_path / "x.db", tmp_path, tmp_path / "bk")
