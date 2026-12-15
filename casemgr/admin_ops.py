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
    "維運": ("總覽", "系統狀態", "維運", "操作稽核"),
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
            "已開通帳號": n("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=1 AND account_status='active'"),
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
def record_check(conn, service: str, ok: bool, detail: str = "", actor: str = "", tenant_id: int = 0) -> None:
    conn.execute("INSERT INTO service_checks (service, tenant_id, ok, detail, actor) VALUES (?,?,?,?,?)",
                 (service, tenant_id, int(bool(ok)), (detail or "")[:500], actor or None))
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


# ---------- 總覽（A-01） ----------
def overview(conn) -> dict:
    tenants = [dict(r) for r in conn.execute("SELECT id, code, name FROM tenants ORDER BY id")]
    rows = []
    for t in tenants:
        tid = t["id"]
        q = lambda sql: conn.execute(sql, (tid,)).fetchone()[0]  # noqa: E731
        rows.append({"公司": f"{t['name']}（{t['code']}）",
                     "在職": q("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=1"),
                     "已開通": q("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=1 AND account_status='active'"),
                     "待開通": q("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND account_status='pending'"),
                     "案件": q("SELECT COUNT(*) FROM cases WHERE tenant_id=?"),
                     "未結交辦": q("SELECT COUNT(*) FROM assignments WHERE tenant_id=? AND status!='已結案'"),
                     "收信": last_check(conn, "收信", tid)["狀態"],
                     "週報同步": "是" if t["code"] in sheets_codes(conn) else "否"})
    services = {s: last_check(conn, s) for s in ("Supabase", "帳號同步", "Gemini", "備份還原演練")}
    return {"公司": rows, "服務": services, "未解除異常": len(incidents(conn, True)),
            "檢查時間": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}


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
                 "SELECT 1 FROM staff WHERE tenant_id=? AND account_status='active'", (row["id"],)).fetchone()),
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


def ai_usage(conn, days: int = 30) -> list[dict]:
    from .ai_quota import EVENT_KIND
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for t in conn.execute("SELECT id, name FROM tenants ORDER BY id"):
        feats: dict[str, int] = {}
        for r in conn.execute("SELECT detail FROM events WHERE tenant_id=? AND kind=? AND at>=?", (t["id"], EVENT_KIND, since)):
            f = json.loads(r["detail"] or "{}").get("feature", "其他")
            feats[f] = feats.get(f, 0) + 1
        rows.append({"公司": t["name"], f"近 {days} 天次數": sum(feats.values()),
                     "功能": "、".join(f"{k} {v}" for k, v in sorted(feats.items(), key=lambda kv: -kv[1])) or "未使用"})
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
