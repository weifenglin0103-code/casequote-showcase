"""第三批：公司信箱收信（假 IMAP）與 AI 擷取（假 Gemini）。不連外網。"""
import json
from datetime import date

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import ai_extract as AI
from casemgr import cases as C
from casemgr import mail_fetch as MF
from casemgr.config import load_config
from casemgr.db import connect

CFG = load_config(FIX)
D = date(2026, 10, 14)


@pytest.fixture
def ctx():
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    return c, tid


def eml(uid, sender="王小姐 <wang@jia.example>", body="您好，想詢問客服委外，預計每小時 80 通。"):
    return (f"From: {sender}\r\nTo: sales@ly.example\r\nSubject: 詢價 {uid}\r\n"
            f"Date: Wed, 14 Oct 2026 10:00:00 +0800\r\nMessage-ID: <m{uid}@x>\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n\r\n" + body).encode()


class FakeIMAP:
    def __init__(self, msgs, validity=7):
        self.msgs, self.validity, self.searches, self.peek = msgs, validity, [], True

    def select(self, folder, readonly=False):
        assert readonly
        return "OK", [str(len(self.msgs)).encode()]

    def response(self, code):
        return "OK", [str(self.validity).encode()]

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            self.searches.append(args[-1])
            return "OK", [" ".join(str(u) for u in sorted(self.msgs)).encode()]
        uid, what = args
        self.peek = self.peek and "PEEK" in what
        return "OK", [(b"x", self.msgs[int(uid)]), b")"]

    def logout(self):
        pass


BOX = MF.Mailbox("sales@ly.example", "abcd efgh")


def test_fetch_imports_then_only_new(ctx):
    c, tid = ctx
    fake = FakeIMAP({3: eml(3), 5: eml(5, body="第二封，每小時 100 通")})
    r = MF.fetch_new(c, CFG, tid, BOX, today=D, connect=lambda b: fake)
    assert r["收到"] == 2 and not r["錯誤"] and fake.peek and fake.searches[0].startswith("SINCE")
    assert MF.last_uid(c, tid, BOX) == (7, 5)
    fake.msgs[9] = eml(9, body="第三封")
    r = MF.fetch_new(c, CFG, tid, BOX, today=D, connect=lambda b: fake)
    assert r["收到"] == 1 and fake.searches[-1] == "UID 6:*"
    assert c.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 3


def test_same_mail_twice_counted_once(ctx):
    c, tid = ctx
    fake = FakeIMAP({1: eml(1), 2: eml(1)})       # 同一封信出現兩次（例如被複製到別的標籤）
    MF.fetch_new(c, CFG, tid, BOX, today=D, connect=lambda b: fake)
    assert c.execute("SELECT COUNT(*) FROM sources WHERE duplicate_of IS NULL").fetchone()[0] == 1


def test_login_failure_reported(ctx):
    c, tid = ctx

    def boom(_):
        raise OSError("no network")
    r = MF.fetch_new(c, CFG, tid, BOX, today=D, connect=boom)
    assert "無法登入" in r["錯誤"] and r["收到"] == 0


def test_mailbox_from_secret():
    assert MF.Mailbox.from_secret({"user": "a@b.c"}) is None
    assert MF.Mailbox.from_secret({"user": "a@b.c", "app_password": "ab cd"}).app_password == "abcd"
    assert MF.mask_address("sales@ly.example") == "s****@ly.example"


# ---------- AI 擷取 ----------

def _case_with_source(c, tid, body):
    cid = C.find_or_create_case(c, tid, "甲公司", "wang@jia.example", D, "x").case_id
    sid, _ = C.register_source(c, tid, cid, "客戶來信", D, body, ref="M1")
    return cid, sid


def ai_reply(*items):
    return lambda prompt: [{"field": f, "value_json": json.dumps(v, ensure_ascii=False), "quote": q,
                            "approximate": a} for f, v, q, a in items]


def test_ai_adds_vetted_candidates_only(ctx):
    c, tid = ctx
    body = "王小姐您好，聯絡我 0912-345-678 或 wang@jia.example。預計每小時約 80 通，11 月開始。"
    cid, sid = _case_with_source(c, tid, body)
    seen = {}

    def caller(prompt):
        seen["p"] = prompt
        return ai_reply(("contact", "王小姐", "王小姐您好", False),
                        ("budget", 70000, "預算七萬", False),          # 原句不在內文 → 丟掉
                        ("nope", 1, "王小姐", False))(prompt)           # 未知欄位 → 丟掉
    r = AI.extract_case(c, CFG, tid, cid, "業務A", "k", caller=caller)
    assert "0912" not in seen["p"] and "wang@jia" not in seen["p"] and "[電話]" in seen["p"]
    assert r["新增"] == 1 and len(r["丟掉"]) == 2
    row = c.execute("SELECT field, extractor FROM candidates").fetchone()
    assert tuple(row) == ("contact", "AI")
    v = next(v for v in C.field_views(c, CFG, tid, cid) if v.field.code == "contact")
    assert v.status == "建議值" and "AI 建議值" in v.note
    # 同一來源不重跑
    assert AI.extract_case(c, CFG, tid, cid, "業務A", "k", caller=caller)["來源數"] == 0


def test_ai_skips_suspicious_and_bad_types(ctx):
    c, tid = ctx
    cid, sid = _case_with_source(c, tid, "開始日期是下個月初")
    r = AI.extract_case(c, CFG, tid, cid, "業務A", "k",
                        caller=ai_reply(("start_date", "下個月初", "開始日期是下個月初", False)))
    assert r["新增"] == 0 and "型別" in r["丟掉"][0]
    c.execute("UPDATE sources SET suspicious=1")
    c.commit()
    assert AI.extract_case(c, CFG, tid, cid, "業務A", "k", caller=ai_reply(), redo=True)["來源數"] == 0


def test_gemini_errors_become_case_errors(monkeypatch):
    import urllib.error

    def fail(*a, **k):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(AI.urllib.request, "urlopen", fail)
    with pytest.raises(C.CaseError, match="連不到"):
        AI.call_gemini("p", "k")
