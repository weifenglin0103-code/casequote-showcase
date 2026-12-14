"""跨公司素材批次歸檔（管理後台用）。

一次上傳多家試用公司的 .eml／.txt（或 zip），系統：
1. 判斷每個檔案屬於哪家公司：信件看收件人、寄件人、副本是哪家公司的員工信箱；
   筆記看檔名「筆記_<名字>」、逐字稿看內文「錄音者：<姓名>」對上哪家公司的員工。判斷不出來的不匯入、列出原因。
2. 依公司走既有的批次匯入與歸案（雜信隔離、轉寄去重、可疑內容標示、規則式歸案）。
3. 有候選值檔（預設用內建的 replay/新案候選_1014.json）時，依檔內的客戶公司、登記信箱與負責業務建立或歸入案件、
   指定負責業務、把來源歸到正確案件並寫入候選值。檔案不齊的案件略過並列出。
4. 原始檔另存一份為案件附件（Supabase Storage 的 attachments/t<公司>/c<案件>/），依公司、案件分開存放。
所有資料寫進 App 資料庫後，約 20 秒內自動備份到 Supabase。
"""
from __future__ import annotations

import email
import hashlib
import json
import re
from datetime import date
from email import policy
from email.utils import getaddresses
from pathlib import Path
from typing import Optional

from . import cases as C
from .extraction import import_candidates
from .ingest import ingest_file

DEFAULT_CANDIDATES = Path(__file__).resolve().parent.parent / "replay" / "新案候選_1014.json"


def _staff_index(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT s.name, s.email, s.tenant_id, t.code FROM staff s JOIN tenants t ON t.id=s.tenant_id WHERE s.active=1")]


def route(conn, name: str, data: bytes, staff=None) -> tuple[Optional[int], str]:
    """回傳（公司 ID, 判斷依據）；判斷不出來回傳 (None, 原因)。"""
    staff = staff if staff is not None else _staff_index(conn)
    low = name.lower()
    if low.endswith(".eml"):
        msg = email.message_from_bytes(data, policy=policy.default)
        addrs = {a.lower() for _, a in getaddresses([str(msg.get(h, "")) for h in ("to", "cc", "from")]) if a}
        hits = {s["tenant_id"]: s for s in staff if (s["email"] or "").lower() in addrs}
        if len(hits) == 1:
            s = next(iter(hits.values()))
            return s["tenant_id"], f"員工信箱 {s['email']}"
        domains = {a.split("@")[-1] for a in addrs}
        hits = {s["tenant_id"]: s for s in staff if (s["email"] or "").split("@")[-1].lower() in domains}
        if len(hits) == 1:
            s = next(iter(hits.values()))
            return s["tenant_id"], f"公司網域 {s['email'].split('@')[-1]}"
        return None, "信件的收寄件人對不上任何一家公司的員工信箱" if not hits else "信件同時寄給多家公司的員工"
    if low.endswith((".txt", ".md")):
        text = data.decode("utf-8-sig", errors="replace")
        stem = Path(name).stem
        m = re.match(r"筆記_([^_]+)", stem)
        who = m.group(1) if m else None
        if who is None:
            mm = re.search(r"錄音者[：:]\s*([^\s（(]+)", text)
            who = mm.group(1) if mm else None
        if not who:
            return None, "檔名不是「筆記_<名字>」，內文也沒有「錄音者：」"
        hits = {s["tenant_id"]: s for s in staff if s["name"] == who or s["name"].endswith(who)}
        if len(hits) == 1:
            s = next(iter(hits.values()))
            return s["tenant_id"], f"員工 {s['name']}"
        return None, f"「{who}」對不上任何一家公司的員工" if not hits else f"「{who}」在多家公司都有同名員工"
    return None, "只支援 .eml、.txt、.md"


def _attach(conn, store, tenant_id: int, case_id: int, name: str, data: bytes, actor: str) -> bool:
    """原始檔存為案件附件（管理者匯入，不受負責業務限制）。同一案同一檔不重複存。"""
    from .attachments import TYPES, _clean_name, _ext
    sha = hashlib.sha256(data).hexdigest()
    if conn.execute("SELECT 1 FROM case_attachments WHERE tenant_id=? AND case_id=? AND sha256=? AND deleted_at IS NULL",
                    (tenant_id, case_id, sha)).fetchone():
        return False
    ext = _ext(name)
    key = f"attachments/t{tenant_id}/c{case_id}/{sha[:32]}.{ext}"
    store.upload(key, data)
    conn.execute("INSERT INTO case_attachments (tenant_id, case_id, name, mime, size, sha256, storage_key, uploaded_by)"
                 " VALUES (?,?,?,?,?,?,?,?)", (tenant_id, case_id, _clean_name(name), TYPES.get(ext, "text/plain"),
                                               len(data), sha, key, actor))
    conn.commit()
    return True


def run(conn, cfg, files: list[tuple[str, bytes]], actor: str, store=None, candidates: Optional[dict] = None,
        base_date: Optional[date] = None) -> dict:
    """files：[(檔名, 內容)]。回傳 {"files": [...], "cases": [...], "skipped": [...]}。"""
    base_date = base_date or cfg.common.base_date or date.today()
    staff = _staff_index(conn)
    tenants = {r["id"]: dict(r) for r in conn.execute("SELECT id, code, name FROM tenants")}
    report, by_tenant = [], {}
    for name, data in files:
        tid, why = route(conn, name, data, staff)
        row = {"檔案": name, "公司": tenants[tid]["name"] if tid else "", "判斷依據": why, "結果": "", "案件": "",
               "負責業務": ""}
        if tid is None:
            row["結果"] = "未匯入"
        else:
            r = ingest_file(conn, cfg, tid, name, data, actor, base_date=base_date)
            row["結果"], row["案件"], row["_sid"] = r["結果"], r["案件"], r["來源ID"]
            by_tenant.setdefault(tid, []).append((name, data, row))
        report.append(row)

    cases_out, skipped = [], []
    if candidates:
        for tid, items in by_tenant.items():
            code = tenants[tid]["code"]
            have = {n for n, _, _ in items}
            specs = candidates.get("tenants", {}).get(code, [])
            ok = []
            for spec in specs:
                need = {s["file"] for s in spec["sources"]}
                if need <= have:
                    ok.append(spec)
                elif need & have:
                    skipped.append(f"{tenants[tid]['name']}・{spec['company']}：缺少 {'、'.join(sorted(need - have))}")
            if ok:
                for c in import_candidates(conn, cfg, tid, ok, actor):
                    case = C.get_case(conn, tid, c["case_id"])
                    cases_out.append({"公司": tenants[tid]["name"], "案號": c["case_no"], "客戶": c["company"],
                                      "負責業務": case["owner"] or "", "候選值": c["candidates"],
                                      "需人工核對": case["review_note"] or ""})

    # 依匯入後的實際歸屬補上案件、負責業務，並把原始檔存成案件附件
    for row in report:
        sid = row.pop("_sid", None)
        if not sid:
            continue
        src = conn.execute("SELECT s.case_id, c.case_no, c.owner, c.tenant_id FROM sources s LEFT JOIN cases c"
                           " ON c.id=s.case_id WHERE s.id=?", (sid,)).fetchone()
        if src and src["case_id"]:
            row["案件"], row["負責業務"] = src["case_no"], src["owner"] or ""
            if row["結果"].startswith("待歸案"):
                m = re.search(r"（(業務筆記|錄音逐字稿)，(\d{4}-\d{2}-\d{2})）", row["結果"])
                row["結果"] = "已依候選值檔歸案" + (f"（{m.group(1)}，{m.group(2)}）" if m else "")
            if store is not None:
                data = next(d for tid_items in by_tenant.values() for n, d, r in tid_items if r is row)
                if _attach(conn, store, src["tenant_id"], src["case_id"], row["檔案"], data, actor):
                    row["結果"] += "；原檔已存為案件附件"
    for tid in by_tenant:
        C.log_event(conn, tid, None, "跨公司批次歸檔", actor, files=len(by_tenant[tid]))
    conn.commit()
    return {"files": report, "cases": cases_out, "skipped": skipped}


def load_default_candidates() -> Optional[dict]:
    try:
        return json.loads(DEFAULT_CANDIDATES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
