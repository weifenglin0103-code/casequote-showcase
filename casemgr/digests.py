"""資料摘要確認與分級：主管、總經理只看負責業務確認過的摘要與節錄，原始來信、逐字稿與筆記全文只有負責業務看得到。

- 只有案件負責業務可以新增、修改、確認或刪除摘要；草稿內容只有負責業務看得到。
- 主管看到草稿時只知道「有一份待確認的摘要」，看不到內容；確認後才看得到摘要與節錄。
- 確認後若再修改，狀態退回草稿，需要重新確認（避免主管看到未經確認的改動）。
- 不用 AI：摘要由業務撰寫；節錄可從該來源已擷取的原句帶入。
"""
from __future__ import annotations

import json
from typing import Optional

from .cases import CaseError, get_case, log_event

DRAFT, CONFIRMED = "草稿", "已確認"
MAX_PER_CASE = 50
MAX_SUMMARY = 1500
MAX_EXCERPTS = 6
MAX_EXCERPT_LEN = 300


def is_owner(conn, tenant_id: int, case_id: int, name: str) -> bool:
    owner = get_case(conn, tenant_id, case_id)["owner"]
    return bool(owner) and owner.strip() == (name or "").strip()


def _require_owner(conn, tenant_id: int, case_id: int, actor: str) -> None:
    if not is_owner(conn, tenant_id, case_id, actor):
        raise CaseError("只有案件負責業務可以新增、修改或確認資料摘要")


def _clean(summary: str, excerpts) -> tuple[str, list[str]]:
    summary = (summary or "").strip()
    if len(summary) > MAX_SUMMARY:
        raise CaseError(f"摘要最多 {MAX_SUMMARY} 字（目前 {len(summary)} 字）")
    items = [str(x).strip() for x in (excerpts or []) if str(x).strip()]
    if len(items) > MAX_EXCERPTS:
        raise CaseError(f"節錄最多 {MAX_EXCERPTS} 句")
    if any(len(x) > MAX_EXCERPT_LEN for x in items):
        raise CaseError(f"每句節錄最多 {MAX_EXCERPT_LEN} 字")
    return summary, items


def case_sources(conn, tenant_id: int, case_id: int) -> list[dict]:
    """可做摘要的來源（排除重複轉寄）。"""
    return [dict(r) for r in conn.execute(
        "SELECT id, kind, ref, received_on, sender, body FROM sources WHERE tenant_id=? AND case_id=?"
        " AND duplicate_of IS NULL ORDER BY received_on, id", (tenant_id, case_id))]


def suggested_excerpts(conn, tenant_id: int, source_id: int) -> list[str]:
    """該來源已擷取的原句（需求欄位的依據），供節錄帶入。"""
    rows = conn.execute("SELECT DISTINCT c.quote FROM candidates c JOIN sources s ON s.id=c.source_id"
                        " WHERE s.tenant_id=? AND c.source_id=? AND c.quote<>'' ORDER BY c.id", (tenant_id, source_id))
    return [r[0] for r in rows][:MAX_EXCERPTS]


def add_digest(conn, tenant_id: int, case_id: int, actor: str, title: str, summary: str = "",
               excerpts=(), source_id: Optional[int] = None) -> int:
    _require_owner(conn, tenant_id, case_id, actor)
    title = (title or "").strip()[:100]
    if not title:
        raise CaseError("請填摘要標題")
    if source_id is not None and not conn.execute(
            "SELECT 1 FROM sources WHERE id=? AND tenant_id=? AND case_id=?", (source_id, tenant_id, case_id)).fetchone():
        raise CaseError("這個來源不屬於本案")
    n = conn.execute("SELECT COUNT(*) FROM case_digests WHERE tenant_id=? AND case_id=?", (tenant_id, case_id)).fetchone()[0]
    if n >= MAX_PER_CASE:
        raise CaseError(f"每案最多 {MAX_PER_CASE} 份摘要，請先刪除不需要的")
    summary, items = _clean(summary, excerpts)
    cur = conn.execute("INSERT INTO case_digests (tenant_id, case_id, source_id, title, summary, excerpts, created_by)"
                       " VALUES (?,?,?,?,?,?,?)",
                       (tenant_id, case_id, source_id, title, summary, json.dumps(items, ensure_ascii=False), actor))
    log_event(conn, tenant_id, case_id, "新增資料摘要", actor, digest_id=cur.lastrowid, title=title)
    conn.commit()
    return cur.lastrowid


def _get(conn, tenant_id: int, digest_id: int):
    row = conn.execute("SELECT * FROM case_digests WHERE id=? AND tenant_id=?", (digest_id, tenant_id)).fetchone()
    if row is None:
        raise CaseError("找不到這份摘要，請重新整理")
    return row


def update_digest(conn, tenant_id: int, digest_id: int, actor: str, action: str,
                  summary: Optional[str] = None, excerpts=None) -> str:
    """action：save（存草稿）／confirm（確認後主管可看）／delete。回傳新狀態或「已刪除」。"""
    if action not in ("save", "confirm", "delete"):
        raise CaseError("操作有誤")
    row = _get(conn, tenant_id, digest_id)
    _require_owner(conn, tenant_id, row["case_id"], actor)
    if action == "delete":
        conn.execute("DELETE FROM case_digests WHERE id=?", (digest_id,))
        log_event(conn, tenant_id, row["case_id"], "刪除資料摘要", actor, digest_id=digest_id, title=row["title"])
        conn.commit()
        return "已刪除"
    summary, items = _clean(row["summary"] if summary is None else summary,
                            json.loads(row["excerpts"]) if excerpts is None else excerpts)
    if action == "confirm":
        if not summary:
            raise CaseError("摘要不能空白")
        conn.execute("UPDATE case_digests SET summary=?, excerpts=?, status=?, confirmed_by=?, confirmed_at=datetime('now'),"
                     " updated_at=datetime('now') WHERE id=?",
                     (summary, json.dumps(items, ensure_ascii=False), CONFIRMED, actor, digest_id))
        status = CONFIRMED
    else:
        changed = summary != row["summary"] or items != json.loads(row["excerpts"])
        status = DRAFT if changed or row["status"] == DRAFT else row["status"]
        conn.execute("UPDATE case_digests SET summary=?, excerpts=?, status=?, updated_at=datetime('now')"
                     + (", confirmed_by=NULL, confirmed_at=NULL" if status == DRAFT else "") + " WHERE id=?",
                     (summary, json.dumps(items, ensure_ascii=False), status, digest_id))
    log_event(conn, tenant_id, row["case_id"], "確認資料摘要" if action == "confirm" else "修改資料摘要", actor,
              digest_id=digest_id, status=status)
    conn.commit()
    return status


def list_digests(conn, tenant_id: int, case_id: int, viewer: str) -> list[dict]:
    """依身分過濾：負責業務看全部；其他人只看已確認的內容，草稿只顯示標題與狀態。"""
    owner = is_owner(conn, tenant_id, case_id, viewer)
    out = []
    for r in conn.execute("SELECT d.*, s.kind AS source_kind, s.ref AS source_ref FROM case_digests d"
                          " LEFT JOIN sources s ON s.id=d.source_id WHERE d.tenant_id=? AND d.case_id=?"
                          " ORDER BY d.id DESC", (tenant_id, case_id)):
        d = dict(r)
        d["excerpts"] = json.loads(d["excerpts"])
        if not owner and d["status"] != CONFIRMED:
            d = {k: d[k] for k in ("id", "title", "status", "source_kind", "source_ref", "created_by", "created_at")}
            d.update(summary=None, excerpts=[], hidden=True)
        out.append(d)
    return out


def pending_count(conn, tenant_id: int, owner: str) -> int:
    """負責業務還沒確認的摘要數（給工作台提醒）。"""
    return conn.execute("SELECT COUNT(*) FROM case_digests d JOIN cases c ON c.id=d.case_id"
                        " WHERE d.tenant_id=? AND d.status=? AND c.owner=?", (tenant_id, DRAFT, owner)).fetchone()[0]
