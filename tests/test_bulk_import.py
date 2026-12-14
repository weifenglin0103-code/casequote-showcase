"""跨公司批次歸檔：用 replay 的 10/14 候選值檔與一組最小素材驗證分公司、建案、負責業務與附件。"""
from datetime import date
from email.message import EmailMessage

from casemgr import bulk_import as B
from casemgr import cases as C
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.db_sync import LocalStore

CFG = load_config()


def eml(frm, to, subject, body, msgid):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = frm, to, subject, msgid
    m["Date"] = "Mon, 12 Oct 2026 10:50:00 +0800"
    m.set_content(body)
    return bytes(m)


def setup():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def test_route_by_staff_mail_note_author_and_recorder():
    c = setup()
    ly = c.execute("SELECT id FROM tenants WHERE code='LY'").fetchone()[0]
    mq = c.execute("SELECT id FROM tenants WHERE code='MQ'").fetchone()[0]
    assert B.route(c, "信件_X.eml", eml("a@x.example", "yang.ty@muqi.example.com", "s", "b", "<1@x>"))[0] == mq
    assert B.route(c, "筆記_郁婷_1012.txt", "內容".encode())[0] == ly
    assert B.route(c, "錄音_1006.txt", "錄音者：楊子毅（電話）".encode())[0] == mq
    tid, why = B.route(c, "random.txt", b"hello")
    assert tid is None and "筆記_" in why


def test_run_creates_cases_owners_and_attachments(tmp_path):
    c = setup()
    files = [("信件_L7.eml", eml("許立文 <hsu.lw@beichen-dental.example.com>", "yang.ty@muqi.example.com",
                                 "診所裝修詢問", "我們是北辰牙醫診所，想詢問裝修。", "<l7@x>")),
             ("unknown.txt", b"no author")]
    r = B.run(c, CFG, files, "管理者", LocalStore(tmp_path / "s"), B.load_default_candidates(), date(2026, 10, 14))
    [case] = r["cases"]
    assert case["客戶"] == "北辰牙醫診所" and case["負責業務"] == "楊子毅" and case["公司"] == "木七空間設計"
    rows = {x["檔案"]: x for x in r["files"]}
    assert rows["信件_L7.eml"]["案件"] == case["案號"] and "附件" in rows["信件_L7.eml"]["結果"]
    assert rows["unknown.txt"]["結果"] == "未匯入"
    assert c.execute("SELECT COUNT(*) FROM case_attachments").fetchone()[0] == 1
    # 只上傳部分檔案的案件會列在略過，不會亂建
    assert r["skipped"] == []


def test_pending_confirmations_lists_unconfirmed_by_owner(tmp_path):
    from casemgr import dashboards as D
    c = setup()
    B.run(c, CFG, [("信件_L7.eml", eml("許立文 <hsu.lw@beichen-dental.example.com>", "yang.ty@muqi.example.com",
                                       "診所裝修詢問", "我們是北辰牙醫診所，想詢問裝修。", "<l7@x>"))],
          "管理者", LocalStore(tmp_path / "s"), B.load_default_candidates(), date(2026, 10, 14))
    mq = c.execute("SELECT id FROM tenants WHERE code='MQ'").fetchone()[0]
    c.execute("UPDATE sources SET created_at='2026-10-14 09:00:00'")    # 匯入日
    [row] = D.pending_confirmations(c, CFG, mq, date(2026, 10, 20))
    assert row["負責業務"] == "楊子毅" and row["案件數"] == 1 and row["待確認欄位"] > 0
    assert row["最久擱置（天）"] == 6 and "MQ-2610" in row["案件"]
    assert D.pending_confirmations(c, CFG, mq, date(2026, 10, 1))[0]["最久擱置（天）"] == 0   # 基準日早於匯入日不算負數


def test_demo_flag():
    from casemgr.runtime import demo_flag
    assert demo_flag(None) and demo_flag("") and demo_flag("true") and demo_flag(True)
    assert not any(demo_flag(v) for v in ("false", "0", "off", "No", False))
