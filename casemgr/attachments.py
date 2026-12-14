"""案件附件：檔案存在 Supabase Storage（未設定時存本機 data/attachments/），資料庫只記中繼資料。

權限（與 Apps Script 版相同）：
- 只有案件負責業務可以上傳、下載、刪除，或把附件轉成文字來源。
- 業務主管與總經理只看得到附件清單（檔名、大小、上傳者），看不到原檔；內容請看負責業務確認過的資料摘要。
附件轉成文字來源後，可用「AI 擷取建議值」找需求值、用「AI 產生摘要草稿」寫摘要，流程與一般來源相同。
"""
from __future__ import annotations

import hashlib
import io
import re
from datetime import date
from pathlib import PurePosixPath
from typing import Optional

from .cases import CaseError, get_case, log_event, register_source

MAX_BYTES = 15 * 1024 * 1024
MAX_PER_CASE = 50
TYPES = {"pdf": "application/pdf",
         "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "txt": "text/plain", "csv": "text/csv", "eml": "message/rfc822",
         "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}
TEXT_TYPES = {"pdf", "docx", "xlsx", "txt", "csv", "eml"}


def _ext(name: str) -> str:
    return PurePosixPath(name or "").suffix.lower().lstrip(".")


def _owner_only(conn, tenant_id: int, case_id: int, actor: str, what: str) -> None:
    owner = (get_case(conn, tenant_id, case_id)["owner"] or "").strip()
    if not owner or owner != (actor or "").strip():
        raise CaseError(f"只有案件負責業務可以{what}附件")


def _clean_name(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", PurePosixPath(name or "").name).strip() or "附件"
    return name[:120]


def upload(conn, store, tenant_id: int, case_id: int, name: str, data: bytes, actor: str) -> int:
    _owner_only(conn, tenant_id, case_id, actor, "上傳")
    ext = _ext(name)
    if ext not in TYPES:
        raise CaseError(f"不支援的檔案格式（可用：{'、'.join(sorted(set(TYPES)))}）")
    if not data:
        raise CaseError("檔案是空的")
    if len(data) > MAX_BYTES:
        raise CaseError(f"檔案過大（上限 {MAX_BYTES // 1024 // 1024} MB）")
    n = conn.execute("SELECT COUNT(*) FROM case_attachments WHERE tenant_id=? AND case_id=? AND deleted_at IS NULL",
                     (tenant_id, case_id)).fetchone()[0]
    if n >= MAX_PER_CASE:
        raise CaseError(f"每案最多 {MAX_PER_CASE} 個附件")
    sha = hashlib.sha256(data).hexdigest()
    dup = conn.execute("SELECT name FROM case_attachments WHERE tenant_id=? AND case_id=? AND sha256=?"
                       " AND deleted_at IS NULL", (tenant_id, case_id, sha)).fetchone()
    if dup:
        raise CaseError(f"同一個檔案已上傳過（{dup['name']}）")
    key = f"attachments/t{tenant_id}/c{case_id}/{sha[:32]}.{ext}"
    store.upload(key, data)
    cur = conn.execute("INSERT INTO case_attachments (tenant_id, case_id, name, mime, size, sha256, storage_key,"
                       " uploaded_by) VALUES (?,?,?,?,?,?,?,?)",
                       (tenant_id, case_id, _clean_name(name), TYPES[ext], len(data), sha, key, actor))
    log_event(conn, tenant_id, case_id, "上傳附件", actor, attachment_id=cur.lastrowid, name=_clean_name(name),
              size=len(data))
    conn.commit()
    return cur.lastrowid


def list_for(conn, tenant_id: int, case_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, name, mime, size, uploaded_by, uploaded_at, source_id FROM case_attachments"
        " WHERE tenant_id=? AND case_id=? AND deleted_at IS NULL ORDER BY id DESC", (tenant_id, case_id))]


def _get(conn, tenant_id: int, attachment_id: int):
    row = conn.execute("SELECT * FROM case_attachments WHERE id=? AND tenant_id=? AND deleted_at IS NULL",
                       (attachment_id, tenant_id)).fetchone()
    if row is None:
        raise CaseError("找不到這個附件，請重新整理")
    return row


def download(conn, store, tenant_id: int, attachment_id: int, actor: str) -> tuple[str, str, bytes]:
    row = _get(conn, tenant_id, attachment_id)
    _owner_only(conn, tenant_id, row["case_id"], actor, "下載")
    data = store.download(row["storage_key"])
    if data is None or hashlib.sha256(data).hexdigest() != row["sha256"]:
        raise CaseError("無法載入附件：檔案遺失或內容不符，請重新上傳")
    return row["name"], row["mime"], data


def delete(conn, store, tenant_id: int, attachment_id: int, actor: str) -> None:
    row = _get(conn, tenant_id, attachment_id)
    _owner_only(conn, tenant_id, row["case_id"], actor, "刪除")
    conn.execute("UPDATE case_attachments SET deleted_at=datetime('now') WHERE id=?", (attachment_id,))
    log_event(conn, tenant_id, row["case_id"], "刪除附件", actor, attachment_id=attachment_id, name=row["name"])
    conn.commit()
    try:
        store.delete(row["storage_key"])
    except Exception:  # noqa: BLE001  檔案刪不掉不影響紀錄；之後可手動清理
        pass


def extract_text(name: str, data: bytes) -> str:
    """從附件取出文字（PDF、Word、Excel、純文字、EML）。取不到回傳空字串。"""
    ext = _ext(name)
    try:
        if ext == "pdf":
            from pypdf import PdfReader
            return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)
        if ext == "docx":
            from docx import Document
            doc = Document(io.BytesIO(data))
            parts = [p.text for p in doc.paragraphs]
            for t in doc.tables:
                parts += ["\t".join(c.text for c in r.cells) for r in t.rows]
            return "\n".join(parts)
        if ext == "xlsx":
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            return "\n".join("\t".join("" if v is None else str(v) for v in row)
                             for ws in wb.worksheets for row in ws.iter_rows(values_only=True))
        if ext in ("txt", "csv"):
            for enc in ("utf-8-sig", "cp950", "big5"):
                try:
                    return data.decode(enc)
                except UnicodeDecodeError:
                    continue
            return data.decode("utf-8", "replace")
        if ext == "eml":
            from email import policy
            from email.parser import BytesParser
            msg = BytesParser(policy=policy.default).parsebytes(data)
            part = msg.get_body(preferencelist=("plain", "html"))
            text = part.get_content() if part else ""
            return f"主旨：{msg['subject'] or ''}\n寄件者：{msg['from'] or ''}\n\n{text}"
    except Exception:  # noqa: BLE001  檔案損壞或加密
        return ""
    return ""


def to_source(conn, cfg, store, tenant_id: int, attachment_id: int, actor: str, received_on: date,
              kind: str = "客戶來信") -> int:
    """把附件文字存成本案的來源（之後可用 AI 擷取或寫摘要）。回傳來源 ID。"""
    row = _get(conn, tenant_id, attachment_id)
    _owner_only(conn, tenant_id, row["case_id"], actor, "轉換")
    if row["source_id"]:
        raise CaseError("這個附件已經轉成來源了")
    if _ext(row["name"]) not in TEXT_TYPES:
        raise CaseError("圖片沒有可讀取的文字，請改用文字說明登錄來源")
    _, _, data = download(conn, store, tenant_id, attachment_id, actor)
    text = extract_text(row["name"], data).strip()
    if len(text) < 5:
        raise CaseError("附件沒有可讀取的文字（可能是掃描檔或已加密）")
    sid, _dup = register_source(conn, tenant_id, row["case_id"], kind, received_on, text[:50000], ref=row["name"],
                                suspicious_patterns=cfg.common.suspicious_patterns)
    conn.execute("UPDATE case_attachments SET source_id=? WHERE id=?", (sid, attachment_id))
    log_event(conn, tenant_id, row["case_id"], "附件轉成來源", actor, attachment_id=attachment_id, source_id=sid)
    conn.commit()
    return sid
