"""平台與企業的權限分工（第五輪後台 A5）。

千早數位（平台）只管理服務：開通、方案、席次上限、服務狀態、維運與備份狀態。客戶企業自行管理營運資料。

- 服務方案（A5-17）：方案、席次上限、服務狀態、到期日；停用服務先列影響與復原方式，不改動企業員工資料。
- 席次（A5-04）：平台只看授權席次與已用總數；超過上限不能再開通帳號。
- 臨時技術支援（A5-07、A5-08）：只能由企業總經理或業務主管核准，寫明支援人員、用途、資料範圍、允許動作與期限；
  預設唯讀、可隨時撤銷、到期自動失效、不能擴大範圍（要改就重新申請）。每次支援存取都記錄，紀錄不複製營運內容。
- 後端授權（A5-01、A5-09）：每次讀取、匯出、寫入、背景工作都依企業與角色判斷；平台人員沒有任何企業的業務角色，
  寫入一律拒絕。拒絕結果寫入稽核。
- 資料層隔離（A5-10）：在測試副本上檢查每張營運資料表都能追到企業、附件路徑依企業分開、跨企業查詢沒有結果；
  正式資料不變。
"""
from __future__ import annotations

import functools
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from .cases import CaseError, log_event

PLAN_STATES = ("服務中", "暫停", "已到期")
DATA_SCOPES = ("案件清單（案號、階段、更新時間）", "服務設定與錯誤代碼")
ACTIONS = ("唯讀", "唯讀＋匯出")
MAX_GRANT_DAYS = 7
GRANT_ROLES = ("總經理", "業務主管")
OPS = ("讀取", "匯出", "寫入", "背景工作")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _sys(conn, kind: str, actor: str, **detail) -> None:
    conn.execute("INSERT INTO admin_events (kind, actor, detail) VALUES (?,?,?)",
                 (kind, actor, json.dumps(detail, ensure_ascii=False, default=str)))


# ---------- 服務方案與席次（A5-04、A5-17） ----------
def plan(conn, tenant_id: int, today: Optional[date] = None) -> dict:
    r = conn.execute("SELECT * FROM service_plans WHERE tenant_id=?", (tenant_id,)).fetchone()
    today = today or _now().date()
    if r is None:
        return {"方案": "試用", "席次上限": None, "狀態": "服務中", "到期日": None, "已設定": False}
    state = r["status"]
    if state == "服務中" and r["expires_on"] and date.fromisoformat(r["expires_on"]) < today:
        state = "已到期"
    return {"方案": r["plan"], "席次上限": r["seat_limit"], "狀態": state, "到期日": r["expires_on"], "已設定": True}


def seats(conn, tenant_id: int) -> dict:
    """平台只取得授權席次與已用總數，不取得員工姓名（A5-04）。"""
    from .auth import ACTIVE
    used = conn.execute("SELECT COUNT(*) FROM staff WHERE tenant_id=? AND active=1 AND account_status=?",
                        (tenant_id, ACTIVE)).fetchone()[0]
    lim = plan(conn, tenant_id)["席次上限"]
    return {"已用": used, "上限": lim, "剩餘": None if lim is None else max(0, lim - used),
            "說明": f"已用 {used}" + (f"／{lim} 席" if lim is not None else " 席（未設上限）")}


def check_seat(conn, tenant_id: int) -> None:
    s = seats(conn, tenant_id)
    if s["上限"] is not None and s["已用"] >= s["上限"]:
        raise CaseError(f"授權席次已滿（{s['說明']}）：請先停用不再使用的帳號，或請貴公司聯絡平台調整方案")


def check_service(conn, tenant_id: int) -> None:
    p = plan(conn, tenant_id)
    if p["狀態"] != "服務中":
        raise CaseError(f"貴公司的服務目前為「{p['狀態']}」，暫時無法登入；資料都保留，請聯絡貴公司管理者")


def stop_impact(conn, tenant_id: int) -> dict:
    """停用服務前的影響（只有筆數）與復原方式；停用不改動企業員工與營運資料。"""
    s = seats(conn, tenant_id)
    return {"影響": f"{s['已用']} 個已開通帳號暫時無法登入；排程提醒與自動收信暫停",
            "不會變動": "員工名單、帳號、案件、報價與所有紀錄都保留",
            "復原方式": "把服務狀態改回「服務中」即恢復登入，不需重新開通"}


def set_plan(conn, tenant_id: int, plan_name: str, seat_limit: Optional[int], status: str,
             expires_on: Optional[date], actor: str, reason: str = "") -> None:
    if status not in PLAN_STATES[:2]:
        raise CaseError("服務狀態只能是：服務中、暫停（到期由到期日自動判斷）")
    if seat_limit is not None and seat_limit < 0:
        raise CaseError("席次上限不可為負數")
    old = plan(conn, tenant_id)
    if status != "服務中" and old["狀態"] == "服務中" and not (reason or "").strip():
        raise CaseError("暫停服務請寫明原因（企業會看到）")
    conn.execute("INSERT INTO service_plans (tenant_id, plan, seat_limit, status, expires_on, reason, updated_by)"
                 " VALUES (?,?,?,?,?,?,?) ON CONFLICT(tenant_id) DO UPDATE SET plan=excluded.plan,"
                 " seat_limit=excluded.seat_limit, status=excluded.status, expires_on=excluded.expires_on,"
                 " reason=excluded.reason, updated_by=excluded.updated_by, updated_at=datetime('now')",
                 (tenant_id, plan_name or "試用", seat_limit, status, expires_on.isoformat() if expires_on else None,
                  (reason or "").strip() or None, actor))
    _sys(conn, "調整服務方案", actor, tenant=tenant_id, plan=plan_name, seats=seat_limit, status=status,
         expires=str(expires_on or ""), before=old)
    conn.commit()


# ---------- 臨時技術支援（A5-07、A5-08） ----------
def create_grant(conn, tenant_id: int, me: dict, supporter: str, purpose: str, data_scope: str,
                 actions: str = "唯讀", days: int = 1, now: Optional[datetime] = None) -> int:
    if me.get("tenant_id") != tenant_id or me.get("role") not in GRANT_ROLES:
        raise CaseError("只有本公司的總經理或業務主管可以核准技術支援")
    if not (supporter or "").strip() or not (purpose or "").strip():
        raise CaseError("請寫明支援人員與用途")
    if data_scope not in DATA_SCOPES:
        raise CaseError("資料範圍只能是：" + "、".join(DATA_SCOPES))
    if actions not in ACTIONS:
        raise CaseError("允許動作只能是：" + "、".join(ACTIONS) + "（平台人員不能修改企業資料）")
    if not 1 <= int(days) <= MAX_GRANT_DAYS:
        raise CaseError(f"期限為 1 到 {MAX_GRANT_DAYS} 天")
    now = now or _now()
    cur = conn.execute("INSERT INTO support_grants (tenant_id, supporter, purpose, data_scope, actions, approved_by,"
                       " approver_role, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                       (tenant_id, supporter.strip(), purpose.strip()[:300], data_scope, actions, me["name"], me["role"],
                        _ts(now), _ts(now + timedelta(days=int(days)))))
    log_event(conn, tenant_id, None, "核准技術支援", me["name"], supporter=supporter.strip(), scope=data_scope,
              actions=actions, days=int(days))
    conn.commit()
    return cur.lastrowid


def revoke_grant(conn, tenant_id: int, grant_id: int, me: dict) -> None:
    if me.get("tenant_id") != tenant_id or me.get("role") not in GRANT_ROLES:
        raise CaseError("只有本公司的總經理或業務主管可以撤銷技術支援")
    cur = conn.execute("UPDATE support_grants SET revoked_at=datetime('now'), revoked_by=? WHERE id=? AND tenant_id=?"
                       " AND revoked_at IS NULL", (me["name"], grant_id, tenant_id))
    if cur.rowcount != 1:
        raise CaseError("這筆授權已撤銷或不存在")
    log_event(conn, tenant_id, None, "撤銷技術支援", me["name"], grant=grant_id)
    conn.commit()


def grant_state(g, now: Optional[datetime] = None) -> str:
    now = now or _now()
    if g["revoked_at"]:
        return "已撤銷"
    if g["expires_at"] <= _ts(now):
        return "已到期"
    return "有效"


def grants(conn, tenant_id: Optional[int] = None, now: Optional[datetime] = None) -> list[dict]:
    sql = "SELECT g.*, t.name AS tenant_name FROM support_grants g JOIN tenants t ON t.id=g.tenant_id"
    args: tuple = ()
    if tenant_id is not None:
        sql += " WHERE g.tenant_id=?"
        args = (tenant_id,)
    from .admin_ops import local_time
    return [{"id": g["id"], "公司": g["tenant_name"], "支援人員": g["supporter"], "用途": g["purpose"],
             "資料範圍": g["data_scope"], "允許動作": g["actions"], "核准人": f"{g['approved_by']}（{g['approver_role']}）",
             "生效": local_time(g["created_at"]), "到期": local_time(g["expires_at"]), "狀態": grant_state(g, now),
             "tenant_id": g["tenant_id"]}
            for g in conn.execute(sql + " ORDER BY g.id DESC", args)]


def active_grant(conn, tenant_id: int, supporter: str, now: Optional[datetime] = None):
    now = now or _now()
    return conn.execute("SELECT * FROM support_grants WHERE tenant_id=? AND supporter=? AND revoked_at IS NULL"
                        " AND expires_at>? ORDER BY id DESC LIMIT 1", (tenant_id, supporter, _ts(now))).fetchone()


def _support_log(conn, grant_id, tenant_id, actor, action, result) -> None:
    conn.execute("INSERT INTO support_log (grant_id, tenant_id, actor, action, result) VALUES (?,?,?,?,?)",
                 (grant_id, tenant_id, actor, action, result))


def support_log(conn, tenant_id: Optional[int] = None) -> list[dict]:
    """支援紀錄：支援單、操作者、時間、範圍與結果；不含任何營運內容。企業只看得到自己的紀錄。"""
    from .admin_ops import local_time
    sql = ("SELECT l.*, g.data_scope, g.approved_by, t.name AS tenant_name FROM support_log l"
           " LEFT JOIN support_grants g ON g.id=l.grant_id JOIN tenants t ON t.id=l.tenant_id")
    args: tuple = ()
    if tenant_id is not None:
        sql += " WHERE l.tenant_id=?"
        args = (tenant_id,)
    return [{"時間": local_time(r["at"]), "公司": r["tenant_name"], "支援單": f"#{r['grant_id']}" if r["grant_id"] else "無",
             "授權人": r["approved_by"] or "", "平台操作者": r["actor"], "動作": r["action"],
             "範圍": r["data_scope"] or "", "結果": r["result"]}
            for r in conn.execute(sql + " ORDER BY l.id DESC LIMIT 500", args)]


# ---------- 後端授權矩陣（A5-01、A5-09） ----------
def authorize(conn, actor: dict, tenant_id: int, op: str, now: Optional[datetime] = None) -> tuple[bool, str]:
    """actor：{"kind": "staff", "tenant_id", "role", "name"}、{"kind": "platform", "name", "scope"}
    或 {"kind": "system", "tenant_id"}（背景工作）。回傳（是否允許、原因）；拒絕寫入稽核。"""
    if op not in OPS:
        raise ValueError(f"未知的操作：{op}")
    kind = actor.get("kind")
    ok, why, grant = False, "", None
    if kind == "staff":
        if actor.get("tenant_id") != tenant_id:
            why = "跨企業存取"
        elif op == "背景工作":
            why = "員工身分不能觸發背景工作"
        elif op == "匯出" and actor.get("role") not in ("業務主管", "總經理"):
            why = "整批匯出限業務主管或總經理"
        else:
            ok, why = True, "本公司人員"
    elif kind == "system":
        ok = actor.get("tenant_id") == tenant_id
        why = "背景工作限所屬企業" if not ok else "所屬企業的背景工作"
    elif kind == "platform":
        if op in ("寫入", "背景工作"):
            why = "平台人員沒有企業的業務角色，不能修改或代為執行企業資料"
        else:
            grant = active_grant(conn, tenant_id, actor.get("name", ""), now)
            if grant is None:
                why = "沒有該企業核准且仍有效的技術支援授權"
            elif op == "匯出" and grant["actions"] != "唯讀＋匯出":
                why = "授權只允許唯讀，不含匯出"
            else:
                ok, why = True, f"技術支援授權 #{grant['id']}"
    else:
        why = "未知身分"
    if not ok:
        _sys(conn, "授權拒絕", str(actor.get("name") or kind), tenant=tenant_id, op=op, reason=why, actor_kind=kind)
        if kind == "platform":
            _support_log(conn, None, tenant_id, actor.get("name", ""), op, "拒絕：" + why)
        conn.commit()
    return ok, why


def require(conn, actor: dict, tenant_id: int, op: str) -> None:
    ok, why = authorize(conn, actor, tenant_id, op)
    if not ok:
        raise CaseError(f"沒有權限：{why}")


def support_view(conn, actor: dict, tenant_id: int, now: Optional[datetime] = None) -> list[dict]:
    """平台支援人員在有效授權內的唯讀檢視：只依授權的資料範圍回傳，並記錄每次存取。"""
    ok, why = authorize(conn, actor, tenant_id, "讀取", now)
    if not ok:
        raise CaseError(f"沒有權限：{why}")
    g = active_grant(conn, tenant_id, actor["name"], now)
    if g["data_scope"].startswith("案件清單"):
        rows = [{"案號": r["case_no"], "階段": r["stage"], "更新時間": r["updated"] or ""} for r in conn.execute(
            "SELECT c.case_no, c.stage, (SELECT MAX(at) FROM events e WHERE e.case_id=c.id) AS updated"
            " FROM cases c WHERE c.tenant_id=? ORDER BY c.id", (tenant_id,))]
    else:
        rows = [{"項目": r["key"], "值": "（已設定）" if r["value"] else "（未設定）"} for r in conn.execute(
            "SELECT key, value FROM app_settings WHERE tenant_id=? ORDER BY key", (tenant_id,))]
    _support_log(conn, g["id"], tenant_id, actor["name"], "讀取", f"成功，{len(rows)} 筆")
    conn.commit()
    return rows


# ---------- 資料層隔離檢查（A5-10） ----------
GLOBAL_TABLES = {"tenants", "admins", "admin_events", "login_attempts", "app_settings", "service_checks",
                 "incidents", "service_plans", "perf_samples", "admin_drafts", "maint_unlock"}


def _tenant_path(conn, table: str) -> str:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if "tenant_id" in cols:
        return "tenant_id"
    for fk in conn.execute(f"PRAGMA foreign_key_list({table})"):
        if fk[2] in ("cases", "quotes", "staff", "billing", "assignments", "tenants", "support_grants"):
            return f"{fk[3]}→{fk[2]}"
    return ""


def isolation_audit(conn) -> list[dict]:
    """在測試副本上做資料層隔離檢查（正式資料不變）：
    1. 每張營運資料表都能追到企業（tenant_id 或外鍵）；
    2. 跨企業的外鍵關聯不存在（例如 A 企業的報價掛在 B 企業的案件上）；
    3. 附件與備份路徑依企業分開。"""
    copy = sqlite3.connect(":memory:")
    conn.backup(copy)                       # 在記憶體副本上檢查，正式資料不變
    copy.row_factory = sqlite3.Row
    out = []
    try:
        tables = [r[0] for r in copy.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for t in sorted(tables):
            if t in GLOBAL_TABLES:
                continue
            path = _tenant_path(copy, t)
            out.append({"檢查": f"資料表 {t} 可追到企業", "結果": "通過" if path else "未通過",
                        "說明": path or "沒有 tenant_id 或指向企業資料的外鍵"})
        cross = copy.execute("SELECT COUNT(*) FROM events e JOIN cases c ON c.id=e.case_id WHERE e.tenant_id!=c.tenant_id"
                             ).fetchone()[0]
        cross += copy.execute("SELECT COUNT(*) FROM sources s JOIN cases c ON c.id=s.case_id WHERE s.tenant_id!=c.tenant_id"
                              ).fetchone()[0]
        cross += copy.execute("SELECT COUNT(*) FROM assignments a JOIN cases c ON c.id=a.case_id WHERE a.tenant_id!=c.tenant_id"
                              ).fetchone()[0]
        cross += copy.execute("SELECT COUNT(*) FROM case_attachments a JOIN cases c ON c.id=a.case_id"
                              " WHERE a.tenant_id!=c.tenant_id").fetchone()[0]
        out.append({"檢查": "跨企業的資料關聯", "結果": "通過" if cross == 0 else "未通過",
                    "說明": f"{cross} 筆紀錄的企業與所屬案件不同" if cross else "沒有跨企業關聯"})
        rows = list(copy.execute("SELECT tenant_id, storage_key FROM case_attachments"))
        bad = [r for r in rows if not str(r["storage_key"]).startswith(f"attachments/t{r['tenant_id']}/")]
        out.append({"檢查": "附件路徑依企業分開", "結果": "通過" if not bad else "未通過",
                    "說明": f"{len(rows)} 個附件" + (f"，{len(bad)} 個不在所屬企業的目錄" if bad
                                                    else "，皆在 attachments/t<企業>/ 之下")})
    finally:
        copy.close()
    return out


# ---------- 效能監控（A5-18）：只記頁面與耗時，不記內容 ----------
def record_perf(conn, page: str, ms: int, version: str = "") -> None:
    conn.execute("INSERT INTO perf_samples (page, ms, version) VALUES (?,?,?)", (page[:40], int(ms), version[:40]))
    conn.execute("DELETE FROM perf_samples WHERE at < datetime('now','-14 days')")
    conn.commit()


def perf_summary(conn, days: int = 7) -> list[dict]:
    out = []
    since = (_now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    pages = [r[0] for r in conn.execute("SELECT DISTINCT page FROM perf_samples WHERE at>=?", (since,))]
    for p in sorted(pages):
        xs = sorted(r[0] for r in conn.execute("SELECT ms FROM perf_samples WHERE page=? AND at>=?", (p, since)))
        ver = conn.execute("SELECT version FROM perf_samples WHERE page=? ORDER BY id DESC LIMIT 1", (p,)).fetchone()[0]
        out.append({"頁面": p, "次數": len(xs), "中位數（毫秒）": xs[len(xs) // 2],
                    "第 95 百分位（毫秒）": xs[min(len(xs) - 1, int(len(xs) * 0.95))], "最新版本": ver or ""})
    return out


@functools.lru_cache(maxsize=1)
def app_version() -> str:
    import os
    import subprocess
    v = os.environ.get("APP_VERSION") or os.environ.get("GITHUB_SHA") or ""
    if not v:
        try:
            v = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=2).stdout
        except Exception:  # noqa: BLE001
            v = ""
    return (v or "").strip()[:12]
