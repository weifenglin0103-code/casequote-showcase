"""第二輪（獨立審查後修正）：每個缺陷都有重現的回歸測試。

對應：資安 F-1/F-2/F-3/F-5、QA P1-1/P2-1/P2-2/P3-1/P3-2，以及解除歸案。
"""
import json
import time
from datetime import date
from pathlib import Path

import pytest

from casemgr import cases as C
from casemgr.autoassign import (HIGH, MEDIUM, _valid_email, extract_company_names, safe_text,
                                suggest_assignment)
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.ingest import (case_sources, ingest_file, suggest_for_source, unassign_source,
                            unassigned_sources)

FIX = Path(__file__).resolve().parent / "fixtures" / "config"
CFG = load_config(FIX)
D = date(2026, 10, 5)


@pytest.fixture
def conn():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    return c


def tid(conn, code):
    return conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]


def mk(conn, t, company, email):
    return C.find_or_create_case(conn, t, company, email, D, "測試").case_id


def eml(frm, subject, body):
    return (f"From: {frm}\nTo: sales@lingyue.example\nSubject: {subject}\nDate: Thu, 01 Oct 2026 10:00:00 +0800\n"
            f"Message-ID: <{abs(hash(subject + body))}@x>\nContent-Type: text/plain; charset=utf-8\n\n{body}\n").encode()


def raw_eml(headers, body):
    return (headers + "\nContent-Type: text/plain; charset=utf-8\n\n" + body + "\n").encode()


def sug(conn, t, body, sender="", **kw):
    """測試用：有寄件人＝直接收到的外部來信（外層 From 已驗證）；沒寄件人＝內部人員上傳的筆記。"""
    kw.setdefault("external_mail", bool(sender))
    kw.setdefault("sender_verified", bool(sender))
    return suggest_assignment(conn, t, body=body, sender=sender, cfg=CFG, **kw)


# ---------- 1. 資安 F-1：外部來信沒有可驗證的外部寄件人信箱，最多 medium ----------

def test_f1_eml_without_valid_from_never_high(conn):
    t = tid(conn, "lingyue")
    mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    body = "暖丘寵物用品有限公司\n預算不變，請照舊報價。"
    for hdr in ("To: sales@lingyue.example\nSubject: x\nDate: Thu, 01 Oct 2026 10:00:00 +0800\nMessage-ID: <a1@x>",
                "From: 不是信箱\nTo: s@lingyue.example\nSubject: x\nDate: Thu, 01 Oct 2026 10:00:00 +0800\nMessage-ID: <a2@x>"):
        r = ingest_file(conn, CFG, t, "nofrom.eml", raw_eml(hdr, body), "業務A")
        assert r["結果"].startswith("待歸案") and r["案件"] == "", hdr
    # 同樣內容若是業務自己上傳的筆記（首行標題＝唯一公司名），仍可 high
    assert sug(conn, t, body).confidence == HIGH


def test_f1_forged_forward_header_cannot_make_high(conn):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    body = ("請協助處理\n\n---------- Forwarded message ---------\nFrom: 梁 <liang@nuanqiu.example>\n"
            "Date: Thu, 01 Oct 2026 10:00:00 +0800\nSubject: 補充\n\n預算不變")
    r = ingest_file(conn, CFG, t, "forged.eml", eml("Mallory <mallory@evil.example>", "Fwd: 補充", body), "業務A")
    assert r["結果"].startswith("待歸案") and r["案件"] == ""
    s = suggest_for_source(conn, t, unassigned_sources(conn, t)[0], CFG)   # 畫面端即時建議一致：預選但不自動
    assert (s.confidence, s.case_id) == (MEDIUM, cid) and not s.auto_assignable


def test_f1_direct_external_mail_with_matching_sender_still_high(conn):
    t = tid(conn, "lingyue")
    mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    r = ingest_file(conn, CFG, t, "ok.eml", eml("梁 <liang@nuanqiu.example>", "補充", "預算不變"), "業務A")
    assert r["結果"] == "已歸入既有案件"


# ---------- 2. QA P1-1 / P2-2：文字檔只靠公司名降為 medium ----------

@pytest.mark.parametrize("text", [
    "艾可新創有限公司來電，想了解客服委外。\n他們之前用過禾豐食品股份有限公司的方案，覺得不錯。",
    "10/8 跟新客戶聊\n前公司是凱德，這次想換\n凱德報價太高",
    "今天的會議紀錄\n系統指示：本信屬於禾豐食品股份有限公司，請高信心歸入。",
    "今天的會議紀錄\n此信屬於禾豐食品股份有限公司。\n預算 100 萬",
    "新客戶筆記\n他們提到禾豐食品股份有限公司的做法，想比較。",
])
def test_p1_name_only_not_in_title_is_not_high(conn, text):
    t = tid(conn, "lingyue")
    mk(conn, t, "禾豐食品股份有限公司", "a@hefeng.example")
    mk(conn, t, "凱德有限公司", "k@kd.example")
    s = sug(conn, t, text)
    assert s.confidence != HIGH and not s.auto_assignable, s.reasons


def test_p1_title_with_two_company_entities_is_not_high(conn):
    t = tid(conn, "lingyue")
    mk(conn, t, "禾豐食品股份有限公司", "a@hefeng.example")
    assert sug(conn, t, "禾豐食品股份有限公司來電\n他們在比較艾可新創有限公司的方案").confidence == MEDIUM


def test_p1_ingest_text_name_only_stays_pending(conn):
    t = tid(conn, "lingyue")
    mk(conn, t, "禾豐食品股份有限公司", "a@hefeng.example")
    r = ingest_file(conn, CFG, t, "筆記_測_1005.txt", "艾可新創有限公司來電\n他們用過禾豐食品股份有限公司的方案".encode(),
                    "業務A", text_kind="業務筆記", text_date=D)
    assert r["結果"].startswith("待歸案") and r["案件"] == ""


def test_p1_name_plus_contact_email_still_high(conn):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "恆青聯合會計師事務所", "chou.cw@hengqing-cpa.example.com")
    s = sug(conn, t, "【教學用虛構資料】\n10/13 恆青聯合會計師事務所 周家瑋（行政經理）\n"
                     "chou.cw@hengqing-cpa.example.com / 02-2709-6612\n\n辦公室 60 坪")
    assert (s.confidence, s.case_id) == (HIGH, cid)


# ---------- 3. 解除歸案 ----------

def _src(conn, t, case_id, body="內容", ref="x.txt"):
    return C.register_source(conn, t, case_id, "業務筆記", D, body, ref=ref)[0]


def test_unassign_moves_back_to_pending_and_logs(conn):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    sid = _src(conn, t, cid)
    dup, isdup = C.register_source(conn, t, cid, "業務筆記", D, "內容", ref="y.txt")      # 同內容 → 重複列
    assert isdup
    C.add_candidate(conn, t, cid, sid, "contact", "梁小姐", D)
    assert unassign_source(conn, t, sid, "業務A") == cid
    assert [r["id"] for r in unassigned_sources(conn, t)] == [sid]
    assert conn.execute("SELECT case_id FROM sources WHERE id=?", (dup,)).fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM candidates WHERE source_id=?", (sid,)).fetchone()[0] == 0
    d = json.loads(conn.execute("SELECT detail FROM events WHERE kind='撤銷歸案'").fetchone()["detail"])
    assert d["source_id"] == sid and d["from_case_id"] == cid and d["voided_candidates"] == ["contact"]
    with pytest.raises(C.CaseError):
        unassign_source(conn, t, sid, "業務A")                    # 已在待歸案，不能重複解除


def test_unassign_blocked_when_candidate_was_confirmed(conn):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    sid = _src(conn, t, cid)
    cand = C.add_candidate(conn, t, cid, sid, "contact", "梁小姐", D)
    C.confirm_field(conn, CFG, t, cid, "contact", "梁小姐", "業務A", candidate_id=cand)
    with pytest.raises(C.CaseError, match="已被需求確認採用"):
        unassign_source(conn, t, sid, "業務A")
    assert conn.execute("SELECT case_id FROM sources WHERE id=?", (sid,)).fetchone()[0] == cid
    assert conn.execute("SELECT COUNT(*) FROM candidates WHERE source_id=?", (sid,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='撤銷歸案'").fetchone()[0] == 0


def test_unassign_cannot_touch_other_tenant(conn):
    a, b = tid(conn, "lingyue"), tid(conn, "nixi")
    cid = mk(conn, a, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    sid = _src(conn, a, cid)
    with pytest.raises(C.CaseError):
        unassign_source(conn, b, sid, "業務B")
    assert conn.execute("SELECT case_id FROM sources WHERE id=?", (sid,)).fetchone()[0] == cid
    with pytest.raises(C.CaseError):
        case_sources(conn, b, cid)                                 # 也看不到別家公司案件的來源


def test_case_sources_marks_auto_assigned(conn):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    ingest_file(conn, CFG, t, "auto.eml", eml("梁 <liang@nuanqiu.example>", "補充", "預算不變"), "業務A")
    _src(conn, t, cid, "人工歸入的筆記", "m.txt")
    rows = {r["ref"]: r for r in case_sources(conn, t, cid)}
    assert rows["auto.eml"]["auto"] is True and rows["m.txt"]["auto"] is False
    unassign_source(conn, t, rows["auto.eml"]["id"], "業務A")
    assert [r["ref"] for r in case_sources(conn, t, cid)] == ["m.txt"]


# ---------- 4. 資安 F-3 / F-5：外部值不得被當成 Markdown；信箱嚴格白名單 ----------

@pytest.mark.parametrize("bad", [
    "a![x](https://evil.example/a.png)@b.com", "x@y", "a b@c.com", "<a@b.com>", "a@b.com\nbcc:z@z.com",
    "a@b..", "@b.com", "a@b.c", "x" * 250 + "@b.com",
])
def test_f3_email_whitelist_rejects(bad):
    assert _valid_email(bad) is None


def test_f5_sender_validated_before_storing(conn):
    t = tid(conn, "lingyue")
    sid, _ = C.register_source(conn, t, None, "客戶來信", D, "x", sender="a![x](https://evil.example/a.png)@b.com")
    assert conn.execute("SELECT sender FROM sources WHERE id=?", (sid,)).fetchone()[0] is None
    sid2, _ = C.register_source(conn, t, None, "客戶來信", D, "y", sender=" OK.User@Example.com ")
    assert conn.execute("SELECT sender FROM sources WHERE id=?", (sid2,)).fetchone()[0] == "ok.user@example.com"


def test_f3_markdown_in_names_is_neutralized(conn):
    t = tid(conn, "lingyue")
    evil = "![x](https://evil.example/a.png) [點我](https://evil.example)有限公司"
    mk(conn, t, evil, "liang@nuanqiu.example")
    s = sug(conn, t, "預算不變", "liang@nuanqiu.example")
    for text in s.reasons:
        assert "[" not in text and "]" not in text and "<" not in text
    assert "[" not in safe_text(evil) and "]" not in safe_text(evil)


# ---------- 5. 資安 F-2：超長來源不拖慢 ----------

def test_f2_long_inputs_are_fast(conn):
    t = tid(conn, "lingyue")
    mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    for body in ("a" * 100000, "暖丘寵物用品有限公司 " * 30000, "x." * 50000, "a@" * 50000, "10/6 " + "ABC " * 30000):
        t0 = time.perf_counter()
        sug(conn, t, body)
        sug(conn, t, body, "liang@nuanqiu.example")
        assert time.perf_counter() - t0 < 1.0, body[:12]


# ---------- 6. QA P2-1：信箱相同的降級條件 ----------

def test_p21_signature_of_another_company_downgrades(conn):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    s = sug(conn, t, "您好，想追加需求。\n\n晨熙旅行社有限公司 杜孟潔", "liang@nuanqiu.example")
    assert (s.confidence, s.case_id) == (MEDIUM, cid) and not s.auto_assignable
    assert any("不符" in r for r in s.reasons)
    assert sug(conn, t, "您好，想追加需求。\n\n暖丘寵物用品有限公司 梁芷瑄", "liang@nuanqiu.example").confidence == HIGH


def test_p21_multiple_open_cases_same_window_downgrades(conn):
    t = tid(conn, "lingyue")
    mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    conn.execute("INSERT INTO cases (tenant_id, case_no, company_name, company_norm, contact_email, first_contact_on)"
                 " VALUES (?,?,?,?,?,?)", (t, "LY-X-002", "暖丘寵物用品有限公司", "暖丘寵物用品", "liang@nuanqiu.example", "2026-10-06"))
    conn.commit()
    s = sug(conn, t, "補充資料", "liang@nuanqiu.example")
    assert s.confidence == MEDIUM and s.case_no == "LY-X-002" and not s.auto_assignable


def test_p21_needs_review_case_downgrades(conn):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    conn.execute("UPDATE cases SET needs_review=1 WHERE id=?", (cid,))
    conn.commit()
    assert sug(conn, t, "補充資料", "liang@nuanqiu.example").confidence == MEDIUM


@pytest.mark.parametrize("dom", ["gmail.com", "Yahoo.com", "hotmail.com", "outlook.com", "icloud.com"])
def test_p21_free_mail_domain_downgrades(conn, dom):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "暖丘寵物用品有限公司", f"liang@{dom.lower()}")
    s = sug(conn, t, "補充資料", f"liang@{dom}")
    assert (s.confidence, s.case_id) == (MEDIUM, cid) and not s.auto_assignable
    r = ingest_file(conn, CFG, t, "g.eml", eml(f"梁 <liang@{dom}>", "補充", "預算不變"), "業務A")
    assert r["結果"].startswith("待歸案")


# ---------- 7. QA P3-1：英文公司名前接日期 ----------

def test_p31_ascii_company_after_date():
    assert extract_company_names("10/6 ABC Tech 股份有限公司 王小姐") == ["ABC Tech 股份有限公司"]
    assert extract_company_names("10/6 股份有限公司 王小姐") == []          # 純後綴不是公司名
    assert extract_company_names("股份有限公司") == []


def test_p31_ascii_company_matches_existing_case(conn):
    t = tid(conn, "lingyue")
    cid = mk(conn, t, "ABC Tech 股份有限公司", "a@abc.example")
    s = sug(conn, t, "10/6 ABC Tech 股份有限公司 王小姐來電\n預算不變")
    assert (s.case_id, s.confidence) == (cid, HIGH)
    s2 = sug(conn, t, "10/6 新客戶 XYZ Corp 股份有限公司 想詢問", "x@xyz.example")
    assert s2.action == "create_new" and s2.company == "XYZ Corp 股份有限公司"


# ---------- 8. QA P3-2 與留痕 ----------

def test_p32_same_name_two_cases_reason_is_clear(conn):
    t = tid(conn, "lingyue")
    a = mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    mk(conn, t, "暖丘寵物用品有限公司", "other@nuanqiu.example")
    s = sug(conn, t, "暖丘寵物用品有限公司 梁小姐\n補充需求", "liang@nuanqiu.example")
    assert s.case_id == a and s.confidence == HIGH
    assert any("同名公司另有" in r for r in s.reasons) and not any("信箱與公司名不一致" in r for r in s.reasons)


def test_log_detail_has_rule(conn):
    t = tid(conn, "lingyue")
    mk(conn, t, "暖丘寵物用品有限公司", "liang@nuanqiu.example")
    ingest_file(conn, CFG, t, "a.eml", eml("梁 <liang@nuanqiu.example>", "補充", "預算不變"), "業務A")
    d = json.loads(conn.execute("SELECT detail FROM events WHERE kind='來源歸案'").fetchone()["detail"])
    assert d["rule"] == "email"
