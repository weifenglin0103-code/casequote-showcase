"""客戶個資：查詢與匯出、依請求去識別化、保存期限到期清單（個人資料保護法第 3、10、11 條）。

原則：
- 報價、簽核、帳款屬商業與稅務紀錄，依法要保留（商業會計法：會計憑證 5 年、帳簿 10 年），不刪除金額與簽核；
  只把可識別個人的資料（窗口姓名、信箱、電話、地址、來信內文、通話筆記、AI 摘要）換成代號。
- 去識別化不可逆，只有總經理能執行，必須填寫請求依據；整個過程留下一筆「個資去識別化」紀錄（不含被刪除的個資）。
- 異動紀錄平常不能修改；去識別化時在「維護解鎖」下只遮蔽紀錄內文裡的個資，其餘欄位不變。
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Optional

from . import app_settings as AS
from .ai_extract import mask
from .cases import CaseError, log_event

PERSONAL_CODE = re.compile(r"^contact|address|phone|email|mobile|line_id", re.I)
PERSONAL_LABEL = re.compile(r"窗口|聯絡人|姓名|電話|手機|信箱|地址|LINE")
ERASED = "［已去識別化］"
KEY = "privacy"
DEFAULTS = {"retention_months": 24}


def is_personal(code: str, label: str = "") -> bool:
    return bool(PERSONAL_CODE.search(code or "") or PERSONAL_LABEL.search(label or ""))


def policy(conn, tenant_id: int) -> dict:
    p = dict(DEFAULTS)
    raw = AS.get(conn, KEY, tenant_id)
    if raw:
        try:
            p.update(json.loads(raw))
        except ValueError:
            pass
    return p


def set_policy(conn, tenant_id: int, months: int, actor: str) -> None:
    if not 6 <= int(months) <= 120:
        raise CaseError("保存期限需介於 6 到 120 個月")
    AS.put(conn, KEY, json.dumps({"retention_months": int(months)}), actor, tenant_id)
    log_event(conn, tenant_id, None, "個資保存期限變更", actor, retention_months=int(months))
    conn.commit()


# ---------- 查詢 ----------
def search(conn, tenant_id: int, q: str) -> list[dict]:
    """依公司名稱、登記信箱、寄件人或窗口資料找出相關案件（當事人來查詢時用）。"""
    q = (q or "").strip()
    if len(q) < 2:
        return []
    like = f"%{q}%"
    rows = conn.execute(
        "SELECT DISTINCT c.id, c.case_no, c.company_name, c.contact_email, c.stage, c.owner, c.pii_erased_at FROM cases c"
        " LEFT JOIN sources s ON s.case_id=c.id LEFT JOIN requirements r ON r.case_id=c.id"
        " WHERE c.tenant_id=? AND (c.company_name LIKE ? OR c.contact_email LIKE ? OR s.sender LIKE ? OR r.value LIKE ?)"
        " ORDER BY c.id", (tenant_id, like, like, like, like)).fetchall()
    return [dict(r) for r in rows]


def _personal_values(conn, cfg, tenant_id: int, case_id: int) -> list[tuple[str, str]]:
    from .cases import get_tenant
    labels = {f.code: f.label for f in cfg.all_fields(get_tenant(conn, tenant_id)["industry"])}
    out = []
    for table in ("requirements", "candidates"):
        for r in conn.execute(f"SELECT field, value FROM {table} WHERE case_id=?", (case_id,)):
            if is_personal(r["field"], labels.get(r["field"], "")):
                try:
                    v = json.loads(r["value"])
                except ValueError:
                    v = r["value"]
                if isinstance(v, str) and v and v != ERASED:
                    out.append((labels.get(r["field"], r["field"]), v))
    return list(dict.fromkeys(out))


def export(conn, cfg, tenant_id: int, case_ids: list[int], actor: str) -> bytes:
    """當事人請求查詢或製給複製本：列出系統裡與這些案件相關的個資（JSON，UTF-8）。"""
    out = {"匯出時間": date.today().isoformat(), "匯出人": actor, "說明": "依個人資料保護法第 3 條提供", "案件": []}
    for cid in case_ids:
        c = conn.execute("SELECT * FROM cases WHERE id=? AND tenant_id=?", (cid, tenant_id)).fetchone()
        if c is None:
            raise CaseError("找不到案件")
        out["案件"].append({
            "案號": c["case_no"], "客戶": c["company_name"], "登記信箱": c["contact_email"],
            "聯絡資料": [{"欄位": k, "內容": v} for k, v in _personal_values(conn, cfg, tenant_id, cid)],
            "來信與筆記": [dict(r) for r in conn.execute(
                "SELECT kind 類型, received_on 日期, sender 寄件人, body 內容 FROM sources WHERE case_id=? ORDER BY received_on", (cid,))],
            "聯絡紀錄": [dict(r) for r in conn.execute(
                "SELECT contacted_at 時間, channel 管道, summary 摘要, result 結果 FROM contact_logs WHERE case_id=?", (cid,))],
            "寄出信件": [dict(r) for r in conn.execute(
                "SELECT at 時間, send_type 類型, to_addr 收件, cc_addr 副本, subject 主旨, status 狀態 FROM outbox WHERE case_id=?", (cid,))],
            "附件": [r["name"] for r in conn.execute(
                "SELECT name FROM case_attachments WHERE case_id=? AND deleted_at IS NULL", (cid,))],
        })
    log_event(conn, tenant_id, None, "個資查詢匯出", actor, cases=[conn.execute(
        "SELECT case_no FROM cases WHERE id=?", (i,)).fetchone()[0] for i in case_ids])
    conn.commit()
    return json.dumps(out, ensure_ascii=False, indent=2).encode("utf-8")


# ---------- 去識別化 ----------
def _scrub(text: Optional[str], known: list[str]) -> Optional[str]:
    if text is None:
        return None
    for k in sorted(known, key=len, reverse=True):
        if k and len(k) >= 2:
            text = text.replace(k, ERASED)
    return mask(text)


def erase(conn, cfg, tenant_id: int, case_ids: list[int], actor: dict, request_ref: str, *,
          rename_company: bool = False, today: Optional[date] = None) -> dict:
    """依當事人請求（或保存期限到期）去識別化。只有總經理能執行；不可復原。回傳各表處理筆數。"""
    if actor.get("role") != "總經理" or actor.get("tenant_id") != tenant_id:
        raise CaseError("只有本公司總經理可以執行個資去識別化")
    if len((request_ref or "").strip()) < 4:
        raise CaseError("請填寫依據，例如「2026-10-14 客戶來信要求刪除個資」或「保存期限屆滿」")
    today = today or date.today()
    counts: dict[str, int] = {}

    def add(k, n):
        counts[k] = counts.get(k, 0) + n

    from .controls import maintenance
    with maintenance(conn, tenant_id, actor["name"], "個資去識別化"):
        for cid in case_ids:
            c = conn.execute("SELECT * FROM cases WHERE id=? AND tenant_id=?", (cid, tenant_id)).fetchone()
            if c is None:
                raise CaseError("找不到案件")
            known = [v for _, v in _personal_values(conn, cfg, tenant_id, cid)] + [c["contact_email"] or ""]
            known += [r["sender"] for r in conn.execute("SELECT sender FROM sources WHERE case_id=? AND sender IS NOT NULL", (cid,))]
            if rename_company:
                known.append(c["company_name"])
            known = [k for k in dict.fromkeys(known) if k]
            from .cases import get_tenant
            labels = {f.code: f.label for f in cfg.all_fields(get_tenant(conn, tenant_id)["industry"])}
            for table in ("requirements", "candidates"):
                for r in conn.execute(f"SELECT id, field FROM {table} WHERE case_id=?", (cid,)).fetchall():
                    if is_personal(r["field"], labels.get(r["field"], "")):
                        conn.execute(f"UPDATE {table} SET value=? WHERE id=?", (json.dumps(ERASED, ensure_ascii=False), r["id"]))
                        add(table, 1)
            for r in conn.execute("SELECT id, quote FROM candidates WHERE case_id=? AND quote IS NOT NULL", (cid,)).fetchall():
                conn.execute("UPDATE candidates SET quote=? WHERE id=?", (_scrub(r["quote"], known), r["id"]))
            add("sources", conn.execute("UPDATE sources SET body=?, sender=NULL WHERE case_id=?",
                                        (f"{ERASED}（{today.isoformat()} 依請求刪除原文）", cid)).rowcount)
            for r in conn.execute("SELECT id, summary FROM contact_logs WHERE case_id=?", (cid,)).fetchall():
                conn.execute("UPDATE contact_logs SET summary=? WHERE id=?", (_scrub(r["summary"], known), r["id"]))
                add("contact_logs", 1)
            for r in conn.execute("SELECT id, summary, excerpts FROM case_digests WHERE case_id=?", (cid,)).fetchall():
                conn.execute("UPDATE case_digests SET summary=?, excerpts='[]' WHERE id=?", (_scrub(r["summary"], known), r["id"]))
                add("case_digests", 1)
            add("outbox", conn.execute("UPDATE outbox SET to_addr=?, cc_addr=NULL, delivered_to=NULL WHERE case_id=?",
                                       (ERASED, cid)).rowcount)
            add("case_attachments", conn.execute(
                "UPDATE case_attachments SET deleted_at=datetime('now') WHERE case_id=? AND deleted_at IS NULL", (cid,)).rowcount)
            for r in conn.execute("SELECT id, detail FROM events WHERE case_id=? AND detail IS NOT NULL", (cid,)).fetchall():
                new = _scrub(r["detail"], known)
                if new != r["detail"]:
                    conn.execute("UPDATE events SET detail=? WHERE id=?", (new, r["id"]))
                    add("events", 1)
            conn.execute("UPDATE cases SET contact_email=NULL, pref_channel=NULL, pref_time=NULL, pii_erased_at=?, "
                         "pii_erased_ref=?" + (", company_name=?, company_norm=?" if rename_company else "") + " WHERE id=?",
                         (today.isoformat(), request_ref.strip()[:200],
                          *((f"已去識別化客戶 {c['case_no']}", f"erased{c['id']}") if rename_company else ()), cid))
            add("cases", 1)
    log_event(conn, tenant_id, None, "個資去識別化", actor["name"], ref=request_ref.strip()[:200],
              cases=[conn.execute("SELECT case_no FROM cases WHERE id=?", (i,)).fetchone()[0] for i in case_ids],
              counts=counts)
    conn.commit()
    _delete_attachment_files(conn, tenant_id, case_ids)
    return counts


def _delete_attachment_files(conn, tenant_id: int, case_ids: list[int]) -> None:
    """附件實體檔案也刪掉（刪不掉不影響去識別化結果）。"""
    try:
        from .runtime import attachment_store
        store = attachment_store()
    except Exception:  # noqa: BLE001  測試或離線環境沒有儲存空間
        return
    for r in conn.execute(f"SELECT storage_key FROM case_attachments WHERE case_id IN ({','.join('?' * len(case_ids))})",
                          case_ids).fetchall():
        try:
            store.delete(r["storage_key"])
        except Exception:  # noqa: BLE001
            pass


# ---------- 保存期限 ----------
def expired(conn, tenant_id: int, today: date, months: Optional[int] = None) -> list[dict]:
    """未成交或停滯的案件，最後異動超過保存期限、尚未去識別化：建議到期去識別化。簽約案件不列入（帳務需保存）。"""
    months = months or int(policy(conn, tenant_id)["retention_months"])
    cut = (today - timedelta(days=int(months * 30.44))).isoformat()
    rows = conn.execute(
        "SELECT c.id, c.case_no, c.company_name, c.stage, c.owner,"
        " COALESCE((SELECT MAX(substr(at,1,10)) FROM events e WHERE e.case_id=c.id), substr(c.created_at,1,10)) last"
        " FROM cases c WHERE c.tenant_id=? AND c.pii_erased_at IS NULL AND c.stage!='簽約'", (tenant_id,)).fetchall()
    return [dict(r) for r in rows if r["last"] < cut]
