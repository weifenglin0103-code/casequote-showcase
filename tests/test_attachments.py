import io
from datetime import date

import pytest

FIX = __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "config"
from casemgr import attachments as ATT
from casemgr import cases as C
from casemgr.config import load_config
from casemgr.db import connect
from casemgr.db_sync import LocalStore

CFG = load_config(FIX)


@pytest.fixture
def ctx(tmp_path):
    c = connect(":memory:")
    C.seed_tenants(c, CFG)
    tid = c.execute("SELECT id FROM tenants WHERE code='lingyue'").fetchone()["id"]
    cid = C.find_or_create_case(c, tid, "甲公司", "a@jia.example", date(2026, 10, 1), "x").case_id
    c.execute("UPDATE cases SET owner='業務A' WHERE id=?", (cid,))
    c.commit()
    return c, tid, cid, LocalStore(tmp_path / "att")


def docx_bytes(text):
    from docx import Document
    d = Document()
    d.add_paragraph(text)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def test_owner_only_and_roundtrip(ctx):
    c, tid, cid, store = ctx
    with pytest.raises(C.CaseError, match="負責業務"):
        ATT.upload(c, store, tid, cid, "需求.txt", b"hello", "主管A")
    aid = ATT.upload(c, store, tid, cid, "../需求單.txt", "每小時約 80 通".encode(), "業務A")
    [a] = ATT.list_for(c, tid, cid)
    assert a["name"] == "需求單.txt" and a["size"] > 0
    assert ATT.download(c, store, tid, aid, "業務A")[2] == "每小時約 80 通".encode()
    with pytest.raises(C.CaseError, match="負責業務"):
        ATT.download(c, store, tid, aid, "主管A")
    with pytest.raises(C.CaseError, match="上傳過"):
        ATT.upload(c, store, tid, cid, "copy.txt", "每小時約 80 通".encode(), "業務A")


def test_type_size_and_tamper(ctx):
    c, tid, cid, store = ctx
    with pytest.raises(C.CaseError, match="格式"):
        ATT.upload(c, store, tid, cid, "virus.exe", b"x", "業務A")
    with pytest.raises(C.CaseError, match="過大"):
        ATT.upload(c, store, tid, cid, "big.pdf", b"x" * (ATT.MAX_BYTES + 1), "業務A")
    aid = ATT.upload(c, store, tid, cid, "a.txt", b"abcdef", "業務A")
    key = c.execute("SELECT storage_key FROM case_attachments WHERE id=?", (aid,)).fetchone()[0]
    store.upload(key, b"changed")
    with pytest.raises(C.CaseError, match="無法載入附件"):
        ATT.download(c, store, tid, aid, "業務A")


def test_to_source_and_delete(ctx):
    c, tid, cid, store = ctx
    aid = ATT.upload(c, store, tid, cid, "需求單.docx", docx_bytes("活動人數 150 人，預算 7 萬"), "業務A")
    sid = ATT.to_source(c, CFG, store, tid, aid, "業務A", date(2026, 10, 14))
    body = c.execute("SELECT body, case_id, ref FROM sources WHERE id=?", (sid,)).fetchone()
    assert "150 人" in body["body"] and body["case_id"] == cid and body["ref"] == "需求單.docx"
    with pytest.raises(C.CaseError, match="已經轉成來源"):
        ATT.to_source(c, CFG, store, tid, aid, "業務A", date(2026, 10, 14))
    img = ATT.upload(c, store, tid, cid, "現場.png", b"\x89PNG....", "業務A")
    with pytest.raises(C.CaseError, match="圖片"):
        ATT.to_source(c, CFG, store, tid, img, "業務A", date(2026, 10, 14))
    ATT.delete(c, store, tid, img, "業務A")
    assert [a["name"] for a in ATT.list_for(c, tid, cid)] == ["需求單.docx"]


def test_local_store_blocks_path_escape(tmp_path):
    s = LocalStore(tmp_path / "att")
    with pytest.raises(ValueError):
        s.upload("../../evil.txt", b"x")
