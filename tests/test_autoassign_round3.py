"""第三輪（最後一輪審查修訂）：效能殘留、大小上限、安全預設值、貼上的外部來信、標題規則。"""
import inspect
import io
import time
import zipfile
from datetime import date
from pathlib import Path

import pytest

from casemgr import cases as C
from casemgr import ingest as I
from casemgr.autoassign import HIGH, MEDIUM, suggest_assignment
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.ingest import (MAX_FILE_BYTES, MAX_ZIP_FILES, ingest_file, ingest_zip, suggest_for_source,
                            unassigned_sources)

FIX = Path(__file__).resolve().parent / "fixtures" / "config"
CFG = load_config(FIX)
D = date(2026, 10, 5)


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def tid(conn, code="lingyue"):
    return conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]


def mk(conn, t, company, email):
    return C.find_or_create_case(conn, t, company, email, D, "測試").case_id


def eml(frm, subject, body):
    return (f"From: {frm}\nTo: sales@lingyue.example\nSubject: {subject}\nDate: Thu, 01 Oct 2026 10:00:00 +0800\n"
            f"Message-ID: <{abs(hash(subject + body[:50]))}@x>\nContent-Type: text/plain; charset=utf-8\n\n{body}\n").encode()


def note(conn, t, body):
    """內部人員上傳的筆記：明確傳 external_mail=False。"""
    return suggest_assignment(conn, t, body=body, cfg=CFG, external_mail=False, sender_verified=False)


# ---------- 1. N-1 效能殘留 ----------

@pytest.mark.parametrize("n", [100_000, 500_000])
def test_n1_hyphen_flood_import_and_suggest_are_fast(conn, n):
    t = tid(conn)
    mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    flood = "-" * n
    cases = [
        ("a.eml", eml("x <stranger@else.example>", "洪水", f"您好\n{flood}\n暖丘寵物用品有限公司")),
        ("b.eml", eml("x <stranger@else.example>", "洪水2", f"{flood} Forwarded message {flood}\nFrom: y@z.example\n\n內容")),
        ("c.txt", ("筆記\n" + flood + "\n" + " " * 1000 + "暖丘寵物用品有限公司").encode()),
        ("d.txt", ("- " * (n // 2)).encode()),
    ]
    for name, raw in cases:
        t0 = time.perf_counter()
        r = ingest_file(conn, CFG, t, name, raw, "業務A", base_date=date(2026, 10, 14), text_date=D)
        # 防 ReDoS：回溯爆炸會是數十秒以上；CI 主機偶爾慢到 1 秒出頭，門檻放寬到 3 秒避免誤報
        assert time.perf_counter() - t0 < 3.0, (name, n)
        assert r["結果"], name
    for row in unassigned_sources(conn, t):
        t0 = time.perf_counter()
        suggest_for_source(conn, t, row, CFG)
        assert time.perf_counter() - t0 < 1.0, row["ref"]


def test_n1_fwd_mark_regex_is_bounded():
    t0 = time.perf_counter()
    I._split_forward("-" * 400_000 + "x")
    I._split_forward("-" * 20 + " " * 400_000 + "Forwarded message")
    assert time.perf_counter() - t0 < 1.0


def test_n1_repeated_case_names_across_many_cases_are_fast(conn):
    t = tid(conn)
    for i in range(300):
        mk(conn, t, f"測試客戶{i:03d}有限公司", f"c{i}@x.example")
    body = "".join(f"測試客戶{i:03d}有限公司 " * 40 for i in range(300))
    t0 = time.perf_counter()
    s = note(conn, t, body)
    assert time.perf_counter() - t0 < 1.0 and not s.auto_assignable


def test_n1_oversize_file_rejected_without_exception(conn):
    t = tid(conn)
    big = b"a" * (MAX_FILE_BYTES + 1)
    for name in ("big.eml", "big.txt"):
        r = ingest_file(conn, CFG, t, name, big, "業務A", base_date=D)
        assert "檔案過大" in r["結果"] and r["來源ID"] is None
    assert conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 0


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files:
            z.writestr(name, data)
    return buf.getvalue()


def test_n1_zip_limits(conn):
    t = tid(conn)
    name = conn.execute("SELECT name FROM tenants WHERE id=?", (t,)).fetchone()["name"]
    # 單檔過大：壓縮後很小（高壓縮率），宣告大小超過上限 → 被拒，其他檔案照常匯入
    z = _zip([(f"{name}/筆記_甲_1005.txt", "客戶電話\n".encode()), (f"{name}/筆記_乙_1006.txt", b"a" * (MAX_FILE_BYTES + 10))])
    res = ingest_zip(conn, CFG, t, z, "業務A", base_date=date(2026, 10, 14))
    by = {r["檔案"].rsplit("/", 1)[-1]: r["結果"] for r in res}
    assert by["筆記_乙_1006.txt"].startswith("檔案過大") and by["筆記_甲_1005.txt"].startswith("待歸案")
    # 檔案數上限
    many = _zip([(f"{name}/筆記_x_1005_{i}.txt", f"內容{i}".encode()) for i in range(MAX_ZIP_FILES + 20)])
    res = ingest_zip(conn, CFG, t, many, "業務A", base_date=date(2026, 10, 14))
    assert len(res) == MAX_ZIP_FILES + 1 and "檔案數超過上限" in res[-1]["結果"]
    # 總量上限
    old = I.MAX_ZIP_TOTAL_BYTES
    I.MAX_ZIP_TOTAL_BYTES = 1000
    try:
        z = _zip([(f"{name}/筆記_a_1005.txt", b"x" * 600), (f"{name}/筆記_b_1005.txt", b"y" * 600)])
        res = ingest_zip(conn, CFG, t, z, "業務A", base_date=date(2026, 10, 14))
    finally:
        I.MAX_ZIP_TOTAL_BYTES = old
    assert res[0]["結果"].startswith("待歸案") and "超過上限" in res[1]["結果"]


# ---------- 2. N-2 預設值走安全方向 ----------

def test_n2_defaults_are_safe(conn):
    params = inspect.signature(suggest_assignment).parameters
    assert params["sender_verified"].default is False and params["external_mail"].default is True
    t = tid(conn)
    mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    s = suggest_assignment(conn, t, body="補充", sender="liang@nuanqiu.example", cfg=CFG)   # 呼叫端忘了傳旗標
    assert s.confidence == MEDIUM and not s.auto_assignable


def test_n2_text_import_passes_explicit_flags(conn):
    t = tid(conn)
    mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    r = ingest_file(conn, CFG, t, "筆記_甲_1005.txt", "暖丘寵物用品有限公司 梁小姐\n預算不變".encode(), "業務A",
                    base_date=date(2026, 10, 14))
    assert r["結果"].startswith("已自動歸入既有案件")      # 內部筆記仍可 high，不被安全預設值誤擋


# ---------- 3. R-2 貼上外部來信的筆記視同外部來信 ----------

@pytest.mark.parametrize("pasted", [
    "寄件者：Mallory <m@evil.example>",
    "寄件人: 某人",
    "From: someone@evil.example",
    "Subject: 報價確認",
    "主旨：報價確認",
    "---------- Forwarded message ----------",
    "-----原始郵件-----",
])
def test_r2_pasted_mail_in_note_is_capped_at_medium(conn, pasted):
    t = tid(conn)
    cid = mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    body = f"暖丘寵物用品有限公司 梁小姐\n{pasted}\n預算不變"
    assert note(conn, t, "暖丘寵物用品有限公司 梁小姐\n預算不變").confidence == HIGH      # 對照：沒貼標頭是 high
    s = note(conn, t, body)
    assert (s.confidence, s.case_id) == (MEDIUM, cid) and not s.auto_assignable
    assert any("外部來信" in r for r in s.reasons)
    r = ingest_file(conn, CFG, t, "筆記_甲_1005.txt", body.encode(), "業務A", base_date=date(2026, 10, 14))
    assert r["結果"].startswith("待歸案") and r["案件"] == ""


# ---------- 4. 標題規則：首行必須以該公司名開頭 ----------

@pytest.mark.parametrize("text", [
    "艾可新創 來電，他們之前用過禾豐食品股份有限公司，嫌貴",
    "我們是新創公司，之前在凱德物流股份有限公司工作，想了解客服委外",
    "新客戶來電，提到禾豐食品股份有限公司",
])
def test_r2p21_title_must_start_with_company(conn, text):
    t = tid(conn)
    mk(conn, t, "禾豐食品股份有限公司", "a@hefeng.example")
    mk(conn, t, "凱德物流股份有限公司", "k@kd.example")
    s = note(conn, t, text)
    assert s.confidence != HIGH and not s.auto_assignable, s.reasons


def test_r2p21_title_forms_that_stay_high(conn):
    t = tid(conn)
    cid = mk(conn, t, "禾豐食品股份有限公司", "a@hefeng.example")
    for text in ("禾豐食品股份有限公司來電\n預算不變", "10/7 禾豐食品股份有限公司 王小姐\n預算不變",
                 "2026年10月7日 禾豐食品股份有限公司\n預算不變"):
        s = note(conn, t, text)
        assert (s.confidence, s.case_id) == (HIGH, cid), text


def test_r2p21_materials_note_with_name_and_email_still_high(conn):
    t = tid(conn)
    cid = mk(conn, t, "恆青聯合會計師事務所", "chou.cw@hengqing-cpa.example.com")
    s = note(conn, t, "【教學用虛構資料】\n10/13 恆青聯合會計師事務所 周家瑋（行政經理）\n"
                      "chou.cw@hengqing-cpa.example.com / 02-2709-6612\n\n辦公室 60 坪，松山區")
    assert (s.confidence, s.case_id) == (HIGH, cid)
