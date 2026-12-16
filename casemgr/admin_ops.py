"""管理後台的維運功能：總覽、員工永久識別與改名、停用影響預覽、匯入逐列檢查、服務檢查紀錄、
備份還原演練、操作稽核、管理者權限分級、異常通知、用量與活躍度。

設計原則：
- 員工以 staff.id 為永久識別碼；改名只改顯示名稱，案件、業績、核准與聯絡紀錄跟著搬到新名字，帳號與密碼不變。
- 任何「未執行」的檢查都顯示「未檢查」，不從按鈕存在推論服務已連線。
- 停用公司或員工前先列出受影響的案件、核准、交辦與收款，確認後才寫入。
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .auth import ACTIVE as ACC_ACTIVE, PENDING as ACC_PENDING
from .cases import CaseError, log_event

def syslog(conn, kind: str, actor: str, **detail) -> None:
    conn.execute("INSERT INTO admin_events (kind, actor, detail) VALUES (?,?,?)",
                 (kind, actor, json.dumps(detail, ensure_ascii=False, default=str)))


# ---------- 管理者權限分級（A-15） ----------
SCOPES = {
    "平台": "全部功能：公司、帳號、管理者、系統狀態、備份還原、稽核",
    "公司": "只能管理指定一家公司的人員、邀請碼與收信設定",
    "維運": "系統狀態、服務檢查、備份還原演練、排程與異常；不能改帳號",
    "稽核": "唯讀：操作稽核、異動紀錄與維運報告",
}
TABS_BY_SCOPE = {
    "平台": None,   # None＝全部
    "公司": ("總覽", "邀請碼", "待開通", "已開通", "公司管理"),
    "維運": ("總覽", "系統狀態", "維運", "技術支援", "操作稽核"),     # 維運不能調整方案，也不能自行授予企業存取（A5-16）
    "稽核": ("總覽", "操作稽核", "維運"),
}


def scope_of(admin: dict) -> str:
    if admin.get("primary"):
        return "平台"
    return admin.get("scope") or "平台"


def allowed_tabs(admin: dict, all_tabs: list[str]) -> list[str]:
    keep = TABS_BY_SCOPE.get(scope_of(admin))
    return list(all_tabs) if keep is None else [t for t in all_tabs if any(t.startswith(k) for k in keep)]


def set_scope(conn, admin_id: int, scope: str, tenant_code: str, actor: dict) -> None:
    """權限存在系統設定（隨資料庫快照備份），不需要改 Supabase 管理者資料表。"""
    from . import app_settings as AS
    if not actor.get("primary"):
        raise CaseError("只有主管理者可以調整管理者權限")
    if scope not in SCOPES:
        raise CaseError("權限只能是：" + "、".join(SCOPES))
    if scope == "公司" and not tenant_code:
        raise CaseError("公司管理者須指定一家公司")
    row = conn.execute("SELECT email FROM admins WHERE id=?", (admin_id,)).fetchone()
    if row is None:
        raise CaseError("找不到這位管理者")
    AS.put(conn, f"admin_scope:{row['email']}", json.dumps({"scope": scope, "tenant": tenant_code if scope == "公司" else ""}),
           actor.get("name", "管理者"), 0)
    syslog(conn, "調整管理者權限", actor.get("name", "管理者"), admin=row["email"], scope=scope,
              tenant=tenant_code or "")
    conn.commit()


def scope_for_email(conn, email: str) -> tuple[str, Optional[str]]:
    from . import app_settings as AS
    v = AS.get(conn, f"admin_scope:{email}", 0)
    if not v:
        return "平台", None
    d = json.loads(v)
    return d.get("scope") or "平台", d.get("tenant") or None


# ---------- 員工永久識別與改名（A-03、A-04） ----------
_SKIP = {("tenants", "name"), ("staff", "name"), ("admins", "name"), ("admins", "created_by"),
         ("admin_drafts", "saved_by"), ("case_attachments", "name"), ("quote_templates", "name")}
_PERSON_COLS = {"owner", "actor", "created_by", "approver", "set_by", "saved_by", "supervisor", "recorder",
                "imported_by", "staff", "confirmed_by", "uploaded_by", "sent_by", "note_by", "handler", "original", "name"}
_LINKS = {"case_id": "SELECT id FROM cases WHERE tenant_id=:t",
          "quote_id": "SELECT q.id FROM quotes q JOIN cases c ON c.id=q.case_id WHERE c.tenant_id=:t",
          "assignment_id": "SELECT id FROM assignments WHERE tenant_id=:t",
          "bill_id": "SELECT id FROM billing WHERE tenant_id=:t"}


def _person_columns(conn) -> list[tuple[str, str, str]]:
    """（表, 欄, 公司篩選條件）：所有記錄人名的欄位，限定在同一家公司內改名。"""
    out = []
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})")]
        if "tenant_id" in cols:
            scope = "tenant_id=:t"
        else:
            link = next((k for k in _LINKS if k in cols), None)
            if link is None:
                continue
            scope = f"{link} IN ({_LINKS[link]})"
        for col in cols:
            if col in _PERSON_COLS and (t, col) not in _SKIP:
                out.append((t, col, scope))
    return out


def rename_staff(conn, tenant_id: int, staff_id: int, new_name: str, actor: str) -> dict:
    """改名但保留同一個員工 ID：帳號、密碼、案件、業績與舊核准紀錄都跟著新名字（A-04）。
    回傳各表更新筆數。請在改寫試用客戶設定（以姓名比對）之前呼叫。"""
    new_name = (new_name or "").strip()
    row = conn.execute("SELECT * FROM staff WHERE id=? AND tenant_id=?", (staff_id, tenant_id)).fetchone()
    if row is None:
        raise CaseError("找不到這位員工")
    if not new_name:
        raise CaseError("新姓名不能空白")
    old = row["name"]
    if new_name == old:
        return {}
    if conn.execute("SELECT 1 FROM staff WHERE tenant_id=? AND name=? AND id!=?", (tenant_id, new_name, staff_id)).fetchone():
        raise CaseError(f"同公司已有「{new_name}」，不能改成重複的姓名")
    counts: dict[str, int] = {}
    for table, col, scope in _person_columns(conn):
        n = conn.execute(f"UPDATE {table} SET {col}=:new WHERE {col}=:old AND {scope}",
                         {"new": new_name, "old": old, "t": tenant_id}).rowcount
        if n:
            counts[f"{table}.{col}"] = n
    for c in conn.execute("SELECT id, assist FROM cases WHERE tenant_id=? AND assist LIKE ?", (tenant_id, f"%{old}%")):
        lst = json.loads(c["assist"] or "[]")
        if old in lst:
            conn.execute("UPDATE cases SET assist=? WHERE id=?",
                         (json.dumps([new_name if x == old else x for x in lst], ensure_ascii=False), c["id"]))
            counts["cases.assist"] = counts.get("cases.assist", 0) + 1
    conn.execute("UPDATE staff SET name=? WHERE id=?", (new_name, staff_id))
    log_event(conn, tenant_id, None, "員工改名", actor, staff_id=staff_id, old=old, new=new_name, moved=counts)
    conn.commit()
    return counts


def staff_ids(conn, tenant_id: int) -> dict[str, int]:
    return {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM staff WHERE tenant_id=?", (tenant_id,))}


# ---------- 停用影響預覽（A-07） ----------
def staff_impact(conn, tenant_id: int, name: str) -> dict:
    from .management import ACTIVE
    cases = [f"{r['case_no']} {r['company_name']}" for r in conn.execute(
        f"SELECT case_no, company_name FROM cases WHERE tenant_id=? AND owner=? AND stage IN ({','.join('?' * len(ACTIVE))})",
        (tenant_id, name, *ACTIVE))]
    appr = conn.execute("SELECT COUNT(*) FROM quotes q JOIN cases c ON c.id=q.case_id WHERE c.tenant_id=?"
                        " AND q.status='待核准' AND (c.owner=? OR q.created_by=?)", (tenant_id, name, name)).fetchone()[0]
    asg = conn.execute("SELECT COUNT(*) FROM assignments WHERE tenant_id=? AND owner=? AND status!='已結案'",
                       (tenant_id, name)).fetchone()[0]
    return {"姓名": name, "進行中案件": cases, "待核准報價": appr, "未結交辦": asg,
            "說明": "停用後無法登入或核准；進行中案件請先交接，否則會留在原負責人名下。"}


def tenant_impact(conn, tenant_id: int, as_of: Optional[date] = None) -> dict:
    from .management import ACTIVE
    act = ",".join(f"'{x}'" for x in ACTIVE)
    n = lambda sql: conn.execute(sql, (tenant_id,)).fetchone()[0]  # noqa: E731
    return {"在職人員": n("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=1"),
            "已開通帳號": conn.execute("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=1 AND account_status=?",
                                     (tenant_id, ACC_ACTIVE)).fetchone()[0],
            "進行中案件": n(f"SELECT COUNT(*) FROM cases WHERE tenant_id=? AND stage IN ({act})"),
            "待核准報價": n("SELECT COUNT(*) FROM quotes q JOIN cases c ON c.id=q.case_id WHERE c.tenant_id=? AND q.status='待核准'"),
            "未結交辦": n("SELECT COUNT(*) FROM assignments WHERE tenant_id=? AND status!='已結案'"),
            "未收款項": n("SELECT COUNT(*) FROM billing WHERE tenant_id=? AND COALESCE(received_amount,0)<amount"),
            "週報同步": "是" if _code(conn, tenant_id) in sheets_codes(conn) else "否"}


def _code(conn, tenant_id: int) -> str:
    r = conn.execute("SELECT code FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    return r["code"] if r else "?"


# ---------- 匯入逐列檢查（A-08） ----------
def check_import(entries: list, industries: dict[str, str], existing: list[dict]) -> tuple[list, list[dict]]:
    """逐家檢查，回傳（通過的清單, 每列結果）。同一個檔案裡代碼或名稱重複也會標出。"""
    from .tenant_admin import check_new_tenant
    ok, report, seen = [], [], list(existing)
    for i, (t, staff) in enumerate(entries, start=2):     # Excel 第 1 列是標題
        try:
            tt, ss = check_new_tenant(t, staff, industries, seen)
            ok.append((tt, ss))
            seen.append(tt)
            report.append({"列": i, "客戶代碼": tt["code"], "公司": tt["name"], "結果": "通過",
                           "原因": f"{len(ss)} 位人員"})
        except ValueError as e:
            report.append({"列": i, "客戶代碼": str(t.get("code") or ""), "公司": str(t.get("name") or ""),
                           "結果": "錯誤", "原因": str(e)})
    return ok, report


# ---------- 服務檢查與異常（A-01、A-09、A-21、A-22） ----------
def record_check(conn, service: str, ok: bool, detail: str = "", actor: str = "", tenant_id: int = 0,
                 at: Optional[str] = None) -> None:
    """at：檢查時間（UTC，'YYYY-MM-DD HH:MM:SS'）；不給就用資料庫目前時間。排程檢查要傳入判斷「今天做過沒」的同一個時間。"""
    conn.execute("INSERT INTO service_checks (service, tenant_id, ok, detail, actor, at) "
                 "VALUES (?,?,?,?,?,COALESCE(?, datetime('now')))",
                 (service, tenant_id, int(bool(ok)), (detail or "")[:500], actor or None, at))
    if not ok:
        raise_incident(conn, service, detail or "檢查失敗", tenant_id)
    conn.commit()


def last_check(conn, service: str, tenant_id: int = 0) -> dict:
    r = conn.execute("SELECT * FROM service_checks WHERE service=? AND tenant_id=? ORDER BY id DESC LIMIT 1",
                     (service, tenant_id)).fetchone()
    ok = conn.execute("SELECT at FROM service_checks WHERE service=? AND tenant_id=? AND ok=1 ORDER BY id DESC LIMIT 1",
                      (service, tenant_id)).fetchone()
    if r is None:
        return {"狀態": "未檢查", "結果": "", "最後檢查": "", "最後成功": ""}
    return {"狀態": "正常" if r["ok"] else "失敗", "結果": r["detail"] or "", "最後檢查": r["at"] + " UTC",
            "最後成功": (ok["at"] + " UTC") if ok else "從未成功"}


def raise_incident(conn, source: str, message: str, tenant_id: int = 0) -> int:
    """相同來源且未解除的異常合併計數（A-22）。"""
    r = conn.execute("SELECT id FROM incidents WHERE source=? AND tenant_id=? AND resolved_at IS NULL",
                     (source, tenant_id)).fetchone()
    if r:
        conn.execute("UPDATE incidents SET count=count+1, last_at=datetime('now'), message=? WHERE id=?",
                     (message[:300], r["id"]))
        return r["id"]
    return conn.execute("INSERT INTO incidents (source, tenant_id, message) VALUES (?,?,?)",
                        (source, tenant_id, message[:300])).lastrowid


def resolve_incident(conn, iid: int, handler: str, note: str) -> None:
    if not (note or "").strip():
        raise CaseError("請填寫處理說明")
    conn.execute("UPDATE incidents SET handler=?, resolved_at=datetime('now'), note=? WHERE id=? AND resolved_at IS NULL",
                 (handler, note.strip()[:300], iid))
    syslog(conn, "解除系統異常", handler, incident=iid, note=note.strip())
    conn.commit()


def incidents(conn, open_only: bool = False) -> list[dict]:
    sql = ("SELECT i.id, i.source AS 來源, COALESCE(t.name,'全系統') AS 公司, i.message AS 訊息, i.count AS 次數,"
           " i.first_at AS 首次, i.last_at AS 最近, COALESCE(i.handler,'') AS 處理人, COALESCE(i.resolved_at,'') AS 解除時間,"
           " COALESCE(i.note,'') AS 說明 FROM incidents i LEFT JOIN tenants t ON t.id=i.tenant_id")
    if open_only:
        sql += " WHERE i.resolved_at IS NULL"
    return [dict(r) for r in conn.execute(sql + " ORDER BY i.resolved_at IS NOT NULL, i.last_at DESC")]


# ---------- 週報同步設定（A-02） ----------
def sheets_codes(conn) -> list[str]:
    from . import app_settings as AS
    v = AS.get(conn, "sheets_sync_codes", 0) or ""
    return [c for c in v.split(",") if c]


def set_sheets_sync(conn, code: str, on: bool, actor: str) -> list[str]:
    """在後台直接開關週報同步，不需要改 GitHub 變數；排程會讀這個清單（A-02）。"""
    from . import app_settings as AS
    codes = [c for c in sheets_codes(conn) if c != code]
    if on:
        codes.append(code)
    AS.put(conn, "sheets_sync_codes", ",".join(codes), actor, 0)
    syslog(conn, "週報同步設定", actor, code=code, on=on)
    conn.commit()
    return codes


# ---------- 總覽（A-01、A2-01、A2-02） ----------
# 服務狀態四級：正常／設定不完整／異常／未檢查。「未解除異常 0 件」不代表全部正常（A2-02）
SERVICE_STATES = ("正常", "設定不完整", "異常", "未檢查")


def _state(check: dict, configured: Optional[bool] = True, missing: str = "") -> dict:
    """把最近一次檢查與設定狀態合成四級狀態；沒設定就是「設定不完整」，不會因為沒有異常就算正常。"""
    if configured is False:
        return {**check, "狀態": "設定不完整", "結果": missing or "缺少必要設定"}
    if check["狀態"] == "失敗":
        return {**check, "狀態": "異常"}
    return check


def account_counts(conn, tenant_id: int) -> dict:
    """單一公司的帳號統計；與「已開通」「待開通」分頁同一個條件（帳號狀態），另列已離職仍有帳號的人。"""
    q = lambda sql, *a: conn.execute(sql, (tenant_id, *a)).fetchone()[0]  # noqa: E731
    return {"在職": q("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=1"),
            "已開通": q("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=1 AND username IS NOT NULL"
                       " AND account_status=?", ACC_ACTIVE),
            "待開通": q("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND username IS NOT NULL AND account_status=?",
                       ACC_PENDING),
            "已開通但已離職": q("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=0 AND username IS NOT NULL"
                            " AND account_status=?", ACC_ACTIVE)}


def account_reconcile(conn) -> dict:
    """帳號統計核對（A2-01）：「已開通」分頁的名單逐筆對到公司；列出未關聯公司、跨公司同信箱、已離職仍啟用的帳號，
    並說明清單筆數與公司合計的差額從哪裡來。"""
    from .auth import list_accounts
    listed = list_accounts(conn, ACC_ACTIVE)
    tids = {r["id"] for r in conn.execute("SELECT id FROM tenants")}
    orphan = [dict(r) for r in conn.execute(
        "SELECT id AS staff_id, tenant_id, name, username FROM staff WHERE username IS NOT NULL AND account_status=?"
        " AND tenant_id NOT IN (SELECT id FROM tenants)", (ACC_ACTIVE,))]
    per = {t: account_counts(conn, t)["已開通"] for t in tids}
    total = sum(per.values())
    left = [{"帳號": r["username"], "姓名": r["name"], "公司": r["tenant_name"], "原因": "員工已離職或停用，但帳號仍為啟用"}
            for r in listed if not r["active"]]
    left += [{"帳號": o["username"], "姓名": o["name"], "公司": f"（找不到公司 #{o['tenant_id']}）",
              "原因": "未關聯任何現有公司"} for o in orphan]
    dup = [dict(r) for r in conn.execute(
        "SELECT LOWER(email) AS 信箱, COUNT(DISTINCT tenant_id) AS 公司數, GROUP_CONCAT(name, '、') AS 姓名 FROM staff"
        " WHERE email IS NOT NULL AND email!='' AND username IS NOT NULL GROUP BY LOWER(email) HAVING COUNT(DISTINCT tenant_id)>1")]
    n_list = len(listed) + len(orphan)
    diff = n_list - total
    if diff == 0 and not dup:
        note = f"已開通名單 {n_list} 筆，與各公司合計 {total} 筆一致"
    else:
        note = (f"已開通名單 {n_list} 筆，各公司合計 {total} 筆，差 {diff} 筆" if diff else
                f"已開通名單與各公司合計一致（{total} 筆）") + (f"；另有 {len(dup)} 個信箱跨公司使用" if dup else "")
    return {"名單筆數": n_list, "公司合計": total, "差額": diff, "說明": note, "差額明細": left,
            "跨公司信箱": dup, "一致": diff == 0 and not dup}


def service_states(conn, configured: Optional[dict] = None) -> dict:
    """全系統服務的四級狀態。configured：{"Supabase": bool, "Gemini": bool, ...}，由畫面依 Secrets 判斷後傳入；
    未傳入的服務只看檢查紀錄。"""
    configured = configured or {}
    miss = {"Supabase": "Secrets 未設定 SUPABASE_URL／SUPABASE_SERVICE_ROLE_KEY",
            "帳號同步": "需要先設定 Supabase", "Gemini": "Secrets 未設定 GEMINI_API_KEY",
            "備份還原演練": "需要先設定 Supabase 才能下載備份", "資料隔離": ""}
    return {s: _state(last_check(conn, s), configured.get(s, True), miss[s]) for s in miss}


def mailbox_state(conn, tenant_id: int, code: str, mailboxes=None) -> dict:
    """公司收信狀態：Secrets 沒帳密＝設定不完整；後台關閉＝已關閉；其餘依最近一次測試（A2-02）。"""
    from . import app_settings as AS
    chk = last_check(conn, "收信", tenant_id)
    if mailboxes is not None:
        raw = mailboxes.get(code) if hasattr(mailboxes, "get") else None
        if not (raw and raw.get("user") and raw.get("app_password")):
            return _state(chk, False, f"Secrets 缺少 [mailboxes.{code}] 的 user 與 app_password")
        if AS.get(conn, "mailbox_on", tenant_id, "1") != "1":
            return {**chk, "狀態": "已關閉", "結果": "已在後台關閉收信"}
    return _state(chk)


def overview(conn, configured: Optional[dict] = None, mailboxes=None) -> dict:
    from . import platform_policy as PP
    tenants = [dict(r) for r in conn.execute("SELECT id, code, name FROM tenants ORDER BY id")]
    rows = []
    for t in tenants:
        tid = t["id"]
        ac = account_counts(conn, tid)
        # 平台首頁只保留帳號席次與服務狀態，不顯示各企業案件量或交辦（A5-06）
        rows.append({"公司": f"{t['name']}（{t['code']}）",
                     "在職": ac["在職"], "已開通": ac["已開通"], "待開通": ac["待開通"],
                     "席次": PP.seats(conn, tid)["說明"], "服務": PP.plan(conn, tid)["狀態"],
                     "收信": mailbox_state(conn, tid, t["code"], mailboxes)["狀態"],
                     "週報同步": "是" if t["code"] in sheets_codes(conn) else "否"})
    if rows:
        rows.append({"公司": "合計", **{k: sum(r[k] for r in rows) for k in ("在職", "已開通", "待開通")},
                     "席次": "—", "服務": "—", "收信": "—", "週報同步": "—"})
    services = service_states(conn, configured)
    states = [v["狀態"] for v in services.values()] + [r["收信"] for r in rows if r["公司"] != "合計"]
    summary = {k: states.count(k) for k in SERVICE_STATES}
    return {"公司": rows, "服務": services, "未解除異常": len(incidents(conn, True)), "狀態統計": summary,
            "帳號核對": account_reconcile(conn),
            "檢查時間": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}


def todo_summary(ov: dict, checklist: Optional[list[dict]] = None) -> list[dict]:
    """後台首頁「需要處理」：帳號差額、缺設定的公司、未檢查的服務、未解除異常，各附處理入口（A2-01、A2-02）。
    傳入上線健檢結果時，未檢查與未通過項目改以健檢為準，與健檢表同一口徑（含寄信模式）。"""
    out = []
    ac = ov["帳號核對"]
    if not ac["一致"]:
        out.append({"事項": ac["說明"], "處理": "核對名單", "分頁": "已開通"})
    miss = [r["公司"] for r in ov["公司"] if r["收信"] == "設定不完整"]
    if miss:
        out.append({"事項": f"{len(miss)} 家公司收信設定不完整：{'、'.join(miss)}", "處理": "前往設定", "分頁": "系統狀態"})
    unchecked = ([r["項目"] for r in checklist if r["結果"] == "未檢查"] if checklist is not None
                 else [k for k, v in ov["服務"].items() if v["狀態"] == "未檢查"])
    if unchecked:
        out.append({"事項": f"{len(unchecked)} 項尚未檢查：{'、'.join(unchecked)}", "處理": "查看服務", "分頁": "系統狀態"})
    if checklist is not None:
        covered = ("公司收信", "帳號統計一致")         # 上面已各自列出，避免重複
        failed = [r["項目"] for r in checklist if r["結果"] == "未通過" and r["項目"] not in covered]
        if failed:
            out.append({"事項": f"上線健檢 {len(failed)} 項未通過：{'、'.join(failed)}", "處理": "查看設定",
                        "分頁": "系統狀態"})
    incomplete = [k for k, v in ov["服務"].items() if v["狀態"] == "設定不完整"]
    if incomplete:
        out.append({"事項": f"{len(incomplete)} 項服務設定不完整：{'、'.join(incomplete)}", "處理": "查看設定", "分頁": "系統狀態"})
    bad = [k for k, v in ov["服務"].items() if v["狀態"] == "異常"]
    if bad or ov["未解除異常"]:
        out.append({"事項": f"服務異常 {len(bad)} 項、未解除異常紀錄 {ov['未解除異常']} 件", "處理": "查看異常", "分頁": "維運"})
    return out


def launch_checklist(conn, ov: dict, mail_mode: str, env: str, primary_set: bool = False) -> list[dict]:
    """上線健檢（A2-03）：資料庫、帳號、權限、郵件、AI、排程、備份逐項列出結果與時間；沒執行的一律「未檢查」，
    不會標為通過。"""
    from .admins import listing

    def row(item, result, at="", how=""):
        return {"項目": item, "結果": result, "最後檢查": at, "處理方式": "" if result == "通過" else how}
    sv = ov["服務"]
    res = {"正常": "通過", "異常": "未通過", "設定不完整": "未通過", "未檢查": "未檢查"}
    out = [row("資料庫連線（Supabase）", res[sv["Supabase"]["狀態"]], sv["Supabase"]["最後檢查"], "系統狀態 → 檢查 Supabase"),
           row("帳號同步", res[sv["帳號同步"]["狀態"]], sv["帳號同步"]["最後檢查"], "系統狀態 → 帳號同步"),
           row("帳號統計一致", "通過" if ov["帳號核對"]["一致"] else "未通過", ov["檢查時間"], "已開通 → 核對名單")]
    ok = primary_set or any(a["狀態"] == "已設定密碼" for a in listing(conn))
    out.append(row("權限：至少一位管理者可登入", "通過" if ok else "未通過", ov["檢查時間"],
                   "Secrets 設定 CASEMGR_ADMIN_PASSWORD_HASH，或新增管理者並設定密碼"))
    boxes = [r for r in ov["公司"] if r["公司"] != "合計"]
    mail_ok = [r["收信"] for r in boxes]
    out.append(row("公司收信", "通過" if mail_ok and all(s in ("正常", "已關閉") for s in mail_ok) else
                   ("未檢查" if all(s == "未檢查" for s in mail_ok) else "未通過"), "",
                   "系統狀態 → 補齊信箱設定並測試收信"))
    out.append(row("寄信模式", "通過" if mail_mode == "live" else "未檢查", "",
                   f"目前為「{mail_mode}」：正式上線前切到正式寄出並以測試信箱驗證"))
    out.append(row("AI（Gemini）", res[sv["Gemini"]["狀態"]], sv["Gemini"]["最後檢查"], "系統狀態 → 測試 Gemini 連線"))
    sch = schedule_history(conn)
    out.append(row("排程", "未通過" if any(s["狀態"] == "失敗" for s in sch) else
                   ("通過" if any(s["上次執行（UTC）"] != "未執行" for s in sch) else "未檢查"), "",
                   "維運 → 排程執行歷程"))
    out.append(row("備份還原演練", res[sv["備份還原演練"]["狀態"]], sv["備份還原演練"]["最後檢查"], "維運 → 執行還原演練"))
    out.append(row("資料隔離", res[sv["資料隔離"]["狀態"]], sv["資料隔離"]["最後檢查"],
                   "維運 → 執行隔離檢查（每天第一次有人開啟工作區時也會自動執行）"))
    out.append(row("環境標示", "通過" if env == "正式" else "未檢查", "", f"目前為「{env}」環境"))
    return out


# ---------- 雲端持久化對照（A-11） ----------
PERSISTENCE = [
    {"資料": "案件、需求、報價、核准、聯絡紀錄、交辦、收款", "主要位置": "App 內 SQLite（data/casemgr.db）",
     "雲端備份": "Supabase Storage casemgr-backups/latest.db（定時快照）", "重新部署後": "自動從 latest.db 還原"},
    {"資料": "帳號、密碼雜湊、邀請碼狀態", "主要位置": "SQLite staff 表",
     "雲端備份": "Supabase 資料表（帳號同步，每次異動即時寫入）", "重新部署後": "啟動時從 Supabase 讀回"},
    {"資料": "管理者名單與權限", "主要位置": "SQLite admins 表", "雲端備份": "Supabase 資料表",
     "重新部署後": "啟動時讀回"},
    {"資料": "公司與人員名單、產業設定", "主要位置": "config/*.xlsx（舊版在 config/history）",
     "雲端備份": "隨 latest.db 快照與手動備份 zip", "重新部署後": "以 GitHub 版本為準，後台修改需再匯出備份"},
    {"資料": "附件與歷史匯入原始檔", "主要位置": "附件儲存區（Supabase Storage，未設定時為本機）",
     "雲端備份": "同左", "重新部署後": "設定 Storage 時保留；本機模式會遺失"},
    {"資料": "密碼、API 金鑰", "主要位置": "Streamlit Secrets", "雲端備份": "不進資料庫、不進備份",
     "重新部署後": "由 Secrets 提供"},
]


# ---------- 備份還原演練（A-12） ----------
COUNT_TABLES = ("tenants", "staff", "cases", "quotes", "approvals", "contact_logs", "assignments", "billing",
                "case_attachments", "events")


def table_counts(conn) -> dict[str, int]:
    out = {}
    for t in COUNT_TABLES:
        try:
            out[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except sqlite3.OperationalError:
            out[t] = None
    return out


def restore_drill(conn, snapshot: bytes) -> list[dict]:
    """把備份還原成暫存副本（不動正式資料），逐表比對筆數。"""
    if not snapshot or not snapshot.startswith(b"SQLite format 3\x00"):
        raise CaseError("備份不是 SQLite 資料庫，無法演練")
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "drill.db"
        p.write_bytes(snapshot)
        copy = sqlite3.connect(p)
        try:
            copy.execute("PRAGMA integrity_check").fetchone()
            got = table_counts(copy)
        finally:
            copy.close()
    live = table_counts(conn)
    return [{"資料表": t, "目前": live[t], "備份": got[t],
             "結果": "一致" if live[t] == got[t] else ("備份較舊（正常，快照後仍有新資料）" if (got[t] or 0) < (live[t] or 0)
                                                    else "不一致")} for t in COUNT_TABLES]


# ---------- 操作稽核（A-13） ----------
AUDIT_GROUPS = {
    "登入": ("登入成功", "登入失敗"),
    "權限與帳號": ("產生邀請碼", "開通帳號", "停用帳號", "撤銷帳號", "員工改名", "調整管理者權限", "新增管理者",
               "撤銷管理者", "停權", "復權", "交接"),
    "公司與設定": ("修改試用公司", "停用試用公司", "新增試用公司", "週報同步設定", "更新提醒規則", "寄信模式",
              "解除系統異常"),
    "資料變更": ("建立交辦", "總經理介入", "折讓", "取消", "入帳", "退款", "更新預算狀態", "催辦"),
}


def platform_audit(conn, kind: str = "", actor: str = "", days: int = 30, page: int = 1,
                   per_page: int = 200) -> dict:
    """平台稽核（A5-19）：只查平台自己的管理操作（admin_events），企業內部日誌留在各企業。
    分頁查詢，沒有 500 筆上限；回傳總筆數、頁數與本頁資料。"""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    where, args = " WHERE at >= ?", [since]
    if kind:
        where += " AND kind=?"
        args.append(kind)
    if actor:
        where += " AND actor LIKE ?"
        args.append(f"%{actor}%")
    total = conn.execute("SELECT COUNT(*) FROM admin_events" + where, args).fetchone()[0]
    pages = max(1, -(-total // per_page))
    page = min(max(1, page), pages)
    rows = [dict(r) for r in conn.execute(
        "SELECT at AS 時間, actor AS 操作者, kind AS 動作, detail AS 內容 FROM admin_events" + where
        + " ORDER BY id DESC LIMIT ? OFFSET ?", args + [per_page, (page - 1) * per_page])]
    kinds = [r[0] for r in conn.execute("SELECT DISTINCT kind FROM admin_events ORDER BY kind")]
    return {"總筆數": total, "頁數": pages, "頁": page, "資料": rows, "動作": kinds}


def audit(conn, group: str = "", tenant_id: Optional[int] = None, actor: str = "", days: int = 30,
          limit: int = 500) -> list[dict]:
    sql = ("SELECT e.at AS 時間, COALESCE(t.name,'全系統') AS 公司, e.actor AS 操作者, e.kind AS 動作,"
           " COALESCE(c.case_no,'') AS 案件, e.detail AS 內容 FROM events e LEFT JOIN tenants t ON t.id=e.tenant_id"
           " LEFT JOIN cases c ON c.id=e.case_id WHERE e.at >= ?")
    args: list = [(datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")]
    if group and group in AUDIT_GROUPS:
        kinds = AUDIT_GROUPS[group]
        sql += f" AND e.kind IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    if tenant_id is not None:
        sql += " AND e.tenant_id=?"
        args.append(tenant_id)
    if actor:
        sql += " AND e.actor LIKE ?"
        args.append(f"%{actor}%")
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY e.id DESC LIMIT ?", args + [limit])]
    if tenant_id is None:     # 全系統操作（管理者權限、週報同步、異常處理）
        sql2 = ("SELECT at AS 時間, '全系統' AS 公司, actor AS 操作者, kind AS 動作, '' AS 案件, detail AS 內容"
                " FROM admin_events WHERE at >= ?")
        args2: list = [args[0]]
        if group and group in AUDIT_GROUPS:
            kinds = AUDIT_GROUPS[group]
            sql2 += f" AND kind IN ({','.join('?' * len(kinds))})"
            args2 += list(kinds)
        if actor:
            sql2 += " AND actor LIKE ?"
            args2.append(f"%{actor}%")
        rows += [dict(r) for r in conn.execute(sql2 + " ORDER BY id DESC LIMIT ?", args2 + [limit])]
        rows.sort(key=lambda r: r["時間"], reverse=True)
    return rows[:limit]


# ---------- 用量與活躍度（A-23、A-27） ----------
def activity(conn, start: date, end: date) -> list[dict]:
    rng = (start.isoformat(), (end + timedelta(days=1)).isoformat())
    out = []
    for t in conn.execute("SELECT id, code, name FROM tenants ORDER BY id"):
        q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
        out.append({"公司": f"{t['name']}（{t['code']}）",
                    "登入人數": q("SELECT COUNT(DISTINCT actor) FROM events WHERE tenant_id=? AND kind='登入成功'"
                              " AND at>=? AND at<?", t["id"], *rng),
                    "新案件": q("SELECT COUNT(*) FROM cases WHERE tenant_id=? AND created_at>=? AND created_at<?", t["id"], *rng)
                    if _has_col(conn, "cases", "created_at") else None,
                    "聯絡紀錄": q("SELECT COUNT(*) FROM contact_logs WHERE tenant_id=? AND contacted_at>=? AND contacted_at<?",
                              t["id"], *rng),
                    "操作次數": q("SELECT COUNT(*) FROM events WHERE tenant_id=? AND at>=? AND at<?", t["id"], *rng)})
    return out


def _has_col(conn, table: str, col: str) -> bool:
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))


# ---------- 公司初始化進度（A-18） ----------
def init_progress(conn, cfg, code: str) -> list[dict]:
    t = next((x for x in cfg.tenants if x["code"] == code), None)
    row = conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()
    steps = [("公司資料", bool(t), "在「公司管理」新增或匯入"),
             ("產業設定檔", bool(t and t["industry"] in cfg.industries), "先到「設定管理」上傳產業設定檔"),
             ("至少一位業務主管", bool(t and any(p["role"] == "業務主管" for p in t["staff"])), "在人員名單加上業務主管"),
             ("人員有信箱", bool(t and t["staff"] and all(p.get("email") for p in t["staff"])), "補上信箱才能發邀請碼"),
             ("至少一個已開通帳號", bool(row and conn.execute(
                 "SELECT 1 FROM staff WHERE tenant_id=? AND account_status=?", (row["id"], ACC_ACTIVE)).fetchone()),
              "發邀請碼給主管"),
             ("收信設定", bool(row) and last_check(conn, "收信", row["id"])["狀態"] == "正常", "在「系統狀態」測試收信"),
             ("週報同步", code in sheets_codes(conn), "在「公司管理」開啟週報同步（選用）")]
    return [{"步驟": s, "狀態": "完成" if ok else "未完成", "處理方式": "" if ok else how} for s, ok, how in steps]


# ---------- 維運報告（A-30） ----------
def ops_report(conn) -> dict:
    ov = overview(conn)
    return {"產生時間": ov["檢查時間"], "服務": ov["服務"], "公司": ov["公司"], "未解除異常": incidents(conn, True),
            "最近備份演練": last_check(conn, "備份還原演練")}


# ---------- 排程執行歷程（A-21）、AI 用量（A-20、A-26）、維護模式（A-28）、多公司範本（A-29） ----------
def schedule_history(conn, settings_minutes=None) -> list[dict]:
    """每家公司的自動收信與到期提醒：上次執行、結果、下次預計；區分暫停、失敗與未設定。"""
    from . import app_settings as AS
    from .autorun import REMINDER_MARK
    from .mail_fetch import EVENT_KIND
    out = []
    for t in conn.execute("SELECT id, code, name FROM tenants ORDER BY id"):
        for label, kind in (("自動收信", EVENT_KIND), ("到期提醒", REMINDER_MARK)):
            r = conn.execute("SELECT at, detail FROM events WHERE tenant_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                             (t["id"], kind)).fetchone()
            nxt, state = "", "未設定"
            if label == "自動收信":
                mins = AS.get(conn, "mailbox_auto_minutes", t["id"])
                if mins and int(mins) > 0:
                    state = "啟用"
                    if r:
                        nxt = (datetime.strptime(r["at"], "%Y-%m-%d %H:%M:%S") + timedelta(minutes=int(mins))).strftime("%Y-%m-%d %H:%M")
                elif mins == "0":
                    state = "暫停"
            else:
                state = "啟用" if r else "未執行過"
            err = r and "error" in (r["detail"] or "")
            out.append({"公司": t["name"], "排程": label, "狀態": "失敗" if err else state,
                        "上次執行（UTC）": r["at"][:16] if r else "未執行", "下次預計（UTC）": nxt,
                        "結果": (json.loads(r["detail"] or "{}").get("error") or "成功") if r else ""})
    return out


def ai_cost_per_call() -> float:
    """每次 AI 呼叫的估算費用（新台幣），Secrets／環境變數 AI_COST_PER_CALL，預設 0.3 元。只是估算，以帳單為準。"""
    import os
    try:
        return float(os.environ.get("AI_COST_PER_CALL", "0.3") or 0.3)
    except ValueError:
        return 0.3


def set_ai_limit(conn, tenant_id: int, monthly: int, actor: str) -> None:
    """每家公司每月 AI 次數上限（A2-19），0＝不限。"""
    from . import app_settings as AS
    if int(monthly) < 0:
        raise CaseError("額度不可為負數")
    AS.put(conn, "ai_monthly_limit", str(int(monthly)), actor, tenant_id)
    syslog(conn, "設定 AI 額度", actor, tenant=tenant_id, monthly=int(monthly))
    conn.commit()


def ai_usage(conn, days: int = 30) -> list[dict]:
    """分公司 AI 用量（A2-19）：近 N 天次數與功能、本月次數、估算費用、月額度與超額警示。"""
    from . import app_settings as AS
    from .ai_quota import EVENT_KIND
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    month0 = now.strftime("%Y-%m-01 00:00:00")
    cost = ai_cost_per_call()
    rows = []
    for t in conn.execute("SELECT id, name FROM tenants ORDER BY id"):
        feats: dict[str, int] = {}
        for r in conn.execute("SELECT detail FROM events WHERE tenant_id=? AND kind=? AND at>=?", (t["id"], EVENT_KIND, since)):
            f = json.loads(r["detail"] or "{}").get("feature", "其他")
            feats[f] = feats.get(f, 0) + 1
        month = conn.execute("SELECT COUNT(*) FROM events WHERE tenant_id=? AND kind=? AND at>=?",
                             (t["id"], EVENT_KIND, month0)).fetchone()[0]
        lim = int(AS.get(conn, "ai_monthly_limit", t["id"]) or 0)
        state = ("未設額度" if not lim else "已超額" if month > lim else "接近上限" if month >= lim * 0.8 else "正常")
        rows.append({"公司": t["name"], f"近 {days} 天次數": sum(feats.values()),
                     "功能": "、".join(f"{k} {v}" for k, v in sorted(feats.items(), key=lambda kv: -kv[1])) or "未使用",
                     "本月次數": month, "本月估算費用（NT$）": round(month * cost, 1),
                     "月額度": lim or "不限", "狀態": state, "tenant_id": t["id"]})
    return rows


def maintenance(conn) -> Optional[dict]:
    from . import app_settings as AS
    v = AS.get(conn, "maintenance", 0)
    return json.loads(v) if v else None


def set_maintenance(conn, on: bool, services: str, eta: str, actor: str) -> None:
    from . import app_settings as AS
    if on and not (services or "").strip():
        raise CaseError("請寫明影響的服務")
    AS.put(conn, "maintenance", json.dumps({"服務": services.strip(), "預計恢復": eta.strip(), "設定人": actor},
                                           ensure_ascii=False) if on else None, actor, 0)
    syslog(conn, "維護模式" if on else "結束維護", actor, services=services, eta=eta)
    conn.commit()


def preview_rules(conn, src_tid: int, dst_tids: list[int]) -> list[dict]:
    """多公司設定範本：把一家公司的提醒規則套到其他公司前，逐家列出差異（不覆蓋未選的公司）。"""
    from . import todo_rules as TR
    src = {k: TR.rule_days(conn, src_tid, k) for k in TR.LABELS}
    out = []
    for t in dst_tids:
        name = conn.execute("SELECT name FROM tenants WHERE id=?", (t,)).fetchone()["name"]
        for k, label in TR.LABELS.items():
            cur = TR.rule_days(conn, t, k)
            if cur != src[k]:
                out.append({"公司": name, "規則": label, "目前": cur, "套用後": src[k]})
    return out


def apply_rules(conn, src_tid: int, dst_tids: list[int], actor: str) -> int:
    from . import todo_rules as TR
    src = {k: TR.rule_days(conn, src_tid, k) for k in TR.LABELS}
    for t in dst_tids:
        TR.set_rules(conn, t, src, actor)
    conn.commit()
    return len(dst_tids)


# ---------- 一鍵健檢（A3-03、A3-14） ----------
HEALTH_ITEMS = ("Supabase", "帳號同步", "Gemini", "備份還原演練", "寄信模式", "資料隔離")


def _check_one(conn, item: str, secret, actor: str) -> tuple[bool, str]:
    """單項非破壞性檢查：不寄信、不改帳號資料、不還原正式資料庫。"""
    if item == "Supabase":
        from .supabase_check import run
        rows = run(secret)
        bad = [r["項目"] for r in rows if not r["ok"]]
        return not bad, "全部通過" if not bad else "未通過：" + "、".join(bad)
    if item == "帳號同步":
        from . import cred_store
        from .runtime import credential_store
        store = credential_store()
        if store is None:
            return False, "沒有 Supabase 設定，帳號不會同步"
        n = cred_store.push_missing(conn, store)          # 只補寫缺少的帳號，不覆蓋既有資料
        return True, f"本機與 Supabase 帳號一致（補寫 {n} 個）"
    if item == "Gemini":
        from . import ai_extract as AX
        key = secret("GEMINI_API_KEY")
        if not key:
            return False, "Secrets 沒有 GEMINI_API_KEY"
        model = secret("GEMINI_MODEL") or AX.DEFAULT_MODEL
        AX.call_gemini("請只回答 OK 兩個字母。", key, model, timeout=30, as_json=False)   # 固定字串，不含客戶資料
        return True, f"模型 {AX._working.get(model, model)} 可用"
    if item == "備份還原演練":
        from .db_sync import LATEST
        from .runtime import db_syncer
        sy = db_syncer()
        if sy.store is None:
            return False, "沒有 Supabase 設定，無法下載備份"
        rows = restore_drill(conn, sy.store.download(LATEST) or b"")
        bad = [r["資料表"] for r in rows if r["結果"] == "不一致"]
        return not bad, "暫存副本逐表比對完成" if not bad else "筆數不一致：" + "、".join(bad)
    if item == "寄信模式":
        from . import app_settings as AS
        mode = AS.mail_settings(conn).mode
        return mode == "live", {"dryrun": "只存預覽、不寄出（上線前需切到正式寄出並驗證）",
                                "test": "只寄測試信箱（上線前需切到正式寄出）", "live": "正式寄出"}.get(mode, mode)
    if item == "資料隔離":               # A5-10：記憶體副本上檢查，不動正式資料、不回傳企業內容
        from .platform_policy import isolation_audit
        rows = isolation_audit(conn)
        bad = [r["檢查"] for r in rows if r["結果"] != "通過"]
        return not bad, f"{len(rows)} 項全部通過" if not bad else "未通過：" + "、".join(bad)
    raise CaseError(f"沒有這個檢查項目：{item}")


def run_health(conn, secret, actor: str, items=None) -> list[dict]:
    """逐項執行並記錄耗時與結果；單項失敗不影響其他項目。結果保存到健檢歷史。"""
    import time
    from . import app_settings as AS
    out = []
    for item in items or HEALTH_ITEMS:
        t = time.monotonic()
        try:
            ok, detail = _check_one(conn, item, secret, actor)
        except Exception as e:  # noqa: BLE001 - 單項失敗照樣記錄原因
            ok, detail = False, f"{type(e).__name__}: {str(e)[:150]}"
        secs = round(time.monotonic() - t, 1)
        record_check(conn, item, ok, f"{detail}（{secs} 秒）", actor)
        out.append({"項目": item, "結果": "通過" if ok else "未通過", "原因": detail, "耗時（秒）": secs})
    hist = json.loads(AS.get(conn, "health_runs", 0) or "[]")
    hist.insert(0, {"時間": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "操作者": actor,
                    "通過": sum(r["結果"] == "通過" for r in out), "項數": len(out),
                    "未通過": "、".join(r["項目"] for r in out if r["結果"] != "通過")})
    AS.put(conn, "health_runs", json.dumps(hist[:20], ensure_ascii=False), actor, 0)
    conn.commit()
    return out


def health_history(conn) -> list[dict]:
    from . import app_settings as AS
    return json.loads(AS.get(conn, "health_runs", 0) or "[]")


def health_pdf(rows: list[dict], title: str, tz: str = "Asia/Taipei") -> bytes:
    """健檢報告 PDF：每列完整顯示（長文自動換行，不截斷）。"""
    import io

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    from .documents import _pdf_font
    font = _pdf_font()
    h = ParagraphStyle("h", fontName=font, fontSize=13, leading=18)
    c = ParagraphStyle("c", fontName=font, fontSize=8, leading=10)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28)
    cols = list(rows[0].keys()) if rows else ["項目"]
    data = [[Paragraph(str(k), c) for k in cols]] + [[Paragraph(str(r.get(k, "")), c) for k in cols] for r in rows]
    t = Table(data, repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef5"))]))
    doc.build([Paragraph(f"{title}（{local_time(datetime.now(timezone.utc), tz)}）", h), t])
    return buf.getvalue()


# ---------- 時區（A3-09） ----------
def local_time(ts, tz: str = "Asia/Taipei", seconds: bool = False) -> str:
    """UTC 時間（字串或 datetime）轉成公司時區顯示，保留時區標記（G7-04）。"""
    from zoneinfo import ZoneInfo
    if not ts:
        return ""
    if isinstance(ts, str):
        s = ts.replace(" UTC", "").replace("T", " ")[:19]
        try:
            ts = datetime.strptime(s, "%Y-%m-%d %H:%M:%S" if len(s) > 16 else "%Y-%m-%d %H:%M")
        except ValueError:
            return ts
        ts = ts.replace(tzinfo=timezone.utc)
    z = ZoneInfo(tz)
    label = {"Asia/Taipei": "台北"}.get(tz, tz)
    return ts.astimezone(z).strftime("%Y-%m-%d %H:%M" + (":%S" if seconds else "")) + f"（{label}）"


# ---------- 帳號生命週期（A3-05、A3-07） ----------
LIFECYCLE = ("未邀請", "邀請未使用", "邀請已過期", "待開通", "已啟用", "停權", "離職", "免帳號")


def lifecycle(row, now: Optional[datetime] = None, suspended: bool = False) -> str:
    """把員工列換成一個清楚的帳號狀態。row 需含 active、account_status、username、invite_expires_at、invite_code_hash。"""
    now = now or datetime.now(timezone.utc)
    k = row.keys() if hasattr(row, "keys") else row
    get = (lambda x: row[x] if x in k else None)
    if not get("active"):
        return "離職"
    if get("no_account"):
        return "免帳號"
    st_ = get("account_status")
    if st_ in ("active", "啟用"):
        return "已啟用"
    if st_ in ("pending", "待開通"):
        return "待開通"
    if suspended:
        return "停權"
    exp = get("invite_expires_at")
    if exp:
        try:
            e = datetime.fromisoformat(str(exp).replace("Z", "+00:00"))
            if e.tzinfo is None:
                e = e.replace(tzinfo=timezone.utc)
            return "邀請已過期" if e < now else "邀請未使用"
        except ValueError:
            return "邀請未使用"
    return "未邀請"


def lifecycle_summary(conn, tenant_id=None) -> list[dict]:
    sql = ("SELECT s.*, t.name AS tn FROM staff s JOIN tenants t ON t.id=s.tenant_id"
           + (" WHERE s.tenant_id=?" if tenant_id else "") + " ORDER BY t.id, s.name")
    stopped = {(r["tenant_id"], r["actor_name"]) for r in conn.execute(
        "SELECT e.tenant_id, json_extract(e.detail,'$.staff') AS actor_name FROM events e WHERE e.kind='停用帳號'")}
    rows = conn.execute(sql, (tenant_id,) if tenant_id else ()).fetchall()
    return [{"公司": r["tn"], "員工 ID": r["id"], "姓名": r["name"], "職務": r["role"],
             "帳號狀態": lifecycle(r, suspended=(r["tenant_id"], r["name"]) in stopped and not r["account_status"]),
             "帳號": r["username"] or ""} for r in rows]


# ---------- 版本紀錄白話化（A3-12） ----------
ROLE_HINTS = {"業務": ("業務", "跟進", "報價", "需求"), "業務主管": ("主管", "交辦", "核准", "團隊"),
              "總經理": ("總經理", "經營", "預測", "決策"), "管理者": ("後台", "管理", "帳號", "健檢", "備份")}


def plain_changelog(text: str, limit: int = 12) -> list[dict]:
    """把 CHANGELOG.md 轉成「日期、時間、說明、影響角色」；程式檔名與提交編號另外收合，不放在說明裡。"""
    import re
    out, day = [], ""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("## "):
            day = ln[3:].strip()
            continue
        m = re.match(r"- \*\*(\d\d:\d\d)\*\* — \*\*(.+?)\*\* — (.+?) \(`([0-9a-f]+)`\)", ln)
        if not m or "update changelog" in m.group(2).lower():
            continue
        msg = re.sub(r"[（(][^）)]*[A-Za-z_]+\.(py|toml|yml|md)[^）)]*[）)]", "", m.group(2))
        roles = [r for r, kws in ROLE_HINTS.items() if any(k in msg for k in kws)]
        files = lines[i + 1].split("：", 1)[-1] if i + 1 < len(lines) and "異動檔案" in lines[i + 1] else ""
        out.append({"日期": day, "時間": m.group(1), "說明": msg.strip(), "影響角色": "、".join(roles) or "全部",
                    "提交": m.group(4), "檔案": files.replace("`", "")})
        if len(out) >= limit:
            break
    return out


def age_text(ts, now: Optional[datetime] = None, valid_hours: int = 24) -> str:
    """檢查時效（A4-08）：距今多久；超過有效期限提示重查。"""
    if not ts or "未" in str(ts) or "從未" in str(ts):
        return "未檢查"
    now = now or datetime.now(timezone.utc)
    s = str(ts).replace(" UTC", "").replace("T", " ")[:19]
    try:
        t = datetime.strptime(s, "%Y-%m-%d %H:%M:%S" if len(s) > 16 else "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    except ValueError:
        return ""
    h = (now - t).total_seconds() / 3600
    txt = f"{int(h * 60)} 分鐘前" if h < 1 else f"{h:.0f} 小時前" if h < 48 else f"{h / 24:.0f} 天前"
    return txt + ("（已超過 24 小時，建議重查）" if h > valid_hours else "")


def localize_rows(rows: list[dict], keys=("最後檢查", "最後成功", "時間", "上次執行（UTC）", "下次預計（UTC）")) -> list[dict]:
    """把表格中的 UTC 時間欄位換成台北時間並保留時區名稱（A4-07）。"""
    out = []
    for r in rows:
        r2 = {}
        for k, v in r.items():
            if k in keys and v and any(ch.isdigit() for ch in str(v)):
                r2[k.replace("（UTC）", "")] = local_time(v)
            else:
                r2[k] = v
        out.append(r2)
    return out


# ---------- 資料品質健檢（A4-09） ----------
def data_quality_checks(conn, tenant_id: Optional[int] = None) -> list[dict]:
    """非破壞性的資料品質檢查：每項列出問題筆數與處理入口。

    平台端（tenant_id=None）只回傳筆數，不列案號、客戶或金額，處理交給各企業（A5-02、A5-11）；
    企業端（傳 tenant_id）只查本公司，並列出案號供主管處理。"""
    from . import datascope as DS
    from .management import ACTIVE
    from .quotes import exception_reasons
    act = ",".join(f"'{x}'" for x in ACTIVE)
    mine = tenant_id is not None
    tf, args = (" AND c.tenant_id=?", (tenant_id,)) if mine else ("", ())
    rows = []

    def add(item, ids, how, owner="企業"):
        n = len(ids) if isinstance(ids, (list, tuple, set)) else int(ids)
        detail = "、".join(ids[:8]) if mine and isinstance(ids, list) else ""
        where = how if mine or owner == "平台" else "通知企業管理者在前台處理（平台不查看個案）"
        rows.append({"項目": item, "結果": "通過" if n == 0 else f"{n} 筆待處理", "說明": detail,
                     "處理方式": "" if n == 0 else where, "權責": owner})

    def nos(sql):
        return [r[0] for r in conn.execute(sql + tf, args)]
    sus = [r for r in DS.listing(conn, tenant_id) if r["狀態"].startswith("疑似")]
    add("疑似測試案未分類", [r["案號"] for r in sus], "管理中心 → 測試資料：申請或確認分類")
    add("進行中案件沒有負責人",
        nos(f"SELECT c.case_no FROM cases c WHERE c.stage IN ({act}) AND (c.owner IS NULL OR c.owner='')"),
        "案件頁由主管指定負責人")
    add("進行中案件缺預計成交日",
        nos(f"SELECT c.case_no FROM cases c WHERE c.stage IN ({act}) AND c.expected_close_on IS NULL"),
        "案件頁補預計成交日（期間預測需要）")
    miss = []
    for q in conn.execute("SELECT q.*, c.case_no FROM quotes q JOIN cases c ON c.id=q.case_id"
                          " WHERE q.status IN ('已核准','已寄出')" + tf, args):
        if exception_reasons(q) and conn.execute("SELECT 1 FROM approvals WHERE quote_id=? AND decision IN ('核准','附條件核准')"
                                                  " AND COALESCE(TRIM(note),'')=''", (q["id"],)).fetchone():
            miss.append(f"{q['case_no']} v{q['version']}")
    add("例外報價缺核准意見", miss, "請核准人補充說明（新規則已強制填寫，舊資料需補）")
    sf, sa = (" AND tenant_id=?", (tenant_id,)) if mine else ("", ())
    left = conn.execute("SELECT COUNT(*) FROM staff WHERE active=0 AND username IS NOT NULL" + sf, sa).fetchone()[0]
    add("離職人員仍有帳號", left, "已開通 → 停權", owner="平台" if not mine else "企業")
    if not mine:        # 跨企業檢查只在平台端做，結果只有筆數
        cross = conn.execute("SELECT COUNT(*) FROM (SELECT lower(email) e FROM staff WHERE active=1 AND email IS NOT NULL"
                             " GROUP BY lower(email) HAVING COUNT(DISTINCT tenant_id)>1)").fetchone()[0]
        add("跨公司共用同一信箱", cross, "公司管理 → 修正人員信箱（避免跨公司登入混淆）", owner="平台")
    add("案件負責人不在同公司名單（隔離檢查）",
        nos("SELECT c.case_no FROM cases c WHERE c.owner IS NOT NULL AND c.owner!='' AND NOT EXISTS"
            " (SELECT 1 FROM staff s WHERE s.tenant_id=c.tenant_id AND s.name=c.owner)"),
        "案件頁重新指定負責人", owner="平台" if not mine else "企業")
    return rows
