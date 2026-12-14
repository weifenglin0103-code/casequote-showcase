"""歷史匯入原始檔封存：檔案本體放附件儲存區（Supabase Storage 或本機），資料庫只記索引。
和可編輯的案件、歷史報價分開；同一家公司同一份檔案（SHA-256 相同）只存一次。"""
from __future__ import annotations

import hashlib
import json
from typing import Optional


def _key(tenant_id: int, sha: str, filename: str) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    ext = ext if ext.isalnum() and len(ext) <= 5 else "bin"
    return f"archives/t{tenant_id}/history/{sha}.{ext}"


def archive(conn, store, tenant_id: int, filename: str, data: bytes, stats: dict, actor: str) -> bool:
    """封存一份原始檔；已封存過回傳 False。"""
    sha = hashlib.sha256(data).hexdigest()
    if conn.execute("SELECT 1 FROM history_archives WHERE tenant_id=? AND sha256=?", (tenant_id, sha)).fetchone():
        return False
    key = _key(tenant_id, sha, filename)
    store.upload(key, data)
    keep = {k: stats.get(k) for k in ("rows", "cases_created", "quotes", "duplicates", "anomalies")}
    conn.execute("INSERT INTO history_archives (tenant_id, filename, sha256, size, storage_key, stats, imported_by)"
                 " VALUES (?,?,?,?,?,?,?)", (tenant_id, filename[:200], sha, len(data), key,
                                             json.dumps(keep, ensure_ascii=False), actor))
    conn.commit()
    return True


def listing(conn, tenant_id: int) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM history_archives WHERE tenant_id=? ORDER BY id DESC", (tenant_id,)):
        s = json.loads(r["stats"] or "{}")
        d = dict(r)
        d["summary"] = f"{s.get('rows', 0)} 列、新建 {s.get('cases_created', 0)} 案、報價 {s.get('quotes', 0)} 筆"
        out.append(d)
    return out


def read(conn, store, tenant_id: int, archive_id: int) -> Optional[bytes]:
    r = conn.execute("SELECT storage_key FROM history_archives WHERE id=? AND tenant_id=?",
                     (archive_id, tenant_id)).fetchone()
    return store.download(r["storage_key"]) if r else None
